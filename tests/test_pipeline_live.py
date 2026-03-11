"""
End-to-end functional test for the full collection pipeline.

Launches ws_worker and db_writer against a temporary SQLite database.
Polls the database until multiple symbols have been recorded, then tears
everything down. Fails after 20 seconds.

Also tests fetch_datas.main() end-to-end with a 60s timeout.

Run with: pytest tests/test_pipeline_live.py -v
"""

import asyncio
import json
import time

import pytest
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

import triangle_arb.fetch_datas as fetch_datas
from triangle_arb.fetch_datas import ws_worker, get_engine, get_session, BookTicker, Base, main

SYMBOLS = ["btcusdt", "ethusdt"]
EXPECTED_SYMBOLS = {"BTCUSDT", "ETHUSDT"}
TIMEOUT_SECONDS = 20
POLL_INTERVAL_SECONDS = 0.5


async def _db_writer_immediate(queue: asyncio.Queue, session_factory: sessionmaker) -> None:
    """Write every record to the database immediately, no batching."""
    session = session_factory()
    try:
        while True:
            row = await queue.get()
            session.add(BookTicker(
                timestamp=row[0],
                update_id=row[1],
                symbol=row[2],
                bid_price=row[3],
                bid_quantity=row[4],
                ask_price=row[5],
                ask_quantity=row[6],
            ))
            session.commit()
    except asyncio.CancelledError:
        session.close()


async def _wait_for_all_symbols(engine, timeout: float) -> set[str]:
    """Poll the database until all expected symbols have at least one row."""
    deadline = asyncio.get_event_loop().time() + timeout
    while asyncio.get_event_loop().time() < deadline:
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT DISTINCT symbol FROM book_ticker")).fetchall()
        found = {row[0] for row in rows}
        if EXPECTED_SYMBOLS.issubset(found):
            return found
        await asyncio.sleep(POLL_INTERVAL_SECONDS)
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT DISTINCT symbol FROM book_ticker")).fetchall()
    return {row[0] for row in rows}


@pytest.fixture
def pipeline_engine(tmp_path, monkeypatch):
    """Create a temp DB using fetch_datas.get_engine() with proper pragmas."""
    db_url = f"sqlite:///{tmp_path / 'test.db'}"
    monkeypatch.setattr(fetch_datas, "DB_URL", db_url)

    old_engine = fetch_datas._engine
    old_session = fetch_datas._Session
    fetch_datas._engine = None
    fetch_datas._Session = None

    engine = fetch_datas.get_engine()
    yield engine

    engine.dispose()
    fetch_datas._engine = old_engine
    fetch_datas._Session = old_session


@pytest.mark.asyncio
async def test_full_pipeline(pipeline_engine):
    """ws_worker + db_writer write at least one row per symbol to a temporary database."""
    session_factory = sessionmaker(bind=pipeline_engine, expire_on_commit=False)
    queue: asyncio.Queue = asyncio.Queue(maxsize=50_000)

    ws_task = asyncio.create_task(ws_worker(1, SYMBOLS, queue))
    writer_task = asyncio.create_task(_db_writer_immediate(queue, session_factory))

    try:
        found = await _wait_for_all_symbols(pipeline_engine, TIMEOUT_SECONDS)
        missing = EXPECTED_SYMBOLS - found
        assert not missing, f"Timed out waiting for symbols: {missing}"
    finally:
        ws_task.cancel()
        writer_task.cancel()
        await asyncio.gather(ws_task, writer_task, return_exceptions=True)

    with pipeline_engine.connect() as conn:
        total = conn.execute(text("SELECT COUNT(*) FROM book_ticker")).scalar()
        symbol_counts = conn.execute(
            text("SELECT symbol, COUNT(*) FROM book_ticker GROUP BY symbol ORDER BY symbol")
        ).fetchall()

    assert total >= 2
    for symbol_name, count in symbol_counts:
        assert count >= 1, f"{symbol_name} has 0 rows"


@pytest.mark.asyncio
async def test_pipeline_data_integrity(pipeline_engine):
    """Verify that rows written to DB have valid values (prices > 0, timestamps recent)."""
    session_factory = sessionmaker(bind=pipeline_engine, expire_on_commit=False)
    queue: asyncio.Queue = asyncio.Queue(maxsize=50_000)

    ws_task = asyncio.create_task(ws_worker(1, ["btcusdt"], queue))
    writer_task = asyncio.create_task(_db_writer_immediate(queue, session_factory))

    try:
        await _wait_for_all_symbols(pipeline_engine, TIMEOUT_SECONDS)
    finally:
        ws_task.cancel()
        writer_task.cancel()
        await asyncio.gather(ws_task, writer_task, return_exceptions=True)

    now_ms = int(time.time() * 1000)

    with pipeline_engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT timestamp, symbol, bid_price, bid_quantity, ask_price, ask_quantity "
            "FROM book_ticker LIMIT 10"
        )).fetchall()

    assert len(rows) >= 1
    for timestamp, symbol, bid_price, bid_qty, ask_price, ask_qty in rows:
        assert symbol == "BTCUSDT"
        assert bid_price > 0
        assert ask_price > 0
        assert bid_qty > 0
        assert ask_qty > 0
        assert bid_price <= ask_price
        assert abs(now_ms - timestamp) < 30_000


@pytest.mark.asyncio
async def test_main(tmp_path, monkeypatch):
    """fetch_datas.main() launches WS + db_writer; data lands in DB within 60s."""
    db_url = f"sqlite:///{tmp_path / 'main_test.db'}"
    monkeypatch.setattr(fetch_datas, "DB_URL", db_url)

    symbols_file = tmp_path / "symbols.json"
    symbols_file.write_text(json.dumps(["BTCUSDT", "ETHUSDT"]))
    monkeypatch.setattr(fetch_datas, "SYMBOLS_FILE", str(symbols_file))

    monkeypatch.setattr(fetch_datas, "DB_BATCH_SIZE", 10)

    old_engine = fetch_datas._engine
    old_session = fetch_datas._Session
    fetch_datas._engine = None
    fetch_datas._Session = None

    task = asyncio.create_task(main())

    try:
        engine = fetch_datas.get_engine()
        deadline = asyncio.get_event_loop().time() + 60
        found = set()
        while asyncio.get_event_loop().time() < deadline:
            with engine.connect() as conn:
                rows = conn.execute(text("SELECT DISTINCT symbol FROM book_ticker")).fetchall()
            found = {row[0] for row in rows}
            if {"BTCUSDT", "ETHUSDT"}.issubset(found):
                break
            await asyncio.sleep(0.5)

        missing = {"BTCUSDT", "ETHUSDT"} - found
        assert not missing, f"Timed out waiting for symbols: {missing}"

        with engine.connect() as conn:
            total = conn.execute(text("SELECT COUNT(*) FROM book_ticker")).scalar()
        assert total >= 10

    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        if fetch_datas._engine is not None:
            fetch_datas._engine.dispose(close=True)
        fetch_datas._engine = old_engine
        fetch_datas._Session = old_session
