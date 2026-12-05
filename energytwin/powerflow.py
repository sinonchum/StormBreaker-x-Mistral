"""AC power-flow check on a REPRESENTATIVE network (pandapower, CIGRE medium-voltage benchmark).

This is not a model of the real Texas grid: we have zone-level load only, no lines or transformers.
The benchmark feeder is used as a stand-in so that a plan can be checked against line-loading and
voltage limits.

How the feeder is tied to the zones:
  - The loads along the two feeders each belong to one ERCOT zone. They are handed out so that every
    zone's share is close to its share of system load (its design peak), so the big zones weigh on
    the feeder the way they weigh on the system. The loads at the two feeder heads, which stand for
    other feeders in the benchmark, follow the load-weighted system average.
  - Each load follows its zone's forecast relative to the zone's design peak.
  - The feeder is sized once (`feeder_stress`) so that it reaches its first limit when every zone
    is `FEEDER_HEADROOM` above its design peak (default 2%).
"""

from __future__ import annotations

import functools
import logging
from typing import Any

from .config import ZONES, Settings

log = logging.getLogger("energytwin.powerflow")

NETWORK_NAME = "CIGRE MV benchmark (representative)"
ZONE_ORDER = list(ZONES)


def _base_net() -> Any:
    import pandapower.networks as pn

    return pn.create_cigre_network_mv(with_der=False)


SYSTEM = "SYSTEM"
# In the CIGRE MV benchmark the loads at the two feeder heads stand for other feeders served by the
# same transformers. They sit upstream of every line, so they follow the system as a whole.
FEEDER_HEAD_BUSES = ("Bus 1", "Bus 12")


def load_zone_map(net: Any, weights: dict[str, float] | None = None) -> list[str]:
    """Zone assigned to each feeder load, in the order of `net.load` (`SYSTEM` for the feeder-head loads).

    The loads along the feeders are handed out largest first, each to the zone whose share is furthest
    below its target share (`weights`, normally the design peaks). Every zone gets at least one load.
    """
    zones = [z for z in ZONE_ORDER if weights is None or z in weights] or ZONE_ORDER
    raw = {z: float((weights or {}).get(z, 1.0)) for z in zones}
    total = sum(raw.values()) or 1.0
    target = {z: raw[z] / total for z in zones}
    sizes = (net.load["p_mw"] ** 2 + net.load["q_mvar"] ** 2) ** 0.5
    bus_names = net.load["bus"].map(net.bus["name"])
    mapping: dict[Any, str] = {idx: SYSTEM for idx in net.load.index if bus_names[idx] in FEEDER_HEAD_BUSES}
    along = [idx for idx in sizes.sort_values(ascending=False, kind="stable").index if idx not in mapping]
    along_total = float(sizes[along].sum()) or 1.0
    assigned = {z: 0.0 for z in zones}
    unserved = sorted(zones, key=lambda z: -target[z])
    for position, load_idx in enumerate(along):
        if unserved and len(along) - position <= len(unserved):
            zone = unserved[0]  # make sure every zone ends up with a load
        else:
            zone = max(zones, key=lambda z: target[z] - assigned[z] / along_total)
        mapping[load_idx] = zone
        assigned[zone] += float(sizes[load_idx])
        if zone in unserved:
            unserved.remove(zone)
    return [mapping[idx] for idx in net.load.index]


def system_scale(zone_scale: dict[str, float], weights: dict[str, float] | None = None) -> float:
    """Load-weighted average of the zone scales."""
    zones = list(zone_scale)
    if not zones:
        return 1.0
    w = [float((weights or {}).get(z, 1.0)) for z in zones]
    return float(sum(wi * float(zone_scale[z]) for wi, z in zip(w, zones)) / (sum(w) or 1.0))


