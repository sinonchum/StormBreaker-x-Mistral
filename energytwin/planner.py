"""Deterministic prescriptions. The numbers come from the forecast; the LLM only words them.

Three action types, as in the track brief:
  - shift_load: move load out of hours where the q90 forecast is above the zone's design peak
  - add_capacity: bring extra capacity online when even the median is above the design peak,
    or when no nearby window can absorb the shifted load
  - schedule_maintenance: the window of the week with the most headroom in each zone
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

from .config import QUANTILE_COLUMNS, ZONES, Settings

Frames = dict[str, pd.DataFrame]  # zone -> rows sorted by ts with the quantile columns


def _groups(mask: np.ndarray) -> list[tuple[int, int]]:
    """Inclusive (start, end) index pairs of consecutive True values."""
    groups, start = [], None
    for i, value in enumerate(mask):
        if value and start is None:
            start = i
        elif not value and start is not None:
            groups.append((start, i - 1))
            start = None
    if start is not None:
        groups.append((start, len(mask) - 1))
    return groups


def _iso(ts: Any) -> str:
    return pd.Timestamp(ts).strftime("%Y-%m-%dT%H:%M:%S")


def _mw(value: float) -> str:
    return f"{value:,.0f} MW"


def _best_target(q90: np.ndarray, i0: int, i1: int, limit: float, excess: float, s: Settings) -> int | None:
    """Start index of the same-length window within 24 h of the peak that can absorb `excess` MW."""
    length = i1 - i0 + 1
    horizon = len(q90)
    candidates = list(range(i1 + 1, min(horizon - length, i1 + 24) + 1))
    candidates += list(range(max(0, i0 - 24 - length + 1), i0 - length + 1))
    best, best_peak = None, float("inf")
    for j in candidates:
        if j < 0 or j + length > horizon:
            continue
        peak = float(q90[j : j + length].max())
        if peak + excess <= limit * s.warn_fraction and peak < best_peak:
            best, best_peak = j, peak
    return best


def build_actions(frames: Frames, design: dict[str, dict], s: Settings) -> list[dict]:
    actions: list[dict] = []

    for zone, frame in frames.items():
        name = ZONES.get(zone, {}).get("name", zone)
        limit = float(design[zone]["design_peak_mw"])
        q50 = frame["q50"].to_numpy(dtype=float)
        q90 = frame["q90"].to_numpy(dtype=float)
        ts = frame["ts"].tolist()
        planned = q90.copy()  # q90 after the shifts already planned for this zone

        # Largest excess first, and at most `max_risk_actions_per_zone` windows per zone.
        groups = sorted(_groups(q90 > limit), key=lambda g: -float((q90[g[0] : g[1] + 1] - limit).max()))
        skipped = groups[s.max_risk_actions_per_zone :]
        for i0, i1 in groups[: s.max_risk_actions_per_zone]:
            hours = i1 - i0 + 1
            excess_q90 = float((q90[i0 : i1 + 1] - limit).max())
            excess_q50 = float(max(0.0, (q50[i0 : i1 + 1] - limit).max()))
            target = None if excess_q50 > 0 else _best_target(planned, i0, i1, limit, excess_q90, s)
            if target is not None:
                planned[i0 : i1 + 1] -= excess_q90
                planned[target : target + hours] += excess_q90
            base = {
                "zone": zone,
                "start": _iso(ts[i0]),
                "end": _iso(ts[i1]),
                # Rounded up, so that the stated MW really brings the q90 back to the limit.
                "mw_q50": math.ceil(excess_q50 * 10) / 10,
                "mw_q90": math.ceil(excess_q90 * 10) / 10,
                "to_start": None,
                "to_end": None,
            }
            if target is not None:
                base.update(
                    type="shift_load",
                    to_start=_iso(ts[target]),
                    to_end=_iso(ts[target + hours - 1]),
                    rationale=(
                        f"{name}: q90 is above the design peak ({_mw(limit)}, the zone's record) for {hours} h, by up to {_mw(excess_q90)}. "
                        f"Shifting {_mw(excess_q90)} covers the q90; at the median "
                        f"{'no shift is needed' if excess_q50 == 0 else _mw(excess_q50) + ' is enough'}. "
                        f"The receiving window stays below {s.warn_fraction:.0%} of the design peak at q90."
                    ),
                )
            else:
                why = (
                    "the median itself is above the design peak"
                    if excess_q50 > 0
                    else "no window within 24 h can absorb the shifted load"
                )
                base.update(
                    type="add_capacity",
                    rationale=(
                        f"{name}: q90 is above the design peak ({_mw(limit)}) for {hours} h, by up to {_mw(excess_q90)}, "
                        f"and {why}. Bring {_mw(excess_q90)} of extra capacity online to cover the q90, "
                        f"or {_mw(excess_q50)} to cover the median."
                    ),
                )
            if skipped and (i0, i1) == groups[0]:
                base["rationale"] += f" {len(skipped)} smaller window(s) above the design peak in this zone are not listed."
            actions.append(base)

    for zone, frame in frames.items():
        name = ZONES.get(zone, {}).get("name", zone)
        limit = float(design[zone]["design_peak_mw"])
        q50 = frame["q50"].to_numpy(dtype=float)
        q90 = frame["q90"].to_numpy(dtype=float)
        ts = frame["ts"].tolist()
        length = min(s.maintenance_hours, len(q90))
        peaks = [float(q90[j : j + length].max()) for j in range(len(q90) - length + 1)]
        j = int(np.argmin(peaks))
        headroom = limit - peaks[j]
        actions.append(
            {
                "type": "schedule_maintenance",
                "zone": zone,
                "start": _iso(ts[j]),
                "end": _iso(ts[j + length - 1]),
                "to_start": None,
                "to_end": None,
                "mw_q50": round(float(q50[j : j + length].mean()), 1),
                "mw_q90": round(peaks[j], 1),
                "rationale": (
                    f"{name}: lowest-load {length} h window of the week. Load is {_mw(float(q50[j : j + length].mean()))} "
                    f"at the median and at most {_mw(peaks[j])} at q90, leaving {_mw(headroom)} "
                    f"({headroom / limit:.0%}) of headroom below the design peak."
                ),
            }
        )

    for i, action in enumerate(actions, start=1):
        action["id"] = f"a{i}"
    return actions


def _index_of(frame: pd.DataFrame, ts: str) -> int:
    matches = np.flatnonzero(frame["ts"].to_numpy() == np.datetime64(pd.Timestamp(ts)))
    if len(matches) == 0:
        raise ValueError(f"{ts} is outside the forecast horizon")
    return int(matches[0])


def shift(frames: Frames, zone: str, start: str, end: str, to_start: str, to_end: str, mw: float) -> Frames:
    """Move `mw` MW per hour out of [start, end] into [to_start, to_end] in one zone. Returns new frames."""
    if zone not in frames:
        raise ValueError(f"unknown zone {zone}")
    out = {z: f.copy() for z, f in frames.items()}
    frame = out[zone]
    cols = [c for c in QUANTILE_COLUMNS if c in frame.columns]
    i0, i1 = _index_of(frame, start), _index_of(frame, end)
    j0, j1 = _index_of(frame, to_start), _index_of(frame, to_end)
    frame.loc[frame.index[i0 : i1 + 1], cols] -= mw
    frame.loc[frame.index[j0 : j1 + 1], cols] += mw
    frame[cols] = frame[cols].clip(lower=0.0)
    return out


def apply_actions(frames: Frames, actions: list[dict]) -> tuple[Frames, dict[str, np.ndarray]]:
    """Forecast after the plan, plus extra capacity (MW) per zone and hour from add_capacity actions."""
    out = {z: f.copy() for z, f in frames.items()}
    boosts = {z: np.zeros(len(f)) for z, f in frames.items()}
    for action in actions:
        zone = action["zone"]
        if action["type"] == "shift_load":
            out = shift(out, zone, action["start"], action["end"], action["to_start"], action["to_end"], action["mw_q90"])
        elif action["type"] == "add_capacity":
            i0, i1 = _index_of(out[zone], action["start"]), _index_of(out[zone], action["end"])
            boosts[zone][i0 : i1 + 1] += float(action["mw_q90"])
    return out, boosts


def template_summary(origin: str, critic: dict, actions: list[dict]) -> str:
    """Operator briefing without an LLM (offline mode and fallback)."""
    risky = [a for a in actions if a["type"] != "schedule_maintenance"]
    maintenance = [a for a in actions if a["type"] == "schedule_maintenance"]
    lines = [f"Week-ahead plan from forecast origin {origin}. Critic verdict: {critic['verdict']}."]
    if risky:
        lines.append(f"{len(risky)} risk window(s) need a decision:")
        by_zone: dict[str, list[dict]] = {}
        for action in risky:
            by_zone.setdefault(action["zone"], []).append(action)
        for zone, items in by_zone.items():
            top = max(items, key=lambda a: a["mw_q90"])
            name = ZONES.get(zone, {}).get("name", zone)
            kinds = sorted({a["type"].replace("_", " ") for a in items})
            lines.append(
                f"- {name}: {len(items)} window(s) ({', '.join(kinds)}). Largest on {pd.Timestamp(top['start']):%a %d %b %H:%M}"
                f" to {pd.Timestamp(top['end']):%H:%M}: {_mw(top['mw_q90'])} covers the q90, {_mw(top['mw_q50'])} covers the median."
            )
    else:
        lines.append("No hour has a q90 forecast above a zone's design peak.")
    with_plan = critic.get("with_plan")
    if with_plan:
        lines.append(with_plan["summary"])
    if maintenance:
        first = maintenance[0]
        lines.append(f"{len(maintenance)} maintenance windows are proposed, one per zone, in each zone's lowest-load window.")
        lines.append(f"Example: {first['rationale']}")
    lines.append("Nothing is executed until a human approves.")
    return "\n".join(lines)
