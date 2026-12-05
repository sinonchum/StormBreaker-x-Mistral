"""Tests for the deterministic parts: planner, Critic, power flow and backtest windows.

They need no network, no model weights and no database.
"""

from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd
import pytest

from energytwin import critic, planner
from energytwin.backtest import backtest_origins
from energytwin.config import ZONES, Settings
from energytwin.db import fmt_ts, parse_ts
from energytwin.powerflow import run_powerflow

S = Settings()
HOURS = 168


def make_frames(peak_fraction: dict[str, float] | None = None, spread: float = 0.05) -> tuple[planner.Frames, dict]:
    """Daily sine-shaped load per zone. `peak_fraction` sets the daily q90 peak relative to the design peak."""
    peak_fraction = peak_fraction or {}
    ts = pd.date_range("2021-08-02 01:00:00", periods=HOURS, freq="h")
    shape = 0.75 + 0.25 * np.sin((ts.hour.to_numpy() - 10) / 24 * 2 * np.pi)  # peaks at 16:00
    frames, design = {}, {}
    for i, zone in enumerate(ZONES):
        limit = 1000.0 * (i + 1)
        q90 = shape * limit * peak_fraction.get(zone, 0.80)
        q50 = q90 / (1 + spread)
        q10 = q50 * (1 - spread)
        frames[zone] = pd.DataFrame({"ts": ts, "q10": q10, "q50": q50, "q90": q90})
        design[zone] = {"design_peak_mw": limit, "hist_max_mw": limit}
    return frames, design


def test_quiet_week_is_approved_and_only_maintenance_is_planned():
    frames, design = make_frames()
    result = critic.evaluate(frames, design, S)
    assert result["verdict"] == "APPROVED"
    assert result["reasons"] == []
    actions = planner.build_actions(frames, design, S)
    assert {a["type"] for a in actions} == {"schedule_maintenance"}
    assert len(actions) == len(ZONES)


def test_forecast_above_the_design_peak_blocks():
    frames, design = make_frames({"COAST": 1.04})
    result = critic.evaluate(frames, design, S)
    assert result["verdict"] == "BLOCKED_FOR_HUMAN"
    assert "blocked" in result["flags"]["COAST"]
    assert any(c["name"] == "design_peak" and c["zone"] == "COAST" and c["status"] == "blocked" for c in result["checks"])
    assert all(flag != "blocked" for flag in result["flags"]["EAST"])


def test_plan_brings_every_zone_back_under_its_limit():
    frames, design = make_frames({"COAST": 1.04, "NORTH": 1.02})
    base = critic.evaluate(frames, design, S)
    actions = planner.build_actions(frames, design, S)
    risky = [a for a in actions if a["type"] != "schedule_maintenance"]
    assert risky, "expected load shifts or extra capacity"
    for action in risky:
        assert action["mw_q90"] > 0 and action["mw_q90"] >= action["mw_q50"]
    after_frames, boosts = planner.apply_actions(frames, actions)
    after = critic.evaluate(after_frames, design, S, boosts=boosts)
    assert after["verdict"] == "APPROVED", after["reasons"]
    combined = critic.combine(base, after)
    assert combined["verdict"] == "BLOCKED_FOR_HUMAN"  # the base case still needs a human
    assert combined["with_plan"]["resolves_all"] is True


def test_median_above_the_limit_asks_for_capacity_not_a_shift():
    frames, design = make_frames({"WEST": 1.20}, spread=0.02)
    actions = planner.build_actions(frames, design, S)
    kinds = {a["type"] for a in actions if a["zone"] == "WEST" and a["type"] != "schedule_maintenance"}
    assert kinds == {"add_capacity"}


def test_shift_conserves_energy_and_rejects_hours_outside_the_horizon():
    frames, _ = make_frames()
    ts = frames["COAST"]["ts"]
    a, b = ts.iloc[40].isoformat(), ts.iloc[50].isoformat()
    shifted = planner.shift(frames, "COAST", a, a, b, b, 100.0)
    assert shifted["COAST"]["q50"].sum() == pytest.approx(frames["COAST"]["q50"].sum())
    assert shifted["COAST"]["q90"].iloc[40] == pytest.approx(frames["COAST"]["q90"].iloc[40] - 100.0)
    assert shifted["COAST"]["q90"].iloc[50] == pytest.approx(frames["COAST"]["q90"].iloc[50] + 100.0)
    assert frames["COAST"]["q90"].iloc[40] != shifted["COAST"]["q90"].iloc[40]  # the input is not modified
    with pytest.raises(ValueError):
        planner.shift(frames, "COAST", "1999-01-01T00:00:00", "1999-01-01T00:00:00", b, b, 100.0)


def test_wide_interval_blocks_even_below_the_limit():
    frames, design = make_frames(spread=0.30)  # (q90 - q10) / q50 is about 0.6
    result = critic.evaluate(frames, design, S, with_powerflow=False)
    assert result["verdict"] == "BLOCKED_FOR_HUMAN"
    assert any(c["name"] == "forecast_range" and c["status"] == "blocked" for c in result["checks"])


def test_weak_backtest_blocks():
    frames, design = make_frames()
    backtest = {zone: {"coverage80": 0.9, "wape": 0.05} for zone in ZONES}
    backtest["EAST"] = {"coverage80": 0.40, "wape": 0.20}
    result = critic.evaluate(frames, design, S, backtest=backtest, with_powerflow=False)
    assert result["verdict"] == "BLOCKED_FOR_HUMAN"
    assert [c["zone"] for c in result["checks"] if c["status"] == "blocked"] == ["EAST"]


def test_powerflow_passes_at_design_peak_and_fails_well_above_it():
    at_peak = run_powerflow({zone: 1.0 for zone in ZONES}, S)
    assert at_peak["converged"] and at_peak["violations"] == []
    stressed = run_powerflow({zone: 1.15 for zone in ZONES}, S)
    assert stressed["violations"], "15% above every zone's design peak must violate a limit"
    assert stressed["max_line_loading_pct"] > at_peak["max_line_loading_pct"]


def test_backtest_origins_never_look_past_the_data():
    last = dt.datetime(2021, 9, 1, 0, 0)
    origins = backtest_origins(last, n_origins=4, horizon=168)
    assert origins == sorted(origins)
    assert origins[-1] + dt.timedelta(hours=168) == last
    assert all(b - a == dt.timedelta(hours=168) for a, b in zip(origins, origins[1:]))


def test_timestamp_helpers_round_trip():
    assert fmt_ts("2021-09-01T00:00:00") == "2021-09-01 00:00:00"
    assert parse_ts("2021-09-01 05:00:00") == dt.datetime(2021, 9, 1, 5)
    assert fmt_ts(pd.Timestamp("2021-03-28 02:00:00")) == "2021-03-28 02:00:00"