def _solve(zone_scale: dict[str, float], stress: float, s: Settings, weights: dict[str, float] | None = None) -> dict[str, Any]:
    import pandapower as pp

    net = _base_net()
    zones = load_zone_map(net, weights)
    whole = system_scale(zone_scale, weights)
    factors = [max(0.0, whole if zone == SYSTEM else float(zone_scale.get(zone, whole))) * stress for zone in zones]
    net.load["p_mw"] = net.load["p_mw"] * factors
    net.load["q_mvar"] = net.load["q_mvar"] * factors

    result: dict[str, Any] = {
        "network": NETWORK_NAME,
        "converged": False,
        "max_line_loading_pct": None,
        "worst_line": None,
        "min_vm_pu": None,
        "max_vm_pu": None,
        "max_trafo_loading_pct": None,
        "violations": [],
    }
    try:
        pp.runpp(net, numba=False)
    except Exception as exc:
        result["violations"].append(f"power flow did not converge ({type(exc).__name__})")
        return result

    worst = net.res_line["loading_percent"].idxmax()
    result.update(
        converged=True,
        max_line_loading_pct=round(float(net.res_line.loc[worst, "loading_percent"]), 2),
        worst_line=str(net.line.loc[worst, "name"]),
        min_vm_pu=round(float(net.res_bus["vm_pu"].min()), 4),
        max_vm_pu=round(float(net.res_bus["vm_pu"].max()), 4),
        max_trafo_loading_pct=round(float(net.res_trafo["loading_percent"].max()), 2),
    )
    if result["max_line_loading_pct"] > s.max_line_loading_pct:
        result["violations"].append(
            f"{result['worst_line']} loading {result['max_line_loading_pct']:.1f}% > {s.max_line_loading_pct:.0f}%"
        )
    if result["min_vm_pu"] < s.vm_min_pu:
        bus = net.res_bus["vm_pu"].idxmin()
        result["violations"].append(f"{net.bus.loc[bus, 'name']} voltage {result['min_vm_pu']:.3f} p.u. < {s.vm_min_pu:.2f}")
    if result["max_vm_pu"] > s.vm_max_pu:
        bus = net.res_bus["vm_pu"].idxmax()
        result["violations"].append(f"{net.bus.loc[bus, 'name']} voltage {result['max_vm_pu']:.3f} p.u. > {s.vm_max_pu:.2f}")
    return result


@functools.lru_cache(maxsize=8)
def _feeder_stress(max_line: float, vm_min: float, vm_max: float, headroom: float) -> float:
    """Scale factor that makes the first limit bind when all zones are at (1 + headroom) x design peak.

    With every zone at the same relative load the result does not depend on which load belongs to which zone.
    """
    s = Settings()
    object.__setattr__(s, "max_line_loading_pct", max_line)
    object.__setattr__(s, "vm_min_pu", vm_min)
    object.__setattr__(s, "vm_max_pu", vm_max)
    ones = {zone: 1.0 for zone in ZONE_ORDER}
    low, high = 0.05, 1.0
    while not _solve(ones, high, s)["violations"] and high < 64:
        low, high = high, high * 2
    for _ in range(30):
        mid = (low + high) / 2
        if _solve(ones, mid, s)["violations"]:
            high = mid
        else:
            low = mid
    return low / (1.0 + headroom)


def feeder_stress(s: Settings) -> float:
    return _feeder_stress(s.max_line_loading_pct, s.vm_min_pu, s.vm_max_pu, s.feeder_headroom)


def run_powerflow(zone_scale: dict[str, float], s: Settings, weights: dict[str, float] | None = None) -> dict[str, Any]:
    """Solve the feeder with each zone at `zone_scale[zone]` x its design peak (1.0 = at design peak).

    `weights` are the zones' design peaks; they decide how much of the feeder each zone accounts for.
    """
    result = _solve(zone_scale, feeder_stress(s), s, weights)
    result["zone_scale"] = {zone: round(float(value), 4) for zone, value in zone_scale.items()}
    return result
