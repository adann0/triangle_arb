#!/usr/bin/env python3

"""Tests for build_universe.py."""

import json
from unittest.mock import Mock

import pytest

from triangle_arb import build_universe


# ── Fake Binance API response ────────────────────────────

FAKE_EXCHANGE_INFO = {
    "symbols": [
        {"symbol": "BTCUSDT", "baseAsset": "BTC", "quoteAsset": "USDT", "status": "TRADING", "isSpotTradingAllowed": True},
        {"symbol": "ETHUSDT", "baseAsset": "ETH", "quoteAsset": "USDT", "status": "TRADING", "isSpotTradingAllowed": True},
        {"symbol": "ETHBTC",  "baseAsset": "ETH", "quoteAsset": "BTC",  "status": "TRADING", "isSpotTradingAllowed": True},
        {"symbol": "XRPUSDT", "baseAsset": "XRP", "quoteAsset": "USDT", "status": "TRADING", "isSpotTradingAllowed": True},
        {"symbol": "XRPBTC",  "baseAsset": "XRP", "quoteAsset": "BTC",  "status": "TRADING", "isSpotTradingAllowed": True},
        {"symbol": "DEADCOIN","baseAsset": "DEAD","quoteAsset": "USDT", "status": "BREAK",   "isSpotTradingAllowed": False},
    ]
}


@pytest.fixture
def mock_api(monkeypatch):
    """Mock requests.get to return fake Binance exchange info."""
    fake_resp = Mock()
    fake_resp.json.return_value = FAKE_EXCHANGE_INFO
    monkeypatch.setattr("requests.get", lambda *a, **kw: fake_resp)


@pytest.fixture
def market(mock_api):
    """Build a market dict from mocked API."""
    return build_universe.get_market()


# ── get_market ────────────────────────────────────────────

class TestGetMarket:
    def test_returns_active_pairs_only(self, market):
        assert ("BTC", "USDT") in market
        assert ("ETH", "USDT") in market
        assert ("ETH", "BTC") in market
        assert ("DEAD", "USDT") not in market

    def test_symbol_values(self, market):
        assert market[("BTC", "USDT")] == "BTCUSDT"
        assert market[("ETH", "BTC")] == "ETHBTC"

    def test_exact_active_count(self, market):
        """5 active TRADING pairs in fake data (DEADCOIN excluded)."""
        assert len(market) == 5


# ── make_graph ────────────────────────────────────────────

class TestMakeGraph:
    def test_bidirectional_edges(self, market):
        graph = build_universe.make_graph(market)
        assert "USDT" in graph["BTC"]
        assert "BTC" in graph["USDT"]

    def test_all_assets_present(self, market):
        graph = build_universe.make_graph(market)
        for asset in ["BTC", "ETH", "USDT", "XRP"]:
            assert asset in graph

    def test_dead_asset_absent(self, market):
        graph = build_universe.make_graph(market)
        assert "DEAD" not in graph

    def test_empty_market(self):
        graph = build_universe.make_graph({})
        assert graph == {}

    def test_exact_neighbor_sets(self, market):
        graph = build_universe.make_graph(market)
        assert graph["BTC"] == {"USDT", "ETH", "XRP"}
        assert graph["ETH"] == {"USDT", "BTC"}
        assert graph["XRP"] == {"USDT", "BTC"}
        assert graph["USDT"] == {"BTC", "ETH", "XRP"}


# ── find_triangles ────────────────────────────────────────

