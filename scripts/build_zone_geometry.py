"""Build web/geo/texas_zones.json: the Texas outline and the ERCOT weather zones as simplified polygons.

Inputs
  1. counties-10m.json from the `us-atlas` npm package (TopoJSON made from US Census Bureau
     cartographic boundary files): https://cdn.jsdelivr.net/npm/us-atlas@3/counties-10m.json
  2. web/geo/ercot_weather_zone_counties.json: Texas county name -> ERCOT weather zone code, or NONE
     for counties outside ERCOT. The source of that table is recorded inside the file.

Usage
  python scripts/build_zone_geometry.py path/to/counties-10m.json

Only the standard library is used. Counties are dissolved into zones by dropping every arc that two
counties of the same group share, then stitching what is left into rings. Arcs are simplified one by
one before stitching, so neighbouring zones keep exactly the same border.
"""

from __future__ import annotations

import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAPPING = ROOT / "web" / "geo" / "ercot_weather_zone_counties.json"
OUT = ROOT / "web" / "geo" / "texas_zones.json"

TEXAS_FIPS = "48"
ZONES = ("COAST", "EAST", "FAR_WEST", "NORTH", "NORTH_C", "SOUTHERN", "SOUTH_C", "WEST")
TOLERANCE_DEG = 0.012  # about 1.3 km; plenty for a map that is a few hundred pixels wide
MIN_RING_AREA = 0.004  # square degrees; drops small barrier islands
KX = math.cos(math.radians(31.2))


def norm(name: str) -> str:
    return re.sub(r"[^a-z]", "", name.lower().replace("county", ""))


def decode_arcs(topology: dict) -> list[list[tuple[int, int]]]:
    """Delta-encoded arcs -> absolute quantised integer points (exact, so endpoints can be matched)."""
    arcs = []
    for arc in topology["arcs"]:
        x = y = 0
        points = []
        for dx, dy in arc:
            x += dx
            y += dy
            points.append((x, y))
        arcs.append(points)
    return arcs


def simplify(points: list[tuple[float, float]], tolerance: float) -> list[tuple[float, float]]:
    """Douglas-Peucker without recursion. The two end points are always kept."""
    if len(points) < 3:
        return points
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        a, b = stack.pop()
        ax, ay = points[a]
        bx, by = points[b]
        dx, dy = (bx - ax) * KX, by - ay
        length = math.hypot(dx, dy)
        worst, index = 0.0, -1
        for i in range(a + 1, b):
            px, py = (points[i][0] - ax) * KX, points[i][1] - ay
            distance = abs(px * dy - py * dx) / length if length else math.hypot(px, py)
            if distance > worst:
                worst, index = distance, i
        if worst > tolerance and index > 0:
            keep[index] = True
            stack.append((a, index))
            stack.append((index, b))
    return [p for p, k in zip(points, keep) if k]


def rings_of(geometry: dict) -> list[list[int]]:
    if geometry["type"] == "Polygon":
        return list(geometry["arcs"])
    if geometry["type"] == "MultiPolygon":
        return [ring for polygon in geometry["arcs"] for ring in polygon]
    return []


def area(ring: list[tuple[float, float]]) -> float:
    total = 0.0
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        total += (x1 * y2 - x2 * y1) * KX
    return total / 2


def inside(point: tuple[float, float], ring: list[tuple[float, float]]) -> bool:
    x, y = point
    hit = False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            hit = not hit
    return hit


