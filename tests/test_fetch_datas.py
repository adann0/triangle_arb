#!/usr/bin/env python3

import asyncio
import json

import pytest
from sqlalchemy import text

import triangle_arb.fetch_datas as fetch_datas
from triangle_arb.fetch_datas import (
    BookTicker,
    build_stream_url,
    chunked,
    get_engine,
    get_session,
    load_symbols,
)


class TestChunked:
    def test_even_split(self):
        assert chunked([1, 2, 3, 4], 2) == [[1, 2], [3, 4]]

    def test_uneven_split(self):
        assert chunked([1, 2, 3, 4, 5], 2) == [[1, 2], [3, 4], [5]]

    def test_chunk_larger_than_list(self):
        assert chunked([1, 2], 10) == [[1, 2]]

    def test_empty_list(self):
        assert chunked([], 5) == []

    def test_single_element_chunks(self):
        assert chunked([1, 2, 3], 1) == [[1], [2], [3]]


class TestBuildStreamUrl:
    def test_single_symbol(self):
        url = build_stream_url(["btcusdt"])
        assert url == "wss://stream.binance.com:9443/stream?streams=btcusdt@bookTicker"

    def test_multiple_symbols(self):
        url = build_stream_url(["btcusdt", "ethusdt"])
        assert "btcusdt@bookTicker" in url
        assert "ethusdt@bookTicker" in url
        # streams are separated by /
        assert "btcusdt@bookTicker/ethusdt@bookTicker" in url

    def test_empty_symbols(self):
        url = build_stream_url([])
        assert url == "wss://stream.binance.com:9443/stream?streams="

    def test_stream_separator_is_slash(self):
        url = build_stream_url(["a", "b", "c"])
        streams_part = url.split("streams=")[1]
        assert streams_part == "a@bookTicker/b@bookTicker/c@bookTicker"


# ── Lazy DB init ──────────────────────────────────────────

class TestLazyDbInit:
    def test_no_eager_engine_at_module_level(self):
        """The module should not create an engine at import time.
        We verify by checking the sentinel _engine is None after a fresh reload."""
        # Save and clear cached state
        old_engine = fetch_datas._engine
        old_session = fetch_datas._Session
        try:
            fetch_datas._engine = None
            fetch_datas._Session = None
            # No engine exists yet: importing helpers should not trigger creation
            _ = fetch_datas.chunked([1, 2, 3], 2)
            _ = fetch_datas.build_stream_url(["btcusdt"])
            assert fetch_datas._engine is None
            assert fetch_datas._Session is None
        finally:
            fetch_datas._engine = old_engine
            fetch_datas._Session = old_session

    def test_get_engine_returns_engine(self):
        engine = get_engine()
        assert engine is not None

    def test_get_session_returns_callable(self):
        SessionClass = get_session()
        assert callable(SessionClass)

    def test_get_engine_is_singleton(self):
        e1 = get_engine()
        e2 = get_engine()
        assert e1 is e2

    def test_get_session_is_singleton(self):
        s1 = get_session()
        s2 = get_session()
        assert s1 is s2


# ── load_symbols ─────────────────────────────────────────

class TestLoadSymbols:
    def test_loads_and_lowercases(self, tmp_path, monkeypatch):
        symbols_file = tmp_path / "symbols.json"
        symbols_file.write_text(json.dumps(["BTCUSDT", "ETHUSDT"]))
        monkeypatch.setattr("triangle_arb.fetch_datas.SYMBOLS_FILE", str(symbols_file))
        result = load_symbols()
        assert result == ["btcusdt", "ethusdt"]

    def test_empty_list(self, tmp_path, monkeypatch):
        symbols_file = tmp_path / "symbols.json"
        symbols_file.write_text(json.dumps([]))
        monkeypatch.setattr("triangle_arb.fetch_datas.SYMBOLS_FILE", str(symbols_file))
        result = load_symbols()
        assert result == []

    def test_preserves_order(self, tmp_path, monkeypatch):
        symbols_file = tmp_path / "symbols.json"
        symbols_file.write_text(json.dumps(["ZZZ", "AAA", "MMM"]))
        monkeypatch.setattr("triangle_arb.fetch_datas.SYMBOLS_FILE", str(symbols_file))
        result = load_symbols()
        assert result == ["zzz", "aaa", "mmm"]


# ── BookTicker model ─────────────────────────────────────

class TestBookTickerModel:
    def test_create_instance(self):
        bt = BookTicker(
            timestamp=1000,
            update_id=42,
            symbol="BTCUSDT",
            bid_price=50000.0,
            bid_quantity=1.5,
            ask_price=50001.0,
            ask_quantity=2.0,
        )
        assert bt.symbol == "BTCUSDT"
        assert bt.bid_price == 50000.0
        assert bt.ask_price == 50001.0

    def test_table_name(self):
        assert BookTicker.__tablename__ == "book_ticker"


# ── DB integration ───────────────────────────────────────

class TestSqlitePragmas:
    def test_wal_and_pragmas_set(self, tmp_path, monkeypatch):
        """get_engine() should set WAL mode, synchronous=NORMAL, busy_timeout=30000."""
        db_url = f"sqlite:///{tmp_path / 'pragma_test.db'}"
        monkeypatch.setattr("triangle_arb.fetch_datas.DB_URL", db_url)

        old_engine = fetch_datas._engine
        old_session = fetch_datas._Session
        fetch_datas._engine = None
        fetch_datas._Session = None

        try:
            engine = fetch_datas.get_engine()
            with engine.connect() as conn:
                journal = conn.execute(text("PRAGMA journal_mode")).scalar()
                sync = conn.execute(text("PRAGMA synchronous")).scalar()
                busy = conn.execute(text("PRAGMA busy_timeout")).scalar()

            assert journal == "wal"
            assert sync == 1  # NORMAL = 1
            assert busy == 30000
            engine.dispose()
        finally:
            fetch_datas._engine = old_engine
            fetch_datas._Session = old_session