class TestFindTriangles:
    def test_finds_triangles_from_usdt(self, market):
        graph = build_universe.make_graph(market)
        triangles = build_universe.find_triangles(graph, "USDT")
        assert len(triangles) > 0

    def test_triangle_structure(self, market):
        graph = build_universe.make_graph(market)
        triangles = build_universe.find_triangles(graph, "USDT")
        for triangle in triangles:
            assert len(triangle) == 3
            for leg in triangle:
                assert len(leg) == 2

    def test_triangles_start_and_end_at_base(self, market):
        graph = build_universe.make_graph(market)
        triangles = build_universe.find_triangles(graph, "USDT")
        for triangle in triangles:
            assert triangle[0][0] == "USDT"
            assert triangle[2][1] == "USDT"

    def test_no_triangles_for_isolated_asset(self):
        graph = {"LONELY": set()}
        triangles = build_universe.find_triangles(graph, "LONELY")
        assert triangles == []

    def test_exact_triangle_count(self, market):
        """BTC/ETH/XRP connected to USDT, ETH+XRP connected to BTC: 4 triangles."""
        graph = build_universe.make_graph(market)
        triangles = build_universe.find_triangles(graph, "USDT")
        assert len(triangles) == 4

    def test_no_triangle_when_no_return_path(self):
        """Two assets connected but no cycle back to base."""
        graph = {"A": {"B"}, "B": {"A"}}
        triangles = build_universe.find_triangles(graph, "A")
        assert triangles == []

    def test_no_duplicate_triangles(self, market):
        graph = build_universe.make_graph(market)
        triangles = build_universe.find_triangles(graph, "USDT")
        assert len(triangles) == len(set(triangles))


# ── get_side ──────────────────────────────────────────────

class TestGetSide:
    def test_buy_side(self, market):
        symbol, side, base, quote = build_universe.get_side("USDT", "BTC", market)
        assert symbol == "BTCUSDT"
        assert side == "BUY"

    def test_sell_side(self, market):
        symbol, side, base, quote = build_universe.get_side("BTC", "USDT", market)
        assert symbol == "BTCUSDT"
        assert side == "SELL"

    def test_no_market_raises(self, market):
        with pytest.raises(ValueError, match="No market"):
            build_universe.get_side("USDT", "FAKE", market)

    def test_get_side_returns_base_quote(self, market):
        symbol, side, base, quote = build_universe.get_side("USDT", "BTC", market)
        assert base == "BTC"
        assert quote == "USDT"

    def test_get_side_sell_returns_base_quote(self, market):
        symbol, side, base, quote = build_universe.get_side("BTC", "USDT", market)
        assert base == "BTC"
        assert quote == "USDT"

    def test_buy_takes_priority_when_both_markets_exist(self):
        market_both = {
            ("BTC", "USDT"): "BTCUSDT",
            ("USDT", "BTC"): "USDTBTC",
        }
        symbol, side, base, quote = build_universe.get_side("USDT", "BTC", market_both)
        assert symbol == "BTCUSDT"
        assert side == "BUY"


# ── get_triangles_resolved ────────────────────────────────

class TestGetTrianglesResolved:
    def test_resolved_structure(self, market):
        graph = build_universe.make_graph(market)
        triangles = build_universe.find_triangles(graph, "USDT")
        resolved = build_universe.get_triangles_resolved(triangles, market)

        assert len(resolved) == len(triangles)
        for triangle in resolved:
            assert len(triangle) == 3
            for leg in triangle:
                assert "symbol" in leg
                assert "side" in leg
                assert leg["side"] in ("BUY", "SELL")

    def test_resolved_symbols_are_valid(self, market):
        graph = build_universe.make_graph(market)
        triangles = build_universe.find_triangles(graph, "USDT")
        resolved = build_universe.get_triangles_resolved(triangles, market)

        valid_symbols = set(market.values())
        for triangle in resolved:
            for leg in triangle:
                assert leg["symbol"] in valid_symbols

    def test_resolved_contains_base_quote(self, market):
        graph = build_universe.make_graph(market)
        triangles = build_universe.find_triangles(graph, "USDT")
        resolved = build_universe.get_triangles_resolved(triangles, market)
        for triangle in resolved:
            for leg in triangle:
                assert "base_asset" in leg
                assert "quote_asset" in leg

    def test_resolved_exact_triangle_usdt_btc_eth(self, market):
        raw_triangle = [
            (("USDT", "BTC"), ("BTC", "ETH"), ("ETH", "USDT")),
        ]
        resolved = build_universe.get_triangles_resolved(raw_triangle, market)
        assert len(resolved) == 1
        legs = resolved[0]
        assert legs[0]["symbol"] == "BTCUSDT"
        assert legs[0]["side"] == "BUY"
        assert legs[1]["symbol"] == "ETHBTC"
        assert legs[1]["side"] == "BUY"
        assert legs[2]["symbol"] == "ETHUSDT"
        assert legs[2]["side"] == "SELL"

    def test_resolved_reverse_triangle(self, market):
        raw_triangle = [
            (("USDT", "ETH"), ("ETH", "BTC"), ("BTC", "USDT")),
        ]
        resolved = build_universe.get_triangles_resolved(raw_triangle, market)
        legs = resolved[0]
        assert legs[0]["symbol"] == "ETHUSDT"
        assert legs[0]["side"] == "BUY"
        assert legs[1]["symbol"] == "ETHBTC"
        assert legs[1]["side"] == "SELL"
        assert legs[2]["symbol"] == "BTCUSDT"
        assert legs[2]["side"] == "SELL"


