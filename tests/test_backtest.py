"""Tests for backtest.py: hybrid Python orchestration + C hot-path."""

import json
import math
import os
import sqlite3
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"

from triangle_arb.backtest import close_opportunity, iter_ticks, main


# ==========================
# close_opportunity
# ==========================

class TestCloseOpportunity:
    def test_empty_opportunity_returns_none(self):
        assert close_opportunity([], "A -> B -> C", 5) is None

    def test_single_obs_zero_duration_filtered(self):
        opportunity = [{"timestamp": 1000, "percentage": 0.5}]
        assert close_opportunity(opportunity, "A -> B -> C", 5) is None

    def test_short_duration_filtered(self):
        opportunity = [
            {"timestamp": 1000, "percentage": 0.5},
            {"timestamp": 1003, "percentage": 0.6},
        ]
        assert close_opportunity(opportunity, "A -> B -> C", 5) is None

    def test_valid_opportunity_returns_stats(self):
        opportunity = [
            {"timestamp": 1000, "percentage": 0.3},
            {"timestamp": 1005, "percentage": 0.5},
            {"timestamp": 1010, "percentage": 0.7},
        ]
        stats = close_opportunity(opportunity, "X -> Y -> Z", 5)
        assert stats is not None
        assert stats["label"] == "X -> Y -> Z"
        assert stats["start_timestamp"] == 1000
        assert stats["end_timestamp"] == 1010
        assert stats["duration"] == 10
        assert stats["observations"] == 3
        assert stats["mean_percentage"] == pytest.approx(0.5)
        assert stats["max_percentage"] == 0.7

    def test_p80_with_5_obs(self):
        opportunity = [
            {"timestamp": 0, "percentage": 1.0},
            {"timestamp": 1, "percentage": 2.0},
            {"timestamp": 2, "percentage": 3.0},
            {"timestamp": 3, "percentage": 4.0},
            {"timestamp": 10, "percentage": 5.0},
        ]
        stats = close_opportunity(opportunity, "tri", 5)
        # ceil(5 * 0.8) - 1 = ceil(4.0) - 1 = 3  → percentages_sorted[3] = 4.0
        assert stats["p80"] == 4.0

    def test_p80_with_10_obs(self):
        opportunity = [{"timestamp": i, "percentage": float(i + 1)} for i in range(10)]
        opportunity[-1]["timestamp"] = 100  # ensure duration >= min_duration_ms
        stats = close_opportunity(opportunity, "tri", 5)
        # ceil(10 * 0.8) - 1 = 7  → sorted percentages = [1..10], percentages[7] = 8.0
        assert stats["p80"] == 8.0

    def test_p80_with_1_obs_long_enough(self):
        opportunity = [{"timestamp": 0, "percentage": 42.0}]
        stats = close_opportunity(opportunity, "tri", 0)
        # ceil(1 * 0.8) - 1 = 0  → percentages[0] = 42.0
        assert stats["p80"] == 42.0

    def test_exact_min_ms_boundary(self):
        opportunity = [
            {"timestamp": 0, "percentage": 1.0},
            {"timestamp": 5, "percentage": 2.0},
        ]
        # duration == min_duration_ms (5) should pass (>= check)
        assert close_opportunity(opportunity, "tri", 5) is not None
        # duration < min_duration_ms should fail
        assert close_opportunity(opportunity, "tri", 6) is None


# ==========================
# iter_ticks
# ==========================

class TestIterTicks:
    def _make_db(self, tmp_path, rows):
        db_path = os.path.join(tmp_path, "test.db")
        conn = sqlite3.connect(db_path)
        conn.execute(
            "CREATE TABLE book_ticker ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "timestamp INTEGER, symbol TEXT, "
            "bid_price REAL, bid_quantity REAL, "
            "ask_price REAL, ask_quantity REAL)"
        )
        conn.executemany(
            "INSERT INTO book_ticker (timestamp, symbol, bid_price, bid_quantity, ask_price, ask_quantity) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            rows,
        )
        conn.commit()
        conn.close()
        return db_path

    def test_empty_db(self, tmp_path):
        db_path = self._make_db(tmp_path, [])
        assert list(iter_ticks(db_path)) == []

    def test_returns_rows_in_order(self, tmp_path):
        rows = [
            (100, "BTCUSDT", 50000.0, 1.0, 50001.0, 1.0),
            (101, "ETHUSDT", 3000.0, 10.0, 3001.0, 10.0),
            (100, "XRPUSDT", 1.0, 100.0, 1.01, 100.0),
        ]
        db_path = self._make_db(tmp_path, rows)
        ticks = list(iter_ticks(db_path))
        # ORDER BY timestamp ASC, id ASC
        assert len(ticks) == 3
        assert ticks[0][1] == "BTCUSDT"  # timestamp=100, id=1
        assert ticks[1][1] == "XRPUSDT"  # timestamp=100, id=3
        assert ticks[2][1] == "ETHUSDT"  # timestamp=101, id=2

    def test_partial_consumption_closes_connection(self, tmp_path):
        rows = [(i, "SYM", 1.0, 1.0, 1.0, 1.0) for i in range(100)]
        db_path = self._make_db(tmp_path, rows)
        gen = iter_ticks(db_path)
        first = next(gen)
        assert first[0] == 0
        gen.close()  # should not leak connection

    def test_tuple_shape(self, tmp_path):
        rows = [(1000, "BTCUSDT", 50000.0, 0.5, 50001.0, 0.3)]
        db_path = self._make_db(tmp_path, rows)
        ticks = list(iter_ticks(db_path))
        assert len(ticks) == 1
        timestamp, symbol, bid_price, bid_qty, ask_price, ask_qty = ticks[0]
        assert timestamp == 1000
        assert symbol == "BTCUSDT"
        assert bid_price == 50000.0
        assert bid_qty == 0.5
        assert ask_price == 50001.0
        assert ask_qty == 0.3


