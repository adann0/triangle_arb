#!/usr/bin/env python3

"""Tests for the C extension (batch API + round2)."""

import pytest
from triangle_arb import arb_backtest


# ── Constants ──────────────────────────────────────────────

TAKER_FEE = 0.001
FEE_MULT = 1 - TAKER_FEE

TRI_BUY_BUY_SELL = [
    {"symbol": "BTCUSDT", "side": "BUY"},
    {"symbol": "ETHBTC", "side": "BUY"},
    {"symbol": "ETHUSDT", "side": "SELL"},
]

TRI_BUY_SELL_SELL = [
    {"symbol": "ETHUSDT", "side": "BUY"},
    {"symbol": "ETHBTC", "side": "SELL"},
    {"symbol": "BTCUSDT", "side": "SELL"},
]

TRIANGLES_BOTH = [TRI_BUY_BUY_SELL, TRI_BUY_SELL_SELL]


# ── Helper ─────────────────────────────────────────────────

def _eval(legs, book, fee_mult=FEE_MULT):
    """Evaluate a single triangle via batch API. Returns percentage (positive) or None."""
    context = arb_backtest.create_context([legs])
    for symbol, (bid_price, bid_qty, ask_price, ask_qty) in book.items():
        arb_backtest.process_tick(context, symbol, bid_price, bid_qty, ask_price, ask_qty, fee_mult)
    # Re-tick first leg to get evaluation result
    first_symbol = legs[0]["symbol"]
    bid_price, bid_qty, ask_price, ask_qty = book[first_symbol]
    results = arb_backtest.process_tick(context, first_symbol, bid_price, bid_qty, ask_price, ask_qty, fee_mult)
    for index, percentage in results:
        if index == 0:
            return percentage if percentage >= 0 else None
    return None


# ── round2 ──────────────────────────────────────────────

ROUND2_SAFE_VALUES = [
    1.234, 3.456, 100.555, 0.0, 1.0, 99.99,
    0.035, 0.045, 0.055, 0.095,
    1.005, 4.995, 10.005,
    123456.78, 999999.99, 310000.0, 319373.29,
    0.001, 0.009, 0.004, 0.006,
    -1.235, -100.555,
    50000.0, 310000.0, 319373.294013, 1100.0, 6000.123,
]

ROUND2_BOUNDARY_VALUES = [
    0.005, 0.015, 0.025, 0.065, 0.075, 0.085,
    2.675, 3.145,
    -0.005, -0.015, -2.675,
]


class TestRound2:
    @pytest.mark.parametrize("x", ROUND2_SAFE_VALUES)
    def test_matches_python_round(self, x):
        assert arb_backtest.round2(x) == round(x, 2)

    @pytest.mark.parametrize("x", ROUND2_BOUNDARY_VALUES)
    def test_boundary_divergence_within_one_cent(self, x):
        diff = abs(arb_backtest.round2(x) - round(x, 2))
        assert diff == pytest.approx(0.0, abs=0.011), f"round2({x}) diverges by more than 1 cent"

    def test_uses_bankers_rounding(self):
        assert arb_backtest.round2(0.025) == 0.02  # rint(2.5)=2
        assert arb_backtest.round2(0.035) == 0.04  # rint(3.5)=4

    def test_zero(self):
        assert arb_backtest.round2(0.0) == 0.0

    def test_already_rounded(self):
        assert arb_backtest.round2(1.23) == 1.23

    def test_large_range_fuzz(self):
        for i in range(1000):
            x = i / 100.0
            assert arb_backtest.round2(x) == round(x, 2), f"Mismatch at x={x}"


# ── create_context ──────────────────────────────────────

class TestCreateContext:
    def test_returns_capsule(self):
        context = arb_backtest.create_context(TRIANGLES_BOTH)
        assert context is not None

    def test_empty_triangles(self):
        context = arb_backtest.create_context([])
        assert context is not None

    def test_bad_type_raises(self):
        with pytest.raises(TypeError):
            arb_backtest.create_context("not a list")

    def test_missing_key_raises(self):
        bad = [[{"symbol": "X"}, {"symbol": "Y"}, {"symbol": "Z"}]]
        with pytest.raises(KeyError):
            arb_backtest.create_context(bad)