class Dissolver:
    def __init__(self, topology: dict):
        scale, translate = topology["transform"]["scale"], topology["transform"]["translate"]
        self.raw = decode_arcs(topology)
        self.to_lonlat = lambda p: (p[0] * scale[0] + translate[0], p[1] * scale[1] + translate[1])
        self._simple: dict[int, list[tuple[float, float]]] = {}

    def arc(self, ref: int) -> list[tuple[float, float]]:
        index = ref if ref >= 0 else ~ref
        if index not in self._simple:
            self._simple[index] = simplify([self.to_lonlat(p) for p in self.raw[index]], TOLERANCE_DEG)
        points = self._simple[index]
        return points if ref >= 0 else points[::-1]

    def ends(self, ref: int) -> tuple[tuple[int, int], tuple[int, int]]:
        points = self.raw[ref if ref >= 0 else ~ref]
        return (points[0], points[-1]) if ref >= 0 else (points[-1], points[0])

    def dissolve(self, geometries: list[dict]) -> list[dict]:
        """Union of the given county geometries as a list of {"outer": ring, "holes": [ring, ...]}."""
        refs = [ref for g in geometries for ring in rings_of(g) for ref in ring]
        seen = Counter(ref if ref >= 0 else ~ref for ref in refs)
        boundary = [ref for ref in refs if seen[ref if ref >= 0 else ~ref] == 1]
        by_start = defaultdict(list)
        for ref in boundary:
            by_start[self.ends(ref)[0]].append(ref)
        used: set[int] = set()
        rings = []
        for first in boundary:
            if first in used:
                continue
            used.add(first)
            start, end = self.ends(first)
            ring = list(self.arc(first))
            while end != start:
                following = next((r for r in by_start[end] if r not in used), None)
                if following is None:
                    break  # open chain; should not happen in a clean topology
                used.add(following)
                ring.extend(self.arc(following)[1:])
                end = self.ends(following)[1]
            if ring[0] == ring[-1]:
                ring.pop()
            if len(ring) >= 3 and abs(area(ring)) >= MIN_RING_AREA:
                rings.append(ring)
        if not rings:
            return []
        rings.sort(key=lambda r: -abs(area(r)))
        outer_sign = area(rings[0]) > 0
        polygons = [{"outer": r, "holes": []} for r in rings if (area(r) > 0) == outer_sign]
        for hole in (r for r in rings if (area(r) > 0) != outer_sign):
            owner = next((p for p in polygons if inside(hole[0], p["outer"])), None)
            if owner is not None:
                owner["holes"].append(hole)
        return polygons


def rounded(polygons: list[dict]) -> list[dict]:
    r = lambda ring: [[round(x, 3), round(y, 3)] for x, y in ring]
    return [{"outer": r(p["outer"]), "holes": [r(h) for h in p["holes"]]} for p in polygons]


def centroid(ring: list[tuple[float, float]]) -> list[float]:
    a = cx = cy = 0.0
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        cross = x1 * y2 - x2 * y1
        a += cross
        cx += (x1 + x2) * cross
        cy += (y1 + y2) * cross
    return [round(cx / (3 * a), 3), round(cy / (3 * a), 3)]


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    topology = json.loads(Path(sys.argv[1]).read_text())
    counties = [g for g in topology["objects"]["counties"]["geometries"] if str(g.get("id", "")).startswith(TEXAS_FIPS)]
    dissolver = Dissolver(topology)

    result: dict = {
        "meta": {
            "boundaries": "us-atlas@3 counties-10m.json (US Census Bureau cartographic boundary files), simplified",
            "coordinates": "[longitude, latitude] in degrees",
            "tolerance_deg": TOLERANCE_DEG,
        },
        "outline": rounded(dissolver.dissolve(counties)),
        "zones": {},
        "outside": [],
    }

    if MAPPING.exists():
        table = json.loads(MAPPING.read_text())
        zone_of = {norm(name): zone for name, zone in table["counties"].items()}
        result["meta"]["zones"] = table.get("source", "")
        groups: dict[str, list[dict]] = defaultdict(list)
        missing = []
        for county in counties:
            zone = zone_of.get(norm(county["properties"]["name"]))
            if zone is None:
                missing.append(county["properties"]["name"])
                zone = "NONE"
            groups[zone].append(county)
        if missing:
            print(f"WARNING: {len(missing)} counties are not in the mapping and are drawn as outside ERCOT: {sorted(missing)}")
        for zone in ZONES:
            polygons = dissolver.dissolve(groups.get(zone, []))
            if polygons:
                result["zones"][zone] = {
                    "counties": len(groups[zone]),
                    "centroid": centroid(polygons[0]["outer"]),
                    "polygons": rounded(polygons),
                }
        other = [c for zone, members in groups.items() if zone not in ZONES for c in members]
        result["outside"] = rounded(dissolver.dissolve(other))
    else:
        print(f"NOTE: {MAPPING.relative_to(ROOT)} not found, writing the state outline only")

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(result, separators=(",", ":")) + "\n")
    points = lambda polygons: sum(len(p["outer"]) + sum(len(h) for h in p["holes"]) for p in polygons)
    print(f"outline: {len(result['outline'])} polygon(s), {points(result['outline'])} points")
    for zone, data in result["zones"].items():
        print(f"{zone:9s} {data['counties']:3d} counties, {len(data['polygons'])} polygon(s), {points(data['polygons'])} points, centroid {data['centroid']}")
    if result["outside"]:
        print(f"outside ERCOT: {len(result['outside'])} polygon(s), {points(result['outside'])} points")
    print(f"wrote {OUT.relative_to(ROOT)} ({OUT.stat().st_size / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
