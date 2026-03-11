"""Tests for plot.py: verifies each plot function generates a PNG."""

import json
import os

import pytest

from triangle_arb.plot import (
    load_data,
    plot_duration_distribution,
    plot_opportunity_timeline,
    plot_opportunities_per_hour,
    plot_spread_distribution,
    plot_spread_vs_duration,
    plot_top_triangles,
    main,
)


SAMPLE_OPPORTUNITIES = [
    {
        "label": "BTCUSDT -> ETHBTC -> ETHUSDT",
        "start_timestamp": 1700000000000,
        "end_timestamp": 1700000010000,
        "duration": 10000,
        "observations": 50,
        "mean_percentage": 0.15,
        "max_percentage": 0.35,
        "p80": 0.25,
    },
    {
        "label": "BTCUSDT -> ETHBTC -> ETHUSDT",
        "start_timestamp": 1700000060000,
        "end_timestamp": 1700000065000,
        "duration": 5000,
        "observations": 20,
        "mean_percentage": 0.08,
        "max_percentage": 0.12,
        "p80": 0.10,
    },
    {
        "label": "BTCUSDT -> XRPBTC -> XRPUSDT",
        "start_timestamp": 1700000120000,
        "end_timestamp": 1700000180000,
        "duration": 60000,
        "observations": 200,
        "mean_percentage": 0.22,
        "max_percentage": 0.50,
        "p80": 0.35,
    },
]


@pytest.fixture
def sample_json(tmp_path):
    """Write sample opportunity data to a temporary JSON file."""
    path = tmp_path / "backtest.json"
    path.write_text(json.dumps(SAMPLE_OPPORTUNITIES))
    return str(path)


class TestLoadData:
    def test_loads_opportunities(self, sample_json):
        opportunities = load_data(sample_json)
        assert len(opportunities) == 3
        assert opportunities[0]["label"] == "BTCUSDT -> ETHBTC -> ETHUSDT"


class TestPlotFunctions:
    def test_opportunity_timeline(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        plot_opportunity_timeline(SAMPLE_OPPORTUNITIES)
        assert os.path.exists(tmp_path / "plots" / "opportunity_timeline.png")

    def test_spread_distribution(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        plot_spread_distribution(SAMPLE_OPPORTUNITIES)
        assert os.path.exists(tmp_path / "plots" / "spread_distribution.png")

    def test_duration_distribution(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        plot_duration_distribution(SAMPLE_OPPORTUNITIES)
        assert os.path.exists(tmp_path / "plots" / "duration_distribution.png")

    def test_opportunities_per_hour(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        plot_opportunities_per_hour(SAMPLE_OPPORTUNITIES)
        assert os.path.exists(tmp_path / "plots" / "opportunities_per_hour.png")

    def test_top_triangles(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        plot_top_triangles(SAMPLE_OPPORTUNITIES)
        assert os.path.exists(tmp_path / "plots" / "top_triangles.png")

    def test_spread_vs_duration(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        plot_spread_vs_duration(SAMPLE_OPPORTUNITIES)
        assert os.path.exists(tmp_path / "plots" / "spread_vs_duration.png")


class TestMain:
    def test_generates_all_plots(self, tmp_path, monkeypatch):
        json_path = tmp_path / "datas" / "backtest.json"
        json_path.parent.mkdir()
        json_path.write_text(json.dumps(SAMPLE_OPPORTUNITIES))
        monkeypatch.chdir(tmp_path)

        main()

        expected_plots = [
            "opportunity_timeline.png",
            "spread_distribution.png",
            "duration_distribution.png",
            "opportunities_per_hour.png",
            "top_triangles.png",
            "spread_vs_duration.png",
        ]
        for filename in expected_plots:
            assert os.path.exists(tmp_path / "plots" / filename), f"Missing {filename}"

    def test_empty_opportunities_does_nothing(self, tmp_path, monkeypatch):
        json_path = tmp_path / "datas" / "backtest.json"
        json_path.parent.mkdir()
        json_path.write_text(json.dumps([]))
        monkeypatch.chdir(tmp_path)

        main()
        assert not os.path.exists(tmp_path / "plots")
