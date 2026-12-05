"""The Critic: deterministic checks that decide whether a plan may go forward without a closer human look.

Checks:
  1. design_peak       q90 forecast above the zone's design peak (proxy for its operating limit)
  2. forecast_range    forecast interval too wide to act on: (q90 - q10) / q50 above a threshold
  3. backtest          the forecast missed too often on held-out weeks in this zone
  4. powerflow         AC power flow on the representative feeder at the system peak hour (q90)

Verdict: BLOCKED_FOR_HUMAN as soon as one check is "blocked", otherwise APPROVED.
Either way nothing is executed: APPROVED only means "routine, ready for sign-off".
"""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from . import tracing
from .config import ZONES, Settings
from .planner import Frames
from .powerflow import run_powerflow

OK, WARN, BLOCKED = "ok", "warn", "blocked"
_RANK = {OK: 0, WARN: 1, BLOCKED: 2}


def worst(statuses: list[str]) -> str:
    return max(statuses, key=lambda status: _RANK[status]) if statuses else OK


def hour_flags(frame: pd.DataFrame, design_peak: float, s: Settings, boost: np.ndarray | None = None) -> list[str]:
    """One flag per forecast hour for a zone."""
    q10 = frame["q10"].to_numpy(dtype=float)
    q50 = frame["q50"].to_numpy(dtype=float)
    q90 = frame["q90"].to_numpy(dtype=float)
    limit = design_peak + (boost if boost is not None else 0.0)
    spread = (q90 - q10) / np.maximum(q50, 1e-9)
    flags = np.full(len(frame), OK, dtype=object)
    flags[(q90 > s.warn_fraction * limit) | (spread > s.max_relative_spread)] = WARN
    flags[q90 > limit] = BLOCKED
    return flags.tolist()


def _name(zone: str) -> str:
    return ZONES.get(zone, {}).get("name", zone)


