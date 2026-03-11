#!/usr/bin/env python3

"""
Hybrid triangle arbitrage backtest.

Orchestration (SQLite iteration, opportunity tracking, output) in Python.
Hot-path evaluation in C via arb_backtest batch API (zero-alloc per tick).
"""

import logging
import sqlite3
import json
import math
from collections.abc import Iterator
from datetime import datetime, timezone

from triangle_arb import arb_backtest

logger = logging.getLogger(__name__)

# ==========================
# TYPES
# ==========================

# (timestamp_ms, symbol, bid_price, bid_qty, ask_price, ask_qty)
type Tick = tuple[int, str, float, float, float, float]
# {"timestamp": ms, "percentage": spread %}
type Observation = dict[str, int | float]
# closed opportunity statistics
type OpportunityStats = dict[str, str | int | float]
# triangle identity: ((symbol, side), ...)
type TriKey = tuple[tuple[str, str], ...]

# ==========================
# CONFIG
# ==========================

DB_PATH = "datas/db.sql"
MIN_MS = 5
TAKER_FEE = 0.001  # 0.1%
COOLDOWN_MS = 30_000  # discard opportunities starting in the last 30s of data

# ==========================
# REPLAY
# ==========================

def iter_ticks(db_path: str) -> Iterator[Tick]:
    """Yield tick rows from SQLite ordered by (timestamp ASC, id ASC).

    Each tick is a tuple: (timestamp_ms, symbol, bid_price, bid_qty,
    ask_price, ask_qty). Uses fetchmany(10_000) to avoid loading the
    entire table into memory, and mmap for fast sequential reads.
    """
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA mmap_size=2147483648;")
        cur = conn.execute(
            "SELECT timestamp, symbol, bid_price, bid_quantity, ask_price, ask_quantity "
            "FROM book_ticker ORDER BY timestamp ASC, id ASC"
        )
        while True:
            rows = cur.fetchmany(10_000)
            if not rows:
                break
            yield from rows
    finally:
        conn.close()

# ==========================
# OPPORTUNITY
# ==========================

def close_opportunity(opportunity: list[Observation], label: str, min_duration_ms: int) -> OpportunityStats | None:
    """Finalize an opportunity (consecutive profitable ticks) and compute its stats.

    An opportunity is a list of observations where each observation has a timestamp
    and a spread percentage. The opportunity is discarded if its total duration
    (last - first timestamp) is below min_duration_ms.

    Returns:
        Dict with label, start/end timestamps, duration, observation count,
        mean/max/p80 spread percentages. None if opportunity is too short.
    """
    observation_count = len(opportunity)
    if observation_count == 0:
        return None

    start_timestamp = opportunity[0]["timestamp"]
    end_timestamp = opportunity[-1]["timestamp"]
    duration = end_timestamp - start_timestamp

    if duration < min_duration_ms:
        return None

    percentages = sorted(entry["percentage"] for entry in opportunity)
    return {
        "label": label,
        "start_timestamp": start_timestamp,
        "end_timestamp": end_timestamp,
        "duration": duration,
        "observations": observation_count,
        "mean_percentage": sum(percentages) / observation_count,
        "max_percentage": percentages[-1],
        "p80": percentages[math.ceil(observation_count * 0.8) - 1],
    }

# ==========================
# MAIN
# ==========================

def main(db_path: str = DB_PATH, min_duration_ms: int = MIN_MS, taker_fee: float = TAKER_FEE) -> list[OpportunityStats]:
    """Run the full triangle arbitrage backtest on recorded tick data.

    Replays all ticks from SQLite through the C hot-path (arb_backtest)
    which evaluates every triangle affected by each tick update.

    Tracks "opportunities" (consecutive runs of positive spread) per triangle
    and closes them when the spread turns negative or data ends.

    Results are written to datas/backtest.json and returned.
    """
    with open("datas/triangles_resolved.json", "r", encoding="utf-8") as f:
        triangles_resolved = json.load(f)

    context = arb_backtest.create_context(triangles_resolved)

    # Python-side metadata for opportunity tracking
    triangle_metadata = []
    key_to_label = {}
    for triangle in triangles_resolved:
        key_parts = []
        label_parts = []
        for leg in triangle:
            key_parts.append((leg["symbol"], leg["side"]))
            label_parts.append(leg["symbol"])
        key = tuple(key_parts)
        label = " -> ".join(label_parts)
        triangle_metadata.append((key, label))
        key_to_label[key] = label

    fee_mult = 1 - taker_fee
    active_opportunities = {}
    closed_opportunities = []
    first_timestamp = None

    logger.info("Scanning...")

    tick_count = 0
    for row in iter_ticks(db_path):
        tick_count += 1
        if tick_count % 100_000 == 0:
            logger.info("%dk ticks processed...", tick_count // 1000)

        timestamp = row[0]
        symbol = row[1]

        # Track first timestamp for warmup filtering
        if first_timestamp is None:
            first_timestamp = timestamp

        # Skip the first COOLDOWN_MS: order books are still being populated
        # from the initial WS snapshot, creating phantom spreads.
        if timestamp - first_timestamp < COOLDOWN_MS:
            arb_backtest.process_tick(
                context, symbol, row[2], row[3], row[4], row[5], fee_mult
            )
            continue

        results = arb_backtest.process_tick(
            context, symbol, row[2], row[3], row[4], row[5], fee_mult
        )

        for triangle_index, percentage in results:
            key, label = triangle_metadata[triangle_index]

            if percentage >= 0:
                if key not in active_opportunities:
                    active_opportunities[key] = []
                active_opportunities[key].append({"timestamp": timestamp, "percentage": percentage})
            else:
                if key in active_opportunities:
                    opportunity = active_opportunities.pop(key)
                    stats = close_opportunity(opportunity, label, min_duration_ms)
                    if stats:
                        closed_opportunities.append(stats)

    # Close still-active opportunities at end of data; the cutoff filter below
    # handles stale-book artifacts from dropped WS connections.
    for key, opportunity in active_opportunities.items():
        stats = close_opportunity(opportunity, key_to_label[key], min_duration_ms)
        if stats:
            closed_opportunities.append(stats)

    # Discard opportunities starting in the last COOLDOWN_MS of data: when the
    # WS connection drops, some symbols stop updating while others continue,
    # creating phantom spreads from stale books.
    cutoff = timestamp - COOLDOWN_MS
    closed_opportunities = [r for r in closed_opportunities if r["start_timestamp"] <= cutoff]

    for opp in closed_opportunities:
        start_datetime = datetime.fromtimestamp(opp["start_timestamp"] / 1000, tz=timezone.utc)
        logger.info(
            "[%s] dur=%dms | mean=%+.3f%% | max=%+.3f%% | p80=%+.3f%% | obs=%d | %s",
            start_datetime.strftime('%H:%M:%S.%f')[:-3],
            opp['duration'], opp['mean_percentage'], opp['max_percentage'],
            opp['p80'], opp['observations'], opp['label'],
        )

    with open("datas/backtest.json", "w", encoding="utf-8") as f:
        json.dump(closed_opportunities, f, indent=2)

    logger.info("Done. %d opportunities found, written to datas/backtest.json.", len(closed_opportunities))
    return closed_opportunities


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    main()
