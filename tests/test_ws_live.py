"""
Functional tests for Binance bookTicker WebSocket.

Launches ws_worker on a few liquid symbols, waits for valid messages,
then cancels. Fails after 20 seconds with no message received.

These tests hit the real Binance WebSocket endpoint and require internet access.
Run with: pytest tests/test_ws_live.py -v
"""

import asyncio
import time

import pytest
import websockets

import triangle_arb.fetch_datas as fetch_datas
from triangle_arb.fetch_datas import ws_worker, build_stream_url

SYMBOLS = ["btcusdt", "ethusdt"]
TIMEOUT_SECONDS = 20


async def _receive_one_tick(symbols: list[str]) -> tuple:
    """Launch ws_worker, wait for one message, cancel, and return it."""
    queue: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(ws_worker(1, symbols, queue))
    try:
        record = await asyncio.wait_for(queue.get(), timeout=TIMEOUT_SECONDS)
        return record
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


def _validate_tick(row: tuple, valid_symbols: set[str]) -> None:
    """Assert that a tick tuple has the correct structure and values."""
    assert isinstance(row, tuple)
    assert len(row) == 7

    timestamp, update_id, symbol, bid_price, bid_qty, ask_price, ask_qty = row

    assert isinstance(timestamp, int)
    assert timestamp > 0
    assert isinstance(update_id, int)
    assert isinstance(symbol, str)
    assert symbol in valid_symbols
    assert isinstance(bid_price, float)
    assert isinstance(ask_price, float)
    assert isinstance(bid_qty, float)
    assert isinstance(ask_qty, float)
    assert bid_price > 0
    assert ask_price > 0
    assert bid_qty > 0
    assert ask_qty > 0
    assert bid_price <= ask_price


@pytest.mark.asyncio
async def test_ws_receives_valid_tick():
    """ws_worker produces at least one valid bookTicker record."""
    row = await _receive_one_tick(SYMBOLS)
    _validate_tick(row, {"BTCUSDT", "ETHUSDT"})


@pytest.mark.asyncio
async def test_ws_receives_multiple_ticks():
    """ws_worker produces multiple ticks within timeout."""
    queue: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(ws_worker(1, SYMBOLS, queue))
    try:
        rows = []
        for _ in range(5):
            row = await asyncio.wait_for(queue.get(), timeout=TIMEOUT_SECONDS)
            rows.append(row)
        assert len(rows) == 5
        for row in rows:
            _validate_tick(row, {"BTCUSDT", "ETHUSDT"})
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


@pytest.mark.asyncio
async def test_ws_timestamps_are_recent():
    """Timestamps should be within the last 30 seconds."""
    row = await _receive_one_tick(SYMBOLS)
    now_ms = int(time.time() * 1000)
    assert abs(now_ms - row[0]) < 30_000


@pytest.mark.asyncio
async def test_ws_single_symbol():
    """ws_worker works with a single symbol."""
    row = await _receive_one_tick(["btcusdt"])
    _validate_tick(row, {"BTCUSDT"})
    assert row[2] == "BTCUSDT"


@pytest.mark.asyncio
async def test_ws_reconnects_after_error(monkeypatch):
    """ws_worker retries after a connection failure and eventually delivers data."""
    monkeypatch.setattr(fetch_datas, "RECONNECT_DELAY", 0.1)

    call_count = 0
    real_connect = websockets.connect

    def flaky_connect(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count <= 2:
            raise ConnectionRefusedError("fake network error")
        return real_connect(*args, **kwargs)

    monkeypatch.setattr("websockets.connect", flaky_connect)

    queue: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(fetch_datas.ws_worker(1, ["btcusdt"], queue))
    try:
        row = await asyncio.wait_for(queue.get(), timeout=TIMEOUT_SECONDS)
        _validate_tick(row, {"BTCUSDT"})
        assert call_count >= 3
    finally:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
