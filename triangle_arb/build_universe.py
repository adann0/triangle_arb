#!/usr/bin/env python3

import logging
import os
import json

import requests

logger = logging.getLogger(__name__)

BASE_ASSET = 'USDT'

# (base_asset, quote_asset) > symbol
type Market = dict[tuple[str, str], str]
# asset > connected assets
type Graph = dict[str, set[str]]
# (from_asset, to_asset)
type Leg = tuple[str, str]
# 3-leg cycle: ((A, B), (B, C), (C, A))
type Triangle = tuple[Leg, Leg, Leg]
# {"symbol", "side", "base_asset", "quote_asset"}
type LegResolved = dict[str, str]
# [leg0, leg1, leg2]
type TriangleResolved = list[LegResolved]


def get_market() -> Market:
    """Fetch all tradeable spot pairs from Binance REST API.

    Calls GET /api/v3/exchangeInfo and filters for pairs where
    isSpotTradingAllowed=True and status=TRADING.

    Returns:
        Market mapping {(base_asset, quote_asset): symbol_name}.
    """
    results = {}

    url = "https://api.binance.com/api/v3/exchangeInfo"
    response = requests.get(url, timeout=10)
    response_data = response.json()
    pairs = response_data['symbols']

    for pair in pairs:
        symbol = pair['symbol']
        base_asset = pair['baseAsset']
        quote_asset = pair['quoteAsset']
        status = pair['status']
        is_spot_trading_allowed = pair['isSpotTradingAllowed']

        if is_spot_trading_allowed and status == 'TRADING':
            results[(base_asset, quote_asset)] = symbol

    return results


def make_graph(pairs: Market) -> Graph:
    """Build a bidirectional adjacency graph from market pairs.

    Each (base, quote) pair creates edges base->quote and quote->base,
    so the graph can be traversed in both directions for triangle detection.

    Returns:
        Graph mapping {asset: set of connected assets}.
    """
    graph = {}

    for base_asset, quote_asset in pairs:
        if base_asset not in graph:
            graph[base_asset] = set()
        if quote_asset not in graph:
            graph[quote_asset] = set()

        graph[base_asset].add(quote_asset)
        graph[quote_asset].add(base_asset)

    return graph


def find_triangles(graph: Graph, base_asset: str) -> list[Triangle]:
    """Find all 3-leg triangular cycles starting and ending at base_asset.

    Enumerates paths base_asset -> A -> B -> base_asset where A != B != base_asset.
    Each triangle is a tuple of 3 legs: ((from, to), (from, to), (from, to)).
    """
    triangles = []
    for asset_origin in graph:
        if asset_origin != base_asset:
            continue
        for asset_leg_1 in graph[asset_origin]:
            for asset_leg_2 in graph[asset_leg_1]:
                if asset_leg_2 == asset_origin:
                    continue
                if asset_origin in graph[asset_leg_2]:
                    triangle = ((asset_origin, asset_leg_1), (asset_leg_1, asset_leg_2), (asset_leg_2, asset_origin))
                    triangles.append(triangle)
    return triangles


def get_side(from_asset: str, to_asset: str, markets: Market) -> tuple[str, str, str, str]:
    """Determine the market symbol and trade side for a from->to asset conversion.

    If we want to go from_asset -> to_asset:
      - If market (to, from) exists: we BUY (spend quote=from to get base=to).
      - If market (from, to) exists: we SELL (sell base=from to get quote=to).

    Returns:
        (symbol, side, base_asset, quote_asset).

    Raises:
        ValueError: if no market exists for this asset pair.
    """
    if (to_asset, from_asset) in markets:
        return markets[(to_asset, from_asset)], "BUY", to_asset, from_asset

    if (from_asset, to_asset) in markets:
        return markets[(from_asset, to_asset)], "SELL", from_asset, to_asset

    raise ValueError(f"No market for {from_asset}->{to_asset}")


def get_symbols_from_triangles(triangles: list[Triangle], market: Market) -> list[str]:
    """Extract all unique market symbols involved in the given triangles.

    Resolves each leg to its market symbol and deduplicates.

    Returns:
        Sorted list of unique symbol strings (e.g. ["BTCUSDT", "ETHBTC", ...]).
    """
    symbols = set()
    for triangle in triangles:
        for from_asset, to_asset in triangle:
            symbol, _, _, _ = get_side(from_asset, to_asset, market)
            symbols.add(symbol)
    return sorted(symbols)


def get_triangles_resolved(triangles: list[Triangle], market: Market) -> list[TriangleResolved]:
    """Convert raw triangles into resolved form with concrete market info.

    Each leg becomes a dict with keys: symbol, side (BUY/SELL),
    base_asset, quote_asset. This resolved form is consumed by
    fetch_datas.py and backtest.py.

    Returns:
        List of resolved triangles, each being a list of 3 leg dicts.
    """
    triangles_resolved = []
    for triangle in triangles:
        triangle_resolved = []
        for from_asset, to_asset in triangle:
            symbol, side, base_asset, quote_asset = get_side(from_asset, to_asset, market)
            triangle_resolved.append({
                'symbol': symbol,
                'side': side,
                'quote_asset': quote_asset,
                'base_asset': base_asset,
            })
        triangles_resolved.append(triangle_resolved)
    return triangles_resolved


def main() -> None:
    """Discover all triangular arbitrage paths from Binance and export them.

    Pipeline: fetch markets -> build graph -> find triangles -> resolve legs.
    Writes three JSON files to datas/:
      - symbols.json: all symbols to subscribe to via WebSocket.
      - triangles.json: raw triangle tuples.
      - triangles_resolved.json: resolved legs with symbol/side/assets.
    """
    market = get_market()
    graph = make_graph(market)
    triangles = find_triangles(graph, base_asset=BASE_ASSET)
    symbols = get_symbols_from_triangles(triangles, market)
    triangles_resolved = get_triangles_resolved(triangles, market)

    os.makedirs('datas', exist_ok=True)

    with open('datas/symbols.json', 'w', encoding='utf-8') as f:
        json.dump(symbols, f, indent=4, ensure_ascii=False)

    with open('datas/triangles.json', 'w', encoding='utf-8') as f:
        json.dump(triangles, f, indent=4, ensure_ascii=False)

    with open('datas/triangles_resolved.json', 'w', encoding='utf-8') as f:
        json.dump(triangles_resolved, f, indent=4, ensure_ascii=False)

    logger.info("OK.")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    main()