# ==========================
# main (integration)
# ==========================

class TestMain:
    def _setup_backtest(self, tmp_path):
        """Create a minimal DB and triangles file for main()."""

        # Triangle: USDT → BTC → ETH → USDT (loaded from fixture)
        data_dir = os.path.join(tmp_path, "datas")
        os.makedirs(data_dir, exist_ok=True)
        tri_path = os.path.join(data_dir, "triangles_resolved.json")
        with open(FIXTURES / "triangles_resolved.json") as src, open(tri_path, "w") as dst:
            dst.write(src.read())

        db_path = os.path.join(tmp_path, "test.db")
        conn = sqlite3.connect(db_path)
        conn.execute(
            "CREATE TABLE book_ticker ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "timestamp INTEGER, symbol TEXT, "
            "bid_price REAL, bid_quantity REAL, "
            "ask_price REAL, ask_quantity REAL)"
        )

        # Timestamps must span > 2 × COOLDOWN_MS (30_000 ms) so that:
        #   - profitable ticks pass the warmup filter (t - t0 >= COOLDOWN_MS)
        #   - the closed opportunity passes the end-of-data cutoff filter
        #     (start_ts <= last_tick_ts - COOLDOWN_MS)
        tick_data = [
            # t=0: warmup tick, unprofitable (populates order books)
            (0, "BTCUSDT", 99.0, 10.0, 100.0, 10.0),
            (0, "ETHBTC", 0.029, 1000.0, 0.03, 1000.0),
            (0, "ETHUSDT", 2.5, 1000.0, 2.6, 1000.0),
        ]
        # Profitable prices: 1/100 * 1/0.03 * 3.1 ≈ 1.033 → ~3% profit
        for i in range(10):
            ts = 30_001 + i
            tick_data.extend([
                (ts, "BTCUSDT", 99.0, 10.0, 100.0, 10.0),
                (ts, "ETHBTC", 0.029, 1000.0, 0.03, 1000.0),
                (ts, "ETHUSDT", 3.1, 1000.0, 3.2, 1000.0),
            ])
        # Unprofitable ticks to close the opportunity
        for i in range(3):
            ts = 30_011 + i
            tick_data.extend([
                (ts, "BTCUSDT", 99.0, 10.0, 100.0, 10.0),
                (ts, "ETHBTC", 0.029, 1000.0, 0.03, 1000.0),
                (ts, "ETHUSDT", 2.5, 1000.0, 2.6, 1000.0),
            ])
        # Buffer tick: pushes last_ts to 60_015 so cutoff=30_015 >= start=30_001
        tick_data.extend([
            (60_015, "BTCUSDT", 99.0, 10.0, 100.0, 10.0),
            (60_015, "ETHBTC", 0.029, 1000.0, 0.03, 1000.0),
            (60_015, "ETHUSDT", 2.5, 1000.0, 2.6, 1000.0),
        ])

        conn.executemany(
            "INSERT INTO book_ticker (timestamp, symbol, bid_price, bid_quantity, ask_price, ask_quantity) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            tick_data,
        )
        conn.commit()
        conn.close()

        return db_path, tri_path

    def test_main_finds_opportunity(self, tmp_path, monkeypatch):
        db_path, tri_path = self._setup_backtest(tmp_path)
        monkeypatch.chdir(tmp_path)

        opportunities = main(db_path=db_path, min_duration_ms=5, taker_fee=0.001)
        assert len(opportunities) >= 1
        opportunity = opportunities[0]
        assert "BTCUSDT" in opportunity["label"]
        assert opportunity["observations"] >= 1
        assert opportunity["mean_percentage"] > 0
        assert opportunity["max_percentage"] > 0
        assert opportunity["duration"] >= 5

    def test_main_exports_json(self, tmp_path, monkeypatch):
        """main() writes opportunities to datas/backtest.json."""
        db_path, tri_path = self._setup_backtest(tmp_path)
        monkeypatch.chdir(tmp_path)

        opportunities = main(db_path=db_path, min_duration_ms=5, taker_fee=0.001)
        json_path = os.path.join(tmp_path, "datas", "backtest.json")
        assert os.path.exists(json_path)
        with open(json_path) as f:
            written = json.load(f)
        assert written == opportunities

    def test_main_no_profitable_triangles(self, tmp_path, monkeypatch):
        """When prices don't support arbitrage, no opportunities found."""

        data_dir = os.path.join(tmp_path, "datas")
        os.makedirs(data_dir, exist_ok=True)
        tri_path = os.path.join(data_dir, "triangles_resolved.json")
        with open(FIXTURES / "triangles_resolved.json") as src, open(tri_path, "w") as dst:
            dst.write(src.read())

        db_path = os.path.join(tmp_path, "test.db")
        conn = sqlite3.connect(db_path)
        conn.execute(
            "CREATE TABLE book_ticker ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "timestamp INTEGER, symbol TEXT, "
            "bid_price REAL, bid_quantity REAL, "
            "ask_price REAL, ask_quantity REAL)"
        )
        # Unprofitable: 1/100 * 1/0.03 * 2.5 = 0.833 < 1
        for timestamp in range(10):
            conn.execute(
                "INSERT INTO book_ticker (timestamp, symbol, bid_price, bid_quantity, ask_price, ask_quantity) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (timestamp, "BTCUSDT", 99.0, 10.0, 100.0, 10.0),
            )
            conn.execute(
                "INSERT INTO book_ticker (timestamp, symbol, bid_price, bid_quantity, ask_price, ask_quantity) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (timestamp, "ETHBTC", 0.029, 1000.0, 0.03, 1000.0),
            )
            conn.execute(
                "INSERT INTO book_ticker (timestamp, symbol, bid_price, bid_quantity, ask_price, ask_quantity) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (timestamp, "ETHUSDT", 2.5, 1000.0, 2.6, 1000.0),
            )
        conn.commit()
        conn.close()

        monkeypatch.chdir(tmp_path)
        opportunities = main(db_path=db_path, min_duration_ms=5, taker_fee=0.001)
        assert len(opportunities) == 0

    def test_main_open_opportunities_closed_at_end(self, tmp_path, monkeypatch):
        """Opportunities still active at end of data are closed."""

        data_dir = os.path.join(tmp_path, "datas")
        os.makedirs(data_dir, exist_ok=True)
        tri_path = os.path.join(data_dir, "triangles_resolved.json")
        with open(FIXTURES / "triangles_resolved.json") as src, open(tri_path, "w") as dst:
            dst.write(src.read())

        db_path = os.path.join(tmp_path, "test.db")
        conn = sqlite3.connect(db_path)
        conn.execute(
            "CREATE TABLE book_ticker ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "timestamp INTEGER, symbol TEXT, "
            "bid_price REAL, bid_quantity REAL, "
            "ask_price REAL, ask_quantity REAL)"
        )

        tick_data = [
            # t=0: warmup tick, unprofitable (populates order books)
            (0, "BTCUSDT", 99.0, 10.0, 100.0, 10.0),
            (0, "ETHBTC", 0.029, 1000.0, 0.03, 1000.0),
            (0, "ETHUSDT", 2.5, 1000.0, 2.6, 1000.0),
        ]
        # Only profitable ticks after warmup — opportunity never closed by unprofitable tick
        for i in range(20):
            ts = 30_001 + i
            tick_data.extend([
                (ts, "BTCUSDT", 99.0, 10.0, 100.0, 10.0),
                (ts, "ETHBTC", 0.029, 1000.0, 0.03, 1000.0),
                (ts, "ETHUSDT", 3.1, 1000.0, 3.2, 1000.0),
            ])
        # Buffer tick: pushes last_ts to 60_025 so cutoff=30_025 >= start=30_001
        tick_data.extend([
            (60_025, "BTCUSDT", 99.0, 10.0, 100.0, 10.0),
            (60_025, "ETHBTC", 0.029, 1000.0, 0.03, 1000.0),
            (60_025, "ETHUSDT", 3.1, 1000.0, 3.2, 1000.0),
        ])

        conn.executemany(
            "INSERT INTO book_ticker (timestamp, symbol, bid_price, bid_quantity, ask_price, ask_quantity) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            tick_data,
        )
        conn.commit()
        conn.close()

        monkeypatch.chdir(tmp_path)
        opportunities = main(db_path=db_path, min_duration_ms=5, taker_fee=0.001)
        # Opportunity was never closed by an unprofitable tick; backtest closes it at end of data
        assert len(opportunities) >= 1
