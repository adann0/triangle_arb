#!/usr/bin/env python3

"""Backtest result visualisation. Generates PNGs in plots/."""

import json
import logging
import os
from collections import defaultdict
from datetime import datetime, timezone

import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
from matplotlib.axes import Axes
from matplotlib.figure import Figure
import numpy as np

logger = logging.getLogger(__name__)

# ==========================
# TYPES
# ==========================

type OpportunityStats = dict[str, str | int | float]

# ==========================
# THEME (GitHub Dark)
# ==========================

BG = "#0D1117"
GRID = "#21262D"
TEXT = "#E6EDF3"
ACCENT_COLOURS = [
    "#58A6FF",  # blue
    "#3FB950",  # green
    "#D29922",  # yellow
    "#F85149",  # red
    "#BC8CFF",  # purple
    "#39D2C0",  # teal
    "#DB61A2",  # pink
    "#F0883E",  # orange
]


def apply_style(ax: Axes) -> None:
    """Apply GitHub Dark theme to a matplotlib axes."""
    ax.set_facecolor(BG)
    ax.figure.set_facecolor(BG)
    ax.tick_params(colors=TEXT, labelsize=9)
    ax.xaxis.label.set_color(TEXT)
    ax.yaxis.label.set_color(TEXT)
    ax.title.set_color(TEXT)
    ax.grid(True, color=GRID, linewidth=0.5)
    for spine in ax.spines.values():
        spine.set_color(GRID)


