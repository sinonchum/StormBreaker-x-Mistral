"""Live 2026 ERCOT EIA benchmark: compare Timestral against the official EIA load_forecast
and summarize current ERCOT battery storage & natural gas spot price from ClickHouse."""

from __future__ import annotations

import datetime as dt
from typing import Any

import numpy as np
import pandas as pd

from . import tracing
from .config import QUANTILE_COLUMNS, QUANTILES, Settings
from .db import Database, fmt_ts
from .forecast import get_forecaster


def run_eia_benchmark(db: Database, s: Settings, horizon: int = 24) -> dict[str, Any]:
    """Hold out the final `horizon` hours of `energytwin.eia_load` and compare Timestral vs official EIA forecast."""
    with tracing.trace("energytwin.eia_benchmark", metadata={"model": s.timestral_model, "horizon": horizon}) as root:
        rows = db.query(
            f"""
            SELECT timestamp, load, load_forecast, net_generation, total_interchange
            FROM {db.t('eia_load')}
            WHERE respondent = 'ERCO'
            ORDER BY timestamp
            """,
            label="eia_load",
        )
        if len(rows) < horizon + 48:
            raise RuntimeError(f"Not enough rows in {db.t('eia_load')} (found {len(rows)})")

        df = pd.DataFrame(rows)
        df["timestamp"] = pd.to_datetime(df["timestamp"])
        context_df = df.iloc[:-horizon].reset_index(drop=True)
        holdout_df = df.iloc[-horizon:].reset_index(drop=True)

        ctx = context_df["load"].to_numpy(dtype=np.float32)[None, None, :]
        forecaster = get_forecaster(s.timestral_model)
        result = forecaster.forecast(ctx, prediction_length=horizon)

        q = {name: np.asarray(result.quantile(level), dtype=np.float64)[0, 0] for level, name in zip(QUANTILES, QUANTILE_COLUMNS)}
        actual = holdout_df["load"].to_numpy(dtype=np.float64)
        eia_fc = holdout_df["load_forecast"].to_numpy(dtype=np.float64)
        naive_24 = context_df["load"].iloc[-horizon:].to_numpy(dtype=np.float64)

        tim_mae = float(np.mean(np.abs(actual - q["q50"])))
        tim_wape = float(np.sum(np.abs(actual - q["q50"])) / np.sum(np.abs(actual)))
        eia_mae = float(np.mean(np.abs(actual - eia_fc)))
        eia_wape = float(np.sum(np.abs(actual - eia_fc)) / np.sum(np.abs(actual)))
        naive_mae = float(np.mean(np.abs(actual - naive_24)))
        naive_wape = float(np.sum(np.abs(actual - naive_24)) / np.sum(np.abs(actual)))
        cov80 = float(np.mean((actual >= q["q10"]) & (actual <= q["q90"])))

        # Persist Timestral's live EIA forecast into ClickHouse forecasts table
        origin_ts = context_df["timestamp"].iloc[-1].to_pydatetime()
        run_id = f"eia_{dt.datetime.utcnow().strftime('%Y%m%d_%H%M%S')}"
        records = []
        for step in range(horizon):
            rec: dict[str, Any] = {
                "run_id": run_id,
                "stage": "backtest",
                "dataset": "eia_load",
                "series_id": "ERCO",
                "origin": fmt_ts(origin_ts),
                "step": step + 1,
                "ts": fmt_ts(holdout_df["timestamp"].iloc[step].to_pydatetime()),
                "model": s.timestral_model,
                "model_size": s.model_size,
                "covariates": "none",
                "context_len": int(len(context_df)),
            }
            for name in QUANTILE_COLUMNS:
                rec[name] = round(float(q[name][step]), 3)
            records.append(rec)
        db.insert_rows("forecasts", records)

        # Pull latest Battery Storage & Natural Gas spot price from ClickHouse
        batt = db.query(
            f"""
            SELECT max(generation) AS max_discharge_mw, min(generation) AS max_charge_mw, count() AS hours
            FROM {db.t('eia_fuel_mix')}
            WHERE respondent = 'ERCO' AND fuel_type = 'Battery Storage'
            """,
            label="eia_battery",
        )
        gas = db.query(
            f"""
            SELECT timestamp, price
            FROM {db.t('eia_gas_prices')}
            ORDER BY timestamp DESC
            LIMIT 1
            """,
            label="eia_gas",
        )

        tracing.score_trace("eia_timestral_wape", tim_wape, comment=f"Timestral {s.model_size} 24h WAPE on live 2026 ERCOT")
        tracing.score_trace("eia_official_wape", eia_wape, comment="Official EIA load_forecast 24h WAPE")
        tracing.score_trace("eia_coverage80", cov80, comment="Timestral q10-q90 coverage on live 2026 ERCOT")

        summary = {
            "run_id": run_id,
            "model": s.timestral_model,
            "origin": fmt_ts(origin_ts),
            "horizon_hours": horizon,
            "context_hours": int(len(context_df)),
            "timestral": {"mae_mw": round(tim_mae, 1), "wape_pct": round(tim_wape * 100, 2), "coverage80_pct": round(cov80 * 100, 1)},
            "official_eia_forecast": {"mae_mw": round(eia_mae, 1), "wape_pct": round(eia_wape * 100, 2)},
            "naive_24h": {"mae_mw": round(naive_mae, 1), "wape_pct": round(naive_wape * 100, 2)},
            "ercot_battery_storage": batt[0] if batt else None,
            "natural_gas_spot_usd": gas[0] if gas else None,
            "langfuse_trace_id": tracing.current_trace_id(),
            "langfuse_url": tracing.trace_url(tracing.current_trace_id()),
        }
        root.update(output=summary)
    tracing.flush()
    return summary
