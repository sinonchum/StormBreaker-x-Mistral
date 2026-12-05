# Map geometry

`texas_zones.json` is what the 3D twin draws: the Texas outline and, when the county table below is
present, one polygon set per ERCOT weather zone. It is generated, do not edit it by hand.

## Sources

- **Boundaries:** `counties-10m.json` from the [`us-atlas`](https://github.com/topojson/us-atlas) npm
  package, version 3, which is built from US Census Bureau cartographic boundary files. Fetched on
  December 5, 2026 from `https://cdn.jsdelivr.net/npm/us-atlas@3/counties-10m.json`. Only the 254 Texas
  counties are used. The source file itself is not stored in this repository.
- **County to weather zone table:** `ercot_weather_zone_counties.json`. Its `source` field says where
  the table comes from.

## Rebuild

```bash
python scripts/build_zone_geometry.py path/to/counties-10m.json
```

Counties of the same zone are dissolved into one shape and simplified to about 1.3 km. Small barrier
islands are dropped.

## What the map does and does not show

- Zone shapes are real county boundaries. The gauge of a zone stands on the zone's main city
  (coordinates in `energytwin/config.py`). The load data itself carries no coordinates, only the zone name.
- Darker parts of Texas are counties outside ERCOT.
- If `texas_zones.json` cannot be loaded, the scene falls back to a rough hand-drawn outline.
