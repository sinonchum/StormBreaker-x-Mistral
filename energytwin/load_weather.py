"""Fetch historical hourly temperature_2m for the 8 ERCOT weather zones from Open-Meteo
and load them into ClickHouse `weather_hourly` as known-future covariates for Timestral."""

from __future__ import annotations

import logging
import urllib.parse
import urllib.request
import json
from typing import Any

from .config import ZONES, Settings, get_settings
from .db import Database

log = logging.getLogger("energytwin.load_weather")

OPEN_METEO_ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"


def fetch_zone_temperature(zone: str, lat: float, lon: float, start_date: str, end_date: str) -> list[dict[str, Any]]:
    params = urllib.parse.urlencode(
        {
            "latitude": lat,
            "longitude": lon,
            "start_date": start_date,
            "end_date": end_date,
            "hourly": "temperature_2m",
            "timezone": "UTC",
        }
    )
    url = f"{OPEN_METEO_ARCHIVE}?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": "EnergyTwin-AI/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    times = payload["hourly"]["time"]
    temps = payload["hourly"]["temperature_2m"]
    rows = []
    for t, temp in zip(times, temps):
        if temp is None:
            continue
        rows.append(
            {
                "id": zone,
                "timestamp": t.replace("T", " ") + ":00",
                "temperature_2m": round(float(temp), 2),
                "source": "open-meteo-era5",
            }
        )
    return rows


def load_weather(
    db: Database,
    s: Settings,
    start_date: str = "2018-01-01",
    end_date: str = "2021-09-01",
) -> int:
    """Download hourly 2m temperature for all 8 ERCOT zones and store in ClickHouse weather_hourly."""
    existing = db.query(f"SELECT count() AS n FROM {db.t('weather_hourly')}", label="check_weather")
    if existing and int(existing[0]["n"]) > 0:
        log.info("weather_hourly already has %s rows; skipping reload", existing[0]["n"])
        return int(existing[0]["n"])

    total = 0
    for zone, meta in ZONES.items():
        rows = fetch_zone_temperature(zone, meta["lat"], meta["lon"], start_date, end_date)
        db.insert_rows("weather_hourly", rows)
        total += len(rows)
        log.info("Loaded %d weather rows for %s (%s to %s)", len(rows), zone, start_date, end_date)
    return total


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    settings = get_settings()
    database = Database(settings)
    n = load_weather(database, settings)
    print(f"Loaded {n} rows into {database.t('weather_hourly')}")