class TestWsWorkerBackoff:
    @pytest.mark.asyncio
    async def test_exponential_backoff(self, monkeypatch):
        """ws_worker doubles the delay on each consecutive failure, capped at RECONNECT_MAX_DELAY."""
        monkeypatch.setattr(fetch_datas, "RECONNECT_DELAY", 1)
        monkeypatch.setattr(fetch_datas, "RECONNECT_MAX_DELAY", 8)

        sleep_delays = []
        real_sleep = asyncio.sleep

        async def mock_sleep(delay):
            sleep_delays.append(delay)
            if len(sleep_delays) >= 5:
                raise asyncio.CancelledError
            await real_sleep(0)

        monkeypatch.setattr(asyncio, "sleep", mock_sleep)

        def mock_connect(*args, **kwargs):
            raise ConnectionRefusedError("fake")

        monkeypatch.setattr("websockets.connect", mock_connect)

        queue: asyncio.Queue = asyncio.Queue()
        task = asyncio.create_task(fetch_datas.ws_worker(1, ["btcusdt"], queue))
        await asyncio.gather(task, return_exceptions=True)

        assert sleep_delays == [1, 2, 4, 8, 8]

    @pytest.mark.asyncio
    async def test_backoff_resets_on_successful_connect(self, monkeypatch):
        """Delay resets to RECONNECT_DELAY after a successful connection."""
        monkeypatch.setattr(fetch_datas, "RECONNECT_DELAY", 1)
        monkeypatch.setattr(fetch_datas, "RECONNECT_MAX_DELAY", 60)

        sleep_delays = []
        call_count = 0

        async def mock_sleep(delay):
            sleep_delays.append(delay)
            if len(sleep_delays) >= 3:
                raise asyncio.CancelledError
            await asyncio.sleep.__wrapped__(0) if hasattr(asyncio.sleep, '__wrapped__') else None

        monkeypatch.setattr(asyncio, "sleep", mock_sleep)

        class FakeWs:
            def __init__(self):
                self.recv_count = 0

            async def recv(self):
                self.recv_count += 1
                raise Exception("connection lost")

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

        def mock_connect(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                raise ConnectionRefusedError("fail first")
            return FakeWs()

        monkeypatch.setattr("websockets.connect", mock_connect)

        queue: asyncio.Queue = asyncio.Queue()
        task = asyncio.create_task(fetch_datas.ws_worker(1, ["btcusdt"], queue))
        await asyncio.gather(task, return_exceptions=True)

        # First failure: delay=1, then connect succeeds (resets to 1), then recv fails: delay=1
        assert sleep_delays[0] == 1  # first connection failure
        assert sleep_delays[1] == 1  # after successful connect, delay was reset


class TestDbWriterShutdown:
    @pytest.mark.asyncio
    async def test_cancel_flushes_buffer(self, tmp_path, monkeypatch):
        """Cancelling db_writer flushes remaining rows in the buffer."""
        db_url = f"sqlite:///{tmp_path / 'flush.db'}"
        monkeypatch.setattr(fetch_datas, "DB_URL", db_url)
        monkeypatch.setattr(fetch_datas, "DB_BATCH_SIZE", 9999)

        old_engine = fetch_datas._engine
        old_session = fetch_datas._Session
        fetch_datas._engine = None
        fetch_datas._Session = None

        try:
            fetch_datas.get_engine()

            queue: asyncio.Queue = asyncio.Queue()
            for i in range(3):
                await queue.put((1000 + i, i, "BTCUSDT", 50000.0, 1.0, 50001.0, 1.0))

            task = asyncio.create_task(fetch_datas.db_writer(queue))
            await asyncio.sleep(0.05)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

            # All 3 rows should have been flushed on cancel
            with fetch_datas.get_engine().connect() as conn:
                count = conn.execute(text("SELECT COUNT(*) FROM book_ticker")).scalar()
            assert count == 3
        finally:
            fetch_datas._engine.dispose()
            fetch_datas._engine = old_engine
            fetch_datas._Session = old_session


class TestDbIntegration:
    def test_insert_and_query_book_ticker(self, tmp_path, monkeypatch):
        """Full round-trip: get_engine creates the table, get_session inserts and queries."""
        # Point DB to a temp file so we don't pollute the project
        db_url = f"sqlite:///{tmp_path / 'test.db'}"
        monkeypatch.setattr("triangle_arb.fetch_datas.DB_URL", db_url)

        # Reset singletons so get_engine picks up the new DB_URL
        old_engine = fetch_datas._engine
        old_session = fetch_datas._Session
        fetch_datas._engine = None
        fetch_datas._Session = None

        try:
            session = fetch_datas.get_session()()

            bt = fetch_datas.BookTicker(
                timestamp=1000,
                update_id=42,
                symbol="BTCUSDT",
                bid_price=50000.0,
                bid_quantity=1.5,
                ask_price=50001.0,
                ask_quantity=2.0,
            )
            session.add(bt)
            session.commit()

            rows = session.query(fetch_datas.BookTicker).all()
            assert len(rows) == 1
            assert rows[0].symbol == "BTCUSDT"
            assert rows[0].bid_price == 50000.0
            assert rows[0].timestamp == 1000

            session.close()
            fetch_datas._engine.dispose()
        finally:
            fetch_datas._engine = old_engine
            fetch_datas._Session = old_session