# ── process_tick ────────────────────────────────────────

class TestProcessTick:
    def test_unknown_symbol_returns_empty(self):
        context = arb_backtest.create_context(TRIANGLES_BOTH)
        results = arb_backtest.process_tick(context, "XYZUSDT", 1.0, 1.0, 1.0, 1.0, 0.999)
        assert results == []

    def test_returns_results_for_impacted_triangles(self):
        context = arb_backtest.create_context(TRIANGLES_BOTH)
        results = arb_backtest.process_tick(context, "ETHBTC", 0.03, 100.0, 0.03, 100.0, 0.999)
        assert len(results) == 2
        for triangle_index, percentage in results:
            assert isinstance(triangle_index, int)
            assert isinstance(percentage, float)

    def test_incomplete_book_returns_negative_percentage(self):
        context = arb_backtest.create_context(TRIANGLES_BOTH)
        results = arb_backtest.process_tick(context, "BTCUSDT", 100.0, 10.0, 100.0, 10.0, 0.999)
        for _, percentage in results:
            assert percentage < 0

    def test_profitable_triangle(self):
        context = arb_backtest.create_context(TRIANGLES_BOTH)
        arb_backtest.process_tick(context, "BTCUSDT", 99.0, 10.0, 100.0, 10.0, 0.999)
        arb_backtest.process_tick(context, "ETHBTC", 0.029, 1000.0, 0.03, 1000.0, 0.999)
        results = arb_backtest.process_tick(context, "ETHUSDT", 3.1, 1000.0, 3.2, 1000.0, 0.999)
        profitable = [percentage for _, percentage in results if percentage >= 0]
        assert len(profitable) >= 1
        assert all(value > 0 for value in profitable)

    def test_book_persists_across_ticks(self):
        context = arb_backtest.create_context(TRIANGLES_BOTH)
        arb_backtest.process_tick(context, "BTCUSDT", 99.0, 10.0, 100.0, 10.0, 0.999)
        arb_backtest.process_tick(context, "ETHBTC", 0.029, 1000.0, 0.03, 1000.0, 0.999)
        results_1 = arb_backtest.process_tick(context, "ETHUSDT", 3.1, 1000.0, 3.2, 1000.0, 0.999)
        results_2 = arb_backtest.process_tick(context, "ETHUSDT", 3.1, 1000.0, 3.2, 1000.0, 0.999)
        assert len(results_1) == len(results_2)
        for (index_1, percentage_1), (index_2, percentage_2) in zip(results_1, results_2):
            assert index_1 == index_2
            assert percentage_1 == pytest.approx(percentage_2)


# ── Evaluation (via batch API) ──────────────────────────

