"""Timestral forecasts for the ERCOT zones.

The 8 zones are forecast jointly (one multivariate series), optionally conditioned on
known-future covariates: a calendar ("schedules") and, when loaded, hourly temperature per zone.
Every forecast is written to ClickHouse with when it was made and which model size made it.
"""

from __future__ import annotations

import datetime as dt
import logging
import time
from typing import Any

import numpy as np
import pandas as pd

from . import tracing
from .config import QUANTILE_COLUMNS, QUANTILES, Settings
from .db import Database, fmt_ts

log = logging.getLogger("energytwin.forecast")

COVARIATE_MODES = ("none", "calendar", "calendar+weather")

_forecasters: dict[str, Any] = {}


def get_forecaster(model: str) -> Any:
    """Load the Timestral weights once per process (CPU is enough)."""
    if model not in _forecasters:
        from timestral import TimestralForecaster

        log.info("Loading %s (first use downloads the weights)", model)
        _forecasters[model] = TimestralForecaster.from_pretrained(model)
    return _forecasters[model]


def load_context(db: Database, s: Settings, origin: dt.datetime, context_hours: int) -> pd.DataFrame:
    """Hourly history up to and including `origin`, one column per zone. Gaps stay NaN."""
    start = origin - dt.timedelta(hours=context_hours)
    rows = db.query(
        f"""
        SELECT {s.col_id} AS id, {s.col_ts} AS ts, {s.col_value} AS value
        FROM {db.t(s.ercot_table)}
        WHERE {s.col_ts} > '{fmt_ts(start)}' AND {s.col_ts} <= '{fmt_ts(origin)}'
        ORDER BY id, ts
        """,
        label="context",
    )
    if not rows:
        raise RuntimeError(f"No history found in {db.t(s.ercot_table)} up to {fmt_ts(origin)}")
    frame = pd.DataFrame(rows)
    frame["ts"] = pd.to_datetime(frame["ts"])
    wide = frame.pivot_table(index="ts", columns="id", values="value", aggfunc="mean")
    full_index = pd.date_range(start + dt.timedelta(hours=1), origin, freq="h")
    return wide.reindex(full_index).sort_index(axis=1)


def calendar_covariates(index: pd.DatetimeIndex) -> np.ndarray:
    """Known-future indicators: weekend and US federal holiday. Shape (2, len(index))."""
    from pandas.tseries.holiday import USFederalHolidayCalendar

    holidays = USFederalHolidayCalendar().holidays(index.min().normalize(), index.max().normalize())
    weekend = (index.dayofweek >= 5).astype(np.float32)
    holiday = index.normalize().isin(holidays).astype(np.float32)
    return np.stack([weekend, holiday])


def weather_covariates(db: Database, zones: list[str], index: pd.DatetimeIndex) -> np.ndarray | None:
    """Hourly temperature per zone over context and horizon, or None when it is not fully loaded.

    In a backtest the horizon part is the observed weather, i.e. a perfect weather forecast.
    """
    rows = db.query(
        f"""
        SELECT id, timestamp AS ts, temperature_2m AS value
        FROM {db.t('weather_hourly')}
        WHERE timestamp >= '{fmt_ts(index.min())}' AND timestamp <= '{fmt_ts(index.max())}'
        ORDER BY id, ts
        """,
        label="weather",
    )
    if not rows:
        return None
    frame = pd.DataFrame(rows)
    frame["ts"] = pd.to_datetime(frame["ts"])
    wide = frame.pivot_table(index="ts", columns="id", values="value", aggfunc="mean").reindex(index)
    if any(zone not in wide.columns for zone in zones):
        return None
    wide = wide[zones]
    if wide.iloc[-1].isna().any() or wide.isna().mean().max() > 0.05:
        return None  # the horizon must be covered for a known-future covariate
    return wide.to_numpy(dtype=np.float32).T


def forecast_zones(
    db: Database,
    s: Settings,
    origin: dt.datetime,
    run_id: str,
    stage: str = "live",
    covariates: str = "calendar",
    horizon: int | None = None,
    context_hours: int | None = None,
    store: bool = True,
) -> pd.DataFrame:
    """Forecast every zone from `origin`, store the result and return it (one row per zone and step)."""
    if covariates not in COVARIATE_MODES:
        raise ValueError(f"covariates must be one of {COVARIATE_MODES}")
    horizon = horizon or s.horizon_hours
    context_hours = context_hours or s.context_hours

    with tracing.span(
        "timestral.forecast",
        input={"origin": fmt_ts(origin), "horizon": horizon, "covariates": covariates, "model": s.timestral_model},
    ) as sp:
        history = load_context(db, s, origin, context_hours)
        zones = list(history.columns)
        future_index = pd.date_range(origin + dt.timedelta(hours=1), periods=horizon, freq="h")
        full_index = history.index.append(future_index)

        known: list[np.ndarray] = []
        used = "none"
        if covariates != "none":
            known.append(calendar_covariates(full_index))
            used = "calendar"
        if covariates == "calendar+weather":
            weather = weather_covariates(db, zones, full_index)
            if weather is None:
                raise RuntimeError(
                    "Weather covariates requested but weather_hourly does not cover this window. "
                    "Load weather first or use --covariates calendar."
                )
            known.append(weather)
            used = "calendar+weather"

        context = history.to_numpy(dtype=np.float32).T[None, :, :]  # (1, zones, time)
        kwargs: dict[str, Any] = {}
        if known:
            kwargs["known_covariates"] = np.concatenate(known, axis=0)[None, :, :]

        forecaster = get_forecaster(s.timestral_model)
        started = time.time()
        result = forecaster.forecast(context, prediction_length=horizon, **kwargs)
        seconds = time.time() - started

        columns: dict[str, np.ndarray] = {}
        for level, name in zip(QUANTILES, QUANTILE_COLUMNS):
            columns[name] = np.asarray(result.quantile(level), dtype=np.float64)[0]  # (zones, horizon)

        records = []
        for zi, zone in enumerate(zones):
            for step in range(horizon):
                row = {
                    "run_id": run_id,
                    "stage": stage,
                    "dataset": s.ercot_table,
                    "series_id": zone,
                    "origin": fmt_ts(origin),
                    "step": step + 1,
                    "ts": fmt_ts(future_index[step]),
                    "model": s.timestral_model,
                    "model_size": s.model_size,
                    "covariates": used,
                    "context_len": int(history.shape[0]),
                }
                for name in QUANTILE_COLUMNS:
                    row[name] = round(float(columns[name][zi, step]), 3)
                records.append(row)

        if store:
            # Shared table layout (sql/schema.sql): the origin is target_ts minus horizon_step hours,
            # the model size is part of model_name, and the covariates are part of the run_id.
            db.insert_rows(
                "forecasts",
                [
                    {
                        "run_id": r["run_id"],
                        "dataset": r["dataset"],
                        "series_id": r["series_id"],
                        "model_name": r["model"],
                        "horizon_step": r["step"],
                        "target_ts": r["ts"],
                        **{name: r[name] for name in QUANTILE_COLUMNS},
                    }
                    for r in records
                ],
            )
        sp.update(
            output={"zones": zones, "rows": len(records), "seconds": round(seconds, 2), "stored": store},
            metadata={"model_size": s.model_size, "covariates": used, "context_len": int(history.shape[0])},
        )

    frame = pd.DataFrame(records)
    frame["ts"] = pd.to_datetime(frame["ts"])
    return frame
