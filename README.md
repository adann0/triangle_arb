# triangle_arb

Triangle arbitrage research on Binance. Collects real-time bookTicker data via WebSocket, discovers all USDT-based triangles from the exchange API, and replays it through a tick-by-tick backtest to identify arbitrage opportunities.

## Architecture

![Architecture](plots/architecture.png)

## Strategy

**Taker/taker on a single exchange.** When the three legs of a triangle (e.g. USDT > BTC > ETH > USDT) yield a positive return net of fees, all three market orders are assumed to execute simultaneously at top-of-book prices.

The backtest aggregates consecutive profitable ticks and applies two filters:

- **MIN_MS** (5ms) : opportunity must persist beyond a single snapshot
- **TAKER_FEE** (0.1%) : applied per leg (3 legs = 0.3% round-trip)

For each opportunity, the backtest records duration, observation count, mean/max/p80 spread.

## Quickstart

```bash
python3.13 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

# Build the C extension
pip install -e .

# 1. Discover triangles and symbols from Binance API
make universe

# 2. Collect bookTicker data (runs indefinitely)
make fetch

# 3. Run backtest on collected data
make backtest

# 4. Generate plots
make plot
```

## Sample Results

~7 hours of data, 1894 triangles: **48 opportunities** detected across 29 unique triangle paths (median duration 143ms, mean spread 0.228%).

Opportunities exist but are ephemeral (median 143ms) and concentrated on exotic pairs. Net-of-fees spreads remain thin (0.2% on average). In practice, capturing these opportunities would require sub-100ms execution latency and a strategy to handle competing triangles sharing the same liquidity.

### Opportunity Timeline

![Opportunity Timeline](plots/opportunity_timeline.png)

Opportunities cluster around market open/close windows (20:00-02:00 UTC). The highest-spread opportunity (~0.97%) appears as an isolated spike near midnight, suggesting a brief liquidity imbalance rather than a persistent mispricing.

### Spread Distribution

![Spread Distribution](plots/spread_distribution.png)

Bimodal distribution: a cluster of low-spread opportunities near 0.01-0.05% (barely above the fee threshold) and a dominant peak around 0.25-0.30%. A long tail extends past 0.7%, but these outliers are rare.

### Duration Distribution

![Duration Distribution](plots/duration_distribution.png)

Durations span 4 orders of magnitude (5ms to 100s+). The mode sits around 5-30ms, with a secondary cluster around 5-10s. Very short-lived opportunities are likely too fast to capture in practice; longer ones suggest structural mispricings on illiquid pairs.

### Spread vs Duration

![Spread vs Duration](plots/spread_vs_duration.png)

No clear correlation between spread and duration. Short opportunities (<100ms) show high variance in spread, while longer ones (>1s) tend to converge around 0.25-0.30%. The median duration of 143ms is marked: roughly half of all opportunities vanish in under 150ms, which in practice would be hard to capture without co-located infrastructure.

### Top Triangles

![Top Triangles](plots/top_triangles.png)

WIFUSDT -> WIFIDR -> USDTIDR dominates with 11 opportunities. TRY and IDR pairs (fiat-routed paths) appear frequently in the top 20, suggesting that exotic quote currencies create persistent pricing inefficiencies. BTC-routed triangles (ONGBTC, STEEMBTC) also appear with higher mean spreads.

### Activity by Hour

![Activity by Hour](plots/opportunities_per_hour.png)

Activity peaks at 00:00 and 02:00 UTC with the highest mean spreads (~0.35% at midnight). A secondary cluster around 20:00 UTC (US market close) shows high count but lower average spread.

## C Extension

The inner loop evaluates ~1900 triangles per impacted tick across 100M+ rows. A pure Python implementation is too slow for this volume.

The C extension (`triangle_arb/arb_backtest.c`) exposes a **batch API** with zero per-tick allocation:

```
context = create_context(triangles)      # one-time setup: symbol table + triangle index
results = process_tick(context, ...)     # O(1) book update + evaluate impacted triangles
```

Internally: FNV-1a symbol hashing, flat triangle array, precomputed symbol-to-triangle mapping. No Python dict/list construction in the hot path.

## Tests

```bash
make test
```

- **Unit tests** : C extension batch API (create\_context, process\_tick, round2), evaluation logic, pure Python evaluation, triangle preprocessing
- **Integration tests** : backtest pipeline (opportunity detection, open opportunity closure, p80 percentile), SQLite iteration, DB writer, heartbeat
- **Functional tests** : live WebSocket (tick validation, multi-tick, timestamps, reconnect), pipeline end-to-end (ws\_worker + db\_writer + main)

## Database Choice

SQLite offers a single portable file, transactional consistency, and minimal setup. Columnar formats (Parquet) would suit larger-scale pipelines but add complexity beyond the scope of this project.

## Known Limitations

This is a research project, not a production trading system.

- **Top-of-book only** : profitability computed from best bid/ask; volume-weighted execution not modeled
- **Static fee model** : constant 0.1% taker fee per leg; fee tiers, maker rebates, BNB discount not modeled
- **No execution simulation** : measures opportunity existence, not capture probability
- **No latency model** : real execution takes 1-10ms; MIN_MS partially compensates
- **No liquidity consumption** : order book is static per snapshot; the same liquidity can appear in multiple overlapping opportunities
- **No correlated opportunity filtering** : overlapping triangles sharing a leg would compete for the same liquidity
- **USDT round-trip only** : all cycles start and end in USDT; multi-stablecoin inventory would reduce unnecessary conversion legs

## TODO

- **Multi-stablecoin inventory** : hold capital across USDT/USDC/TRY/FDUSD; evaluate 2-leg arbitrages between stablecoin pairs instead of forcing USDT round-trips
- **Correlated opportunity detection** : group simultaneously active opportunities sharing liquidity to avoid double-counting
- **Latency simulation** : measure real WebSocket-to-execution round-trip and subtract from opportunity windows