class TestEvaluation:
    def test_profitable_returns_positive_percentage(self):
        book = {
            "BTCUSDT": (50000.0, 10.0, 50000.0, 10.0),
            "ETHBTC":  (0.06, 100.0, 0.06, 100.0),
            "ETHUSDT": (3100.0, 100.0, 3000.0, 100.0),
        }
        percentage = _eval(TRI_BUY_BUY_SELL, book, FEE_MULT)
        assert percentage is not None
        assert percentage > 0

    def test_unprofitable_returns_none(self):
        book = {
            "BTCUSDT": (50000.0, 10.0, 50000.0, 10.0),
            "ETHBTC":  (0.06, 100.0, 0.06, 100.0),
            "ETHUSDT": (2900.0, 100.0, 3000.0, 100.0),
        }
        assert _eval(TRI_BUY_BUY_SELL, book, FEE_MULT) is None

    def test_incomplete_book_returns_none(self):
        context = arb_backtest.create_context([TRI_BUY_BUY_SELL])
        results = arb_backtest.process_tick(context, "BTCUSDT", 50000.0, 10.0, 50000.0, 10.0, FEE_MULT)
        for _, percentage in results:
            assert percentage < 0

    def test_zero_liquidity_returns_none(self):
        book = {
            "BTCUSDT": (50000.0, 10.0, 50000.0, 10.0),
            "ETHBTC":  (0.06, 100.0, 0.06, 100.0),
            "ETHUSDT": (3100.0, 0.0, 3000.0, 100.0),
        }
        assert _eval(TRI_BUY_BUY_SELL, book, FEE_MULT) is None

    def test_tiny_liquidity_returns_none(self):
        book = {
            "BTCUSDT": (50000.0, 0.000001, 50000.0, 0.000001),
            "ETHBTC":  (0.06, 0.000001, 0.06, 0.000001),
            "ETHUSDT": (3100.0, 0.000001, 3000.0, 0.000001),
        }
        assert _eval(TRI_BUY_BUY_SELL, book, FEE_MULT) is None

    def test_breakeven_returns_none(self):
        book = {
            "BTCUSDT": (100.0, 50.0, 100.0, 50.0),
            "ETHBTC":  (0.5, 100.0, 0.5, 100.0),
            "ETHUSDT": (50.0, 200.0, 50.0, 200.0),
        }
        assert _eval(TRI_BUY_BUY_SELL, book, FEE_MULT) is None

    def test_no_fees_any_spread_profitable(self):
        book = {
            "BTCUSDT": (100.0, 50.0, 100.0, 50.0),
            "ETHBTC":  (0.5, 100.0, 0.5, 100.0),
            "ETHUSDT": (50.01, 200.0, 50.0, 200.0),
        }
        percentage = _eval(TRI_BUY_BUY_SELL, book, 1.0)
        assert percentage is not None
        assert percentage > 0

    def test_reverse_triangle_profitable(self):
        book = {
            "ETHUSDT": (3000.0, 100.0, 2900.0, 100.0),
            "ETHBTC":  (0.062, 100.0, 0.06, 100.0),
            "BTCUSDT": (51000.0, 10.0, 50000.0, 10.0),
        }
        percentage = _eval(TRI_BUY_SELL_SELL, book, FEE_MULT)
        assert percentage is not None
        assert percentage > 0

    def test_profitable_exact_percentage(self):
        """Verify exact percentage value with known prices."""
        book = {
            "BTCUSDT": (100.0, 50.0, 100.0, 10.0),
            "ETHBTC":  (0.5, 100.0, 0.5, 100.0),
            "ETHUSDT": (55.0, 200.0, 50.0, 200.0),
        }
        percentage = _eval(TRI_BUY_BUY_SELL, book, FEE_MULT)
        assert percentage is not None
        # max_start=1100, start=round2(1100)=1100
        # sim = 1100/100*0.999/0.5*0.999*55*0.999
        simulation = 1100.0 / 100.0 * 0.999 / 0.5 * 0.999 * 55.0 * 0.999
        end = round(simulation * 100) / 100  # round2
        expected_percentage = ((end / 1100.0) - 1) * 100
        assert percentage == pytest.approx(expected_percentage)

    def test_tiny_max_start_returns_none(self):
        """max_start < $1 is rejected as too small."""
        book = {
            "BTCUSDT": (50000.0, 10.0, 50000.0, 0.000001),
            "ETHBTC":  (0.06, 100.0, 0.06, 100.0),
            "ETHUSDT": (3100.0, 100.0, 3000.0, 100.0),
        }
        assert _eval(TRI_BUY_BUY_SELL, book, FEE_MULT) is None

    def test_small_but_sufficient_liquidity(self):
        """max_start >= $1 should proceed to evaluation."""
        book = {
            "BTCUSDT": (100.0, 10.0, 100.0, 0.02),
            "ETHBTC":  (0.5, 100.0, 0.5, 100.0),
            "ETHUSDT": (55.0, 200.0, 50.0, 200.0),
        }
        percentage = _eval(TRI_BUY_BUY_SELL, book, FEE_MULT)
        assert percentage is not None
        assert percentage > 0

    def test_fees_reduce_profitability(self):
        book = {
            "BTCUSDT": (100.0, 50.0, 100.0, 10.0),
            "ETHBTC":  (0.5, 100.0, 0.5, 100.0),
            "ETHUSDT": (55.0, 200.0, 50.0, 200.0),
        }
        percentage_no_fee = _eval(TRI_BUY_BUY_SELL, book, 1.0)
        percentage_with_fee = _eval(TRI_BUY_BUY_SELL, book, FEE_MULT)
        assert percentage_no_fee is not None
        assert percentage_with_fee is not None
        assert percentage_with_fee < percentage_no_fee