def save_fig(fig: Figure, path: str) -> None:
    """Save a figure to disk as PNG and close it."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fig.savefig(path, dpi=150, bbox_inches="tight", facecolor=BG)
    plt.close(fig)
    logger.info("  %s", path)


def load_data(path: str = "datas/backtest.json") -> list[OpportunityStats]:
    """Load backtest results from JSON."""
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


# ==========================
# 1. Opportunity timeline
# ==========================

def plot_opportunity_timeline(opportunities: list[OpportunityStats]) -> None:
    """Scatter plot of opportunities over time, y=mean spread %, colored by triangle."""
    sorted_opportunities = sorted(opportunities, key=lambda opportunity: opportunity["start_timestamp"])

    labels = list({opportunity["label"] for opportunity in sorted_opportunities})
    label_to_colour = {label: ACCENT_COLOURS[i % len(ACCENT_COLOURS)] for i, label in enumerate(labels)}

    fig, ax = plt.subplots(figsize=(12, 5))
    apply_style(ax)

    for opportunity in sorted_opportunities:
        timestamp = datetime.fromtimestamp(opportunity["start_timestamp"] / 1000, tz=timezone.utc)
        colour = label_to_colour[opportunity["label"]]
        ax.scatter(timestamp, opportunity["mean_percentage"], color=colour, alpha=0.6, s=20, edgecolors="none")

    ax.set_xlabel("Time (UTC)")
    ax.set_ylabel("Mean Spread (%)")
    ax.set_title("Arbitrage Opportunities Over Time")
    fig.autofmt_xdate()
    save_fig(fig, "plots/opportunity_timeline.png")


# ==========================
# 2. Spread distribution
# ==========================

def plot_spread_distribution(opportunities: list[OpportunityStats]) -> None:
    """Histogram of mean spread percentages across all opportunities."""
    spreads = [opportunity["mean_percentage"] for opportunity in opportunities]

    fig, ax = plt.subplots(figsize=(8, 4))
    apply_style(ax)
    ax.hist(spreads, bins=40, color=ACCENT_COLOURS[1], edgecolor=GRID, alpha=0.85)
    ax.set_xlabel("Mean Spread (%)")
    ax.set_ylabel("Count")
    ax.set_title("Distribution of Opportunity Spreads")
    save_fig(fig, "plots/spread_distribution.png")


# ==========================
# 3. Duration distribution
# ==========================

def plot_duration_distribution(opportunities: list[OpportunityStats]) -> None:
    """Histogram of opportunity durations on a log scale."""
    durations = [opportunity["duration"] for opportunity in opportunities]

    fig, ax = plt.subplots(figsize=(8, 4))
    apply_style(ax)

    log_durations = np.log10(np.array(durations, dtype=float).clip(min=1))
    bins = np.linspace(log_durations.min(), log_durations.max(), 40)
    ax.hist(log_durations, bins=bins, color=ACCENT_COLOURS[0], edgecolor=GRID, alpha=0.85)

    ax.set_xlabel("Duration")
    ax.set_ylabel("Count")
    ax.set_title("Distribution of Opportunity Durations")
    ax.xaxis.set_major_formatter(mticker.FuncFormatter(
        lambda value, _: f"{10**value:.0f}ms" if 10**value < 1000 else f"{10**value/1000:.1f}s"
    ))
    save_fig(fig, "plots/duration_distribution.png")


# ==========================
# 4. Opportunities per hour
# ==========================

def plot_opportunities_per_hour(opportunities: list[OpportunityStats]) -> None:
    """Bar chart of opportunity count per hour with mean spread overlay.

    Only hours that contain at least one opportunity are displayed, so hours
    outside the data collection window do not appear as misleading zeros.
    """
    counts: dict[int, int] = {}
    spread_sums: dict[int, float] = {}

    for opportunity in opportunities:
        hour = datetime.fromtimestamp(opportunity["start_timestamp"] / 1000, tz=timezone.utc).hour
        counts[hour] = counts.get(hour, 0) + 1
        spread_sums[hour] = spread_sums.get(hour, 0.0) + opportunity["mean_percentage"]

    # Sort chronologically: if data spans midnight (e.g. 19..02),
    # place post-midnight hours after pre-midnight ones.
    min_hour = min(counts.keys())
    max_hour = max(counts.keys())
    wraps_midnight = max_hour - min_hour > 12
    hours = sorted(counts.keys(), key=lambda h: h if not wraps_midnight else (h if h >= 12 else h + 24))
    hour_counts = [counts[hour] for hour in hours]
    mean_spreads = [spread_sums[hour] / counts[hour] for hour in hours]
    hour_labels = [f"{hour:02d}" for hour in hours]

    fig, ax1 = plt.subplots(figsize=(max(6, len(hours) * 0.8), 4))
    apply_style(ax1)

    x_positions = np.arange(len(hours))
    ax1.bar(x_positions, hour_counts, color=ACCENT_COLOURS[0], alpha=0.7, label="Opportunities")
    ax1.set_xlabel("Hour (UTC)")
    ax1.set_ylabel("# Opportunities")
    ax1.set_title("Activity by Hour of Day")
    ax1.set_xticks(x_positions)
    ax1.set_xticklabels(hour_labels, fontsize=8)

    ax2 = ax1.twinx()
    ax2.plot(x_positions, mean_spreads, color=ACCENT_COLOURS[3], marker="o", markersize=4,
             linewidth=1.5, label="Mean Spread")
    ax2.set_ylabel("Mean Spread (%)")
    ax2.yaxis.label.set_color(TEXT)
    ax2.tick_params(colors=TEXT, labelsize=9)
    for spine in ax2.spines.values():
        spine.set_color(GRID)

    handles_1, labels_1 = ax1.get_legend_handles_labels()
    handles_2, labels_2 = ax2.get_legend_handles_labels()
    ax1.legend(handles_1 + handles_2, labels_1 + labels_2, fontsize=8,
               facecolor=BG, edgecolor=GRID, labelcolor=TEXT, loc="upper left")
    save_fig(fig, "plots/opportunities_per_hour.png")


# ==========================
# 5. Top triangles
# ==========================

def plot_top_triangles(opportunities: list[OpportunityStats]) -> None:
    """Horizontal bar chart of the most active triangle paths."""
    counts_by_label = defaultdict(int)
    spread_sums_by_label = defaultdict(float)

    for opportunity in opportunities:
        label = opportunity["label"]
        if not label.isascii():
            continue
        counts_by_label[label] += 1
        spread_sums_by_label[label] += opportunity["mean_percentage"]

    top = sorted(counts_by_label.items(), key=lambda item: item[1], reverse=True)[:20]

    if not top:
        return

    labels = [item[0] for item in reversed(top)]
    counts = [item[1] for item in reversed(top)]
    mean_spreads = [spread_sums_by_label[label] / counts_by_label[label] for label in labels]

    fig, ax1 = plt.subplots(figsize=(10, max(4, len(labels) * 0.35)))
    apply_style(ax1)

    y_positions = np.arange(len(labels))
    ax1.barh(y_positions, counts, color=ACCENT_COLOURS[0], alpha=0.7, label="Count")
    ax1.set_yticks(y_positions)
    ax1.set_yticklabels(labels, fontsize=7)
    ax1.set_xlabel("# Opportunities")
    ax1.set_title("Top 20 Triangle Paths")

    ax2 = ax1.twiny()
    ax2.plot(mean_spreads, y_positions, color=ACCENT_COLOURS[3], marker="o", markersize=4,
             linewidth=0, label="Mean Spread (%)")
    ax2.set_xlabel("Mean Spread (%)")
    ax2.xaxis.label.set_color(TEXT)
    ax2.tick_params(colors=TEXT, labelsize=8)
    for spine in ax2.spines.values():
        spine.set_color(GRID)

    handles_1, labels_1 = ax1.get_legend_handles_labels()
    handles_2, labels_2 = ax2.get_legend_handles_labels()
    ax1.legend(handles_1 + handles_2, labels_1 + labels_2, fontsize=8,
               facecolor=BG, edgecolor=GRID, labelcolor=TEXT, loc="lower right")
    save_fig(fig, "plots/top_triangles.png")


# ==========================
# 6. Spread vs Duration
# ==========================

def plot_spread_vs_duration(opportunities: list[OpportunityStats]) -> None:
    """Scatter plot of mean spread vs duration, sized by observation count."""
    durations = np.array([opportunity["duration"] for opportunity in opportunities], dtype=float)
    spreads = np.array([opportunity["mean_percentage"] for opportunity in opportunities])
    observations = np.array([opportunity["observations"] for opportunity in opportunities], dtype=float)

    sizes = 10 + 60 * (observations - observations.min()) / (observations.max() - observations.min() + 1e-9)

    fig, ax = plt.subplots(figsize=(10, 5))
    apply_style(ax)

    ax.scatter(durations, spreads, s=sizes, color=ACCENT_COLOURS[4], alpha=0.5,
               edgecolors="none")

    ax.set_xscale("log")
    ax.xaxis.set_major_formatter(mticker.FuncFormatter(
        lambda value, _: f"{value:.0f}ms" if value < 1000 else f"{value/1000:.1f}s"
    ))
    ax.set_xlabel("Duration (log scale)")
    ax.set_ylabel("Mean Spread (%)")
    ax.set_title("Spread vs Duration (size = observations)")

    median_duration = float(np.median(durations))
    ax.axvline(median_duration, color=TEXT, linestyle="--", linewidth=0.8, alpha=0.5)
    label_text = f"median {median_duration:.0f}ms" if median_duration < 1000 else f"median {median_duration/1000:.1f}s"
    ax.text(median_duration * 1.2, spreads.max() * 0.95, label_text, color=TEXT, fontsize=8, alpha=0.7)

    save_fig(fig, "plots/spread_vs_duration.png")


# ==========================
# MAIN
# ==========================

def main() -> None:
    """Load backtest results and generate all plots."""
    opportunities = load_data()
    logger.info("Loaded %d opportunities", len(opportunities))
    if not opportunities:
        logger.info("Nothing to plot.")
        return
    plot_opportunity_timeline(opportunities)
    plot_spread_distribution(opportunities)
    plot_duration_distribution(opportunities)
    plot_opportunities_per_hour(opportunities)
    plot_top_triangles(opportunities)
    plot_spread_vs_duration(opportunities)
    logger.info("Done.")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    main()