# ── get_symbols_from_triangles ───────────────────────────

class TestGetSymbolsFromTriangles:
    def test_returns_sorted_symbols(self, market):
        graph = build_universe.make_graph(market)
        triangles = build_universe.find_triangles(graph, "USDT")
        symbols = build_universe.get_symbols_from_triangles(triangles, market)
        assert symbols == sorted(symbols)

    def test_no_duplicates(self, market):
        graph = build_universe.make_graph(market)
        triangles = build_universe.find_triangles(graph, "USDT")
        symbols = build_universe.get_symbols_from_triangles(triangles, market)
        assert len(symbols) == len(set(symbols))

    def test_all_symbols_are_valid(self, market):
        graph = build_universe.make_graph(market)
        triangles = build_universe.find_triangles(graph, "USDT")
        symbols = build_universe.get_symbols_from_triangles(triangles, market)
        valid_symbols = set(market.values())
        for s in symbols:
            assert s in valid_symbols


# ── main ──────────────────────────────────────────────────

class TestMain:
    def test_writes_symbols_json(self, mock_api, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        build_universe.main()
        path = tmp_path / "datas" / "symbols.json"
        assert path.exists()
        symbols = json.loads(path.read_text())
        assert isinstance(symbols, list)
        assert len(symbols) > 0

    def test_writes_triangles_resolved_json(self, mock_api, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        build_universe.main()
        path = tmp_path / "datas" / "triangles_resolved.json"
        assert path.exists()
        resolved = json.loads(path.read_text())
        assert isinstance(resolved, list)
        for triangle in resolved:
            assert len(triangle) == 3

    def test_writes_triangles_json(self, mock_api, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        build_universe.main()
        path = tmp_path / "datas" / "triangles.json"
        assert path.exists()
        triangles = json.loads(path.read_text())
        assert isinstance(triangles, list)
        assert len(triangles) > 0

    def test_symbols_json_matches_runtime(self, mock_api, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        build_universe.main()

        market = build_universe.get_market()
        graph = build_universe.make_graph(market)
        triangles = build_universe.find_triangles(graph, "USDT")
        expected = build_universe.get_symbols_from_triangles(triangles, market)

        path = tmp_path / "datas" / "symbols.json"
        written = json.loads(path.read_text())
        assert written == expected

    def test_triangles_resolved_json_matches_runtime(self, mock_api, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        build_universe.main()

        market = build_universe.get_market()
        graph = build_universe.make_graph(market)
        triangles = build_universe.find_triangles(graph, "USDT")
        expected = build_universe.get_triangles_resolved(triangles, market)

        path = tmp_path / "datas" / "triangles_resolved.json"
        written = json.loads(path.read_text())
        assert written == expected