def evaluate(
    frames: Frames,
    design: dict[str, dict],
    s: Settings,
    backtest: dict[str, dict] | None = None,
    boosts: dict[str, np.ndarray] | None = None,
    with_powerflow: bool = True,
    label: str = "base",
) -> dict[str, Any]:
    """Run every check on a set of zone forecasts (optionally after a plan has been applied)."""
    checks: list[dict] = []
    flags: dict[str, list[str]] = {}
    boosts = boosts or {}

    with tracing.span(f"critic.evaluate.{label}", input={"zones": list(frames), "with_powerflow": with_powerflow}) as sp:
        for zone, frame in frames.items():
            limit = float(design[zone]["design_peak_mw"])
            boost = boosts.get(zone)
            zone_flags = hour_flags(frame, limit, s, boost)
            flags[zone] = zone_flags

            q10 = frame["q10"].to_numpy(dtype=float)
            q50 = frame["q50"].to_numpy(dtype=float)
            q90 = frame["q90"].to_numpy(dtype=float)
            effective = limit + (boost if boost is not None else 0.0)
            over = q90 - effective
            hours_over = int((over > 0).sum())
            if hours_over:
                at = frame["ts"].iloc[int(np.argmax(over))]
                checks.append(
                    {
                        "name": "design_peak",
                        "status": BLOCKED,
                        "zone": zone,
                        "detail": (
                            f"q90 above the design peak ({limit:,.0f} MW) for {hours_over} h, "
                            f"by up to {over.max():,.0f} MW at {pd.Timestamp(at):%a %d %b %H:%M}"
                        ),
                    }
                )
            else:
                margin = float((effective - q90).min())
                checks.append(
                    {
                        "name": "design_peak",
                        "status": WARN if WARN in zone_flags and (q90 > s.warn_fraction * effective).any() else OK,
                        "zone": zone,
                        "detail": f"q90 stays {margin:,.0f} MW below the design peak ({limit:,.0f} MW)",
                    }
                )

            spread = float(((q90 - q10) / np.maximum(q50, 1e-9)).max())
            checks.append(
                {
                    "name": "forecast_range",
                    "status": BLOCKED if spread > s.max_relative_spread else OK,
                    "zone": zone,
                    "detail": f"max (q90 - q10) / q50 = {spread:.2f} (limit {s.max_relative_spread:.2f})",
                }
            )

            if backtest and zone in backtest:
                coverage = float(backtest[zone]["coverage80"])
                checks.append(
                    {
                        "name": "backtest",
                        "status": BLOCKED if coverage < s.min_backtest_coverage else OK,
                        "zone": zone,
                        "detail": (
                            f"held-out q10-q90 interval covered {coverage:.0%} of actuals "
                            f"(minimum {s.min_backtest_coverage:.0%}), WAPE {float(backtest[zone]['wape']):.1%}"
                        ),
                    }
                )

        powerflow = None
        if with_powerflow:
            total_q90 = np.sum([frame["q90"].to_numpy(dtype=float) for frame in frames.values()], axis=0)
            peak = int(np.argmax(total_q90))
            scale = {}
            for zone, frame in frames.items():
                limit = float(design[zone]["design_peak_mw"])
                boost = float(boosts[zone][peak]) if zone in boosts else 0.0
                # Extra capacity raises the limit, which is the same as lowering the relative loading.
                scale[zone] = float(frame["q90"].iloc[peak]) / (limit + boost)
            with tracing.span("pandapower.runpp", input={"hour": str(next(iter(frames.values()))["ts"].iloc[peak]), "zone_scale": scale}) as pf_span:
                powerflow = run_powerflow(scale, s, weights={z: float(design[z]["design_peak_mw"]) for z in frames})
                pf_span.update(output={k: v for k, v in powerflow.items() if k != "zone_scale"})
            powerflow["hour"] = pd.Timestamp(next(iter(frames.values()))["ts"].iloc[peak]).strftime("%Y-%m-%dT%H:%M:%S")
            status = BLOCKED if powerflow["violations"] else OK
            if powerflow["converged"]:
                detail = (
                    f"system peak hour at q90: max line loading {powerflow['max_line_loading_pct']:.1f}% "
                    f"(limit {s.max_line_loading_pct:.0f}%), voltage {powerflow['min_vm_pu']:.3f}-{powerflow['max_vm_pu']:.3f} p.u. "
                    f"(limits {s.vm_min_pu:.2f}-{s.vm_max_pu:.2f})"
                )
            else:
                detail = "power flow did not converge at the system peak hour"
            checks.append({"name": "powerflow", "status": status, "zone": None, "detail": detail})

        reasons = [
            (f"{_name(c['zone'])}: " if c["zone"] else "Power flow (representative feeder): ") + c["detail"]
            for c in checks
            if c["status"] == BLOCKED
        ]
        verdict = "BLOCKED_FOR_HUMAN" if reasons else "APPROVED"
        sp.update(output={"verdict": verdict, "reasons": reasons})

    return {"verdict": verdict, "reasons": reasons, "checks": checks, "flags": flags, "powerflow": powerflow}


def combine(base: dict[str, Any], after: dict[str, Any] | None) -> dict[str, Any]:
    """Final Critic record: the verdict comes from the base case, the plan's effect is reported next to it."""
    result = {
        "verdict": base["verdict"],
        "reasons": list(base["reasons"]),
        "checks": list(base["checks"]),
        "powerflow": dict(base["powerflow"]) if base["powerflow"] else None,
    }
    if after is not None and base["verdict"] == "BLOCKED_FOR_HUMAN":
        remaining = [c for c in after["checks"] if c["status"] == BLOCKED]
        # A plan can bring load back under a limit. It cannot make a forecast less uncertain.
        fixable = [c for c in remaining if c["name"] in ("design_peak", "powerflow")]
        judgement = [c for c in remaining if c["name"] not in ("design_peak", "powerflow")]
        if not remaining:
            summary = "With the proposed plan applied, every check passes. A human must still approve it."
        elif not fixable:
            summary = (
                f"With the proposed plan applied, every load and power-flow check passes. {len(judgement)} check(s) remain "
                "that no plan can fix (forecast too uncertain or backtest too weak): a human has to judge them."
            )
        else:
            summary = f"With the proposed plan applied, {len(fixable)} load or power-flow check(s) still fail."
        result["with_plan"] = {
            "resolves_all": not remaining,
            "resolves_limits": not fixable,
            "summary": summary,
            "remaining": [(f"{_name(c['zone'])}: " if c["zone"] else "Power flow: ") + c["detail"] for c in remaining],
        }
        result["reasons"].append(summary)
        if result["powerflow"] is not None and after["powerflow"] is not None:
            result["powerflow"]["with_plan"] = {
                key: after["powerflow"][key]
                for key in ("hour", "converged", "max_line_loading_pct", "min_vm_pu", "max_vm_pu", "violations")
            }
    return result
