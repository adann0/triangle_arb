#!/usr/bin/env python3

import asyncio
import json
import logging
import time

import websockets

from sqlalchemy import create_engine, event, Column, Integer, Float, String, Index
from sqlalchemy.orm import declarative_base, sessionmaker

logger = logging.getLogger(__name__)

# ==========================
# TYPES
# ==========================

# (timestamp_ms, update_id, symbol, bid_p, bid_q, ask_p, ask_q)
type TickRow = tuple[int, int, str, float, float, float, float]

# ==========================
# CONFIG
# ==========================

DB_URL = "sqlite:///datas/db.sql"
SYMBOLS_FILE = "datas/symbols.json"

STREAMS_PER_WS = 200
PING_INTERVAL = 20
PING_TIMEOUT = 20
RECONNECT_DELAY = 5
RECONNECT_MAX_DELAY = 60

DB_BATCH_SIZE = 1000
QUEUE_MAXSIZE = 50_000

Base = declarative_base()

# ==========================
# MODEL
# ==========================

class BookTicker(Base):
    __tablename__ = "book_ticker"

    id = Column(Integer, primary_key=True, autoincrement=True)
    timestamp = Column(Integer)  # ms (local)
    update_id = Column(Integer)
    symbol = Column(String)
    bid_price = Column(Float)
    bid_quantity = Column(Float)
    ask_price = Column(Float)
    ask_quantity = Column(Float)

    __table_args__ = (
        Index("idx_book_ticker_ts_id", "timestamp", "id"),
    )


# ==========================
# DB SETUP
# ==========================

_engine = None
_Session = None


def get_engine():
    """Return the SQLAlchemy engine singleton, creating tables on first call.

    Configures SQLite with WAL journal mode, NORMAL synchronous, and 30s
    busy timeout for concurrent read/write support.
    """
    global _engine
    if _engine is None:
        _engine = create_engine(
            DB_URL,
            echo=False,
            future=True,
            connect_args={"timeout": 30},
        )

        @event.listens_for(_engine, "connect")
        def _set_sqlite_pragmas(dbapi_conn, _):
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA synchronous=NORMAL;")
            cursor.execute("PRAGMA busy_timeout=30000;")
            cursor.close()

        Base.metadata.create_all(_engine)
    return _engine


def get_session():
    """Return the SQLAlchemy session factory singleton."""
    global _Session
    if _Session is None:
        _Session = sessionmaker(bind=get_engine(), expire_on_commit=False)
    return _Session


# ==========================
# HELPERS
# ==========================

def load_symbols() -> list[str]:
    """Load the symbol list from datas/symbols.json.

    Returns symbols in lowercase as required by Binance WebSocket stream names.
    """
    with open(SYMBOLS_FILE, "r", encoding="utf-8") as f:
        symbols = json.load(f)
    return [symbol.lower() for symbol in symbols]


def chunked(items: list[str], chunk_size: int) -> list[list[str]]:
    """Split a list into chunks of size chunk_size."""
    return [items[i:i+chunk_size] for i in range(0, len(items), chunk_size)]


def build_stream_url(symbols: list[str]) -> str:
    """Build a Binance combined WebSocket URL for bookTicker streams.

    Combines multiple symbol streams into a single connection using
    the /stream?streams= endpoint (max 200 streams per connection).
    """
    streams = "/".join(f"{symbol}@bookTicker" for symbol in symbols)
    return f"wss://stream.binance.com:9443/stream?streams={streams}"


# ==========================
# WS WORKER
# ==========================

async def ws_worker(worker_id: int, symbols: list[str], queue: asyncio.Queue[TickRow]) -> None:
    """Connect to Binance WebSocket and stream bookTicker updates into a queue.

    Parses each incoming message into a TickRow tuple and pushes it to the
    shared asyncio queue for the db_writer to consume.

    Reconnects automatically on any error with exponential backoff
    (RECONNECT_DELAY * 2 each failure, capped at RECONNECT_MAX_DELAY).
    Delay resets to RECONNECT_DELAY on successful connection.
    """
    url = build_stream_url(symbols)
    delay = RECONNECT_DELAY
    try:
        while True:
            try:
                async with websockets.connect(
                    url,
                    ping_interval=PING_INTERVAL,
                    ping_timeout=PING_TIMEOUT,
                    max_queue=None,
                ) as ws:
                    logger.info("[ws#%d] connected (%d streams)", worker_id, len(symbols))
                    delay = RECONNECT_DELAY
                    while True:
                        message = await ws.recv()
                        data = json.loads(message)["data"]

                        row = (
                            int(time.time() * 1000),
                            int(data["u"]),
                            data["s"],
                            float(data["b"]),
                            float(data["B"]),
                            float(data["a"]),
                            float(data["A"]),
                        )
                        await queue.put(row)

            except Exception as e:
                logger.warning("[ws#%d] error: %s, reconnecting in %ds", worker_id, e, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, RECONNECT_MAX_DELAY)
    except asyncio.CancelledError:
        logger.info("[ws#%d] disconnected", worker_id)


# ==========================
# DB WRITER (single)
# ==========================

async def db_writer(queue: asyncio.Queue[TickRow]) -> None:
    """Consume TickRows from the shared queue and batch-insert into SQLite.

    Buffers rows and flushes to the database every DB_BATCH_SIZE rows.
    On cancellation, flushes any remaining buffered rows before closing.
    """
    session = get_session()()
    buffer = []
    rows_written = 0

    try:
        while True:
            row = await queue.get()
            buffer.append(
                BookTicker(
                    timestamp=row[0],
                    update_id=row[1],
                    symbol=row[2],
                    bid_price=row[3],
                    bid_quantity=row[4],
                    ask_price=row[5],
                    ask_quantity=row[6],
                )
            )
            queue.task_done()

            if len(buffer) >= DB_BATCH_SIZE:
                try:
                    session.bulk_save_objects(buffer)
                    session.commit()
                except Exception as e:
                    logger.error("[db] commit failed: %s", e)
                    session.rollback()
                    raise
                rows_written += len(buffer)
                buffer.clear()
                logger.info("[db] written=%s qsize=%s", f"{rows_written:,}", f"{queue.qsize():,}")
    except asyncio.CancelledError:
        pass
    finally:
        if buffer:
            try:
                session.bulk_save_objects(buffer)
                session.commit()
                rows_written += len(buffer)
                logger.info("[db] flushed %d remaining rows", len(buffer))
            except Exception as e:
                logger.error("[db] failed to flush %d remaining rows: %s", len(buffer), e)
                session.rollback()
        session.close()
        logger.info("[db] shutdown, total %s rows written", f"{rows_written:,}")


# ==========================
# MAIN
# ==========================

async def main() -> None:
    """Launch all WebSocket workers and the DB writer, run until interrupted.

    Splits the symbol list into batches of STREAMS_PER_WS, creates one
    ws_worker task per batch, plus a single db_writer task. All tasks are
    cancelled gracefully on shutdown (KeyboardInterrupt).
    """
    symbols = load_symbols()
    batches = chunked(symbols, STREAMS_PER_WS)
    logger.info("Subscribing to %d symbols via %d WS connections (%d streams each)",
                len(symbols), len(batches), STREAMS_PER_WS)

    queue: asyncio.Queue = asyncio.Queue(maxsize=QUEUE_MAXSIZE)

    tasks = []
    tasks.append(asyncio.create_task(db_writer(queue)))

    for i, batch in enumerate(batches, start=1):
        tasks.append(asyncio.create_task(ws_worker(i, batch, queue)))

    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        logger.info("Stopped.")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass