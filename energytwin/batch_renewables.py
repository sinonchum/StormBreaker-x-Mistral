"""Large-scale batch forecasting across 100 US solar plants (solar_1h, 45.25M rows)
and 100 wind farms (wind_farms_hourly, 2.38M rows) directly from ClickHouse Cloud.

Pulls context + 24h held-out actuals in single SQL queries, runs batched Timestral
quantile forecasts, evaluates WAPE vs seasonal-naive (t-24h), persists every forecast
step to `energytwin.forecasts` and aggregate metrics to `energytwin.backtest_runs`,
and logs full spans + eval scores to Langfuse.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import time
from typing import Any

import numpy as np
import pandas as pd

from . import tracing
from .config import QUANTILE_COLUMNS, QUANTILES, Settings, get_settings
from .db import Database, fmt_ts
from .forecast import get_forecaster

log = logging.getLogger("energytwin.batch_renewables")


def _batch_forecast_dataset(
    db: Database,
    s: Settings,
    *,
    dataset: str,
    id_col: str,
    ts_col: str,
    val_col: str,
    n_series: int = 100,
    context_hours: int = 336,
    horizon: int = 24,
    model_name: str = "mistralai/Timestral-28M",
    batch_size: int = 32,
) -> dict[str, Any]:
    with tracing.span(f"batch_forecast.{dataset}", input={"dataset": dataset, "n_series": n_series, "horizon": horizon, "model": model_name}) as sp:
        # 1. Pick top-N active series and the common end timestamp via SQL
        meta = db.query(
            f"""
            SELECT
                toString({id_col}) AS sid,
                max({ts_col}) AS max_ts,
                count() AS n_rows
            FROM {db.t(dataset)}
            GROUP BY sid
            HAVING n_rows >= {context_hours + horizon}
            ORDER BY sid
            LIMIT {n_series}
            """,
            label=f"select_{dataset}_series",
        )
        if not meta:
            raise RuntimeError(f"No series with >= {context_hours + horizon} rows in {dataset}")

        end_ts = pd.to_datetime(min(r["max_ts"] for r in meta))
        origin_ts = end_ts - pd.Timedelta(hours=horizon)
        start_ts = origin_ts - pd.Timedelta(hours=context_hours)
        sids = [r["sid"] for r in meta]
        in_list = ",".join(f"'{sid}'" for sid in sids)

        # 2. Pull all N series in a single ClickHouse SQL query
        rows = db.query(
            f"""
            SELECT toString({id_col}) AS sid, {ts_col} AS ts, {val_col} AS val
            FROM {db.t(dataset)}
            WHERE toString({id_col}) IN ({in_list})
              AND {ts_col} > '{fmt_ts(start_ts.to_pydatetime())}'
              AND {ts_col} <= '{fmt_ts(end_ts.to_pydatetime())}'
            ORDER BY sid, ts
            """,
            label=f"pull_{dataset}_batch",
        )
        df = pd.DataFrame(rows)
        df["ts"] = pd.to_datetime(df["ts"])
        wide = df.pivot_table(index="ts", columns="sid", values="val", aggfunc="mean")
        full_idx = pd.date_range(start_ts + pd.Timedelta(hours=1), end_ts, freq="h")
        wide = wide.reindex(full_idx)

        valid_sids = [c for c in wide.columns if wide[c].iloc[:-horizon].notna().sum() >= context_hours // 2 and wide[c].iloc[-horizon:].notna().all()]
        wide = wide[valid_sids]

        ctx_arr = wide.iloc[:-horizon].to_numpy(dtype=np.float32).T  # (N, context_hours)
        act_arr = wide.iloc[-horizon:].to_numpy(dtype=np.float64).T  # (N, horizon)
        naive_arr = wide.iloc[-2 * horizon : -horizon].to_numpy(dtype=np.float64).T  # t-24h seasonal naive

        # 3. Batched Timestral inference
        forecaster = get_forecaster(model_name)
        t0 = time.time()
        q_out: dict[str, list[np.ndarray]] = {col: [] for col in QUANTILE_COLUMNS}
        for i in range(0, len(valid_sids), batch_size):
            batch_ctx = ctx_arr[i : i + batch_size, None, :]  # (B, 1, T)
            res = forecaster.forecast(batch_ctx, prediction_length=horizon)
            for level, col in zip(QUANTILES, QUANTILE_COLUMNS):
                q_out[col].append(np.asarray(res.quantile(level), dtype=np.float64)[:, 0, :])
        elapsed = time.time() - t0
        q_full = {col: np.concatenate(parts, axis=0) for col, parts in q_out.items()}

        # 4. Evaluate metrics across all N series
        q50 = q_full["q50"]
        q10 = q_full["q10"]
        q90 = q_full["q90"]
        abs_err = np.abs(act_arr - q50)
        naive_err = np.abs(act_arr - naive_arr)
        denom = float(np.sum(np.abs(act_arr)))
        wape = float(np.sum(abs_err) / denom) if denom > 0 else 0.0
        naive_wape = float(np.sum(naive_err) / denom) if denom > 0 else 0.0
        mae = float(np.mean(abs_err))
        naive_mae = float(np.mean(naive_err))
        rel_mae = float(mae / naive_mae) if naive_mae > 0 else 1.0
        cov80 = float(np.mean((act_arr >= q10) & (act_arr <= q90)))

        # 5. Persist all forecast rows & summary backtest row to ClickHouse Cloud
        model_size = model_name.rsplit("-", 1)[-1]
        run_id = f"batch_{dataset}_{dt.datetime.utcnow().strftime('%Y%m%d_%H%M%S')}_{model_size}"
        future_idx = wide.index[-horizon:]
        fc_records = []
        for si, sid in enumerate(valid_sids):
            for step in range(horizon):
                rec: dict[str, Any] = {
                    "run_id": run_id,
                    "stage": "backtest",
                    "dataset": dataset,
                    "series_id": str(sid),
                    "origin": fmt_ts(origin_ts.to_pydatetime()),
                    "step": step + 1,
                    "ts": fmt_ts(future_idx[step].to_pydatetime()),
                    "model": model_name,
                    "model_size": model_size,
                    "covariates": "none",
                    "context_len": int(context_hours),
                }
                for col in QUANTILE_COLUMNS:
                    rec[col] = round(float(q_full[col][si, step]), 3)
                fc_records.append(rec)
        db.insert_rows("forecasts", fc_records)

        bt_row = {
            "run_id": run_id,
            "dataset": dataset,
            "series_id": f"ALL_{len(valid_sids)}_PLANTS",
            "model": model_name,
            "model_size": model_size,
            "covariates": "none",
            "horizon": horizon,
            "n_origins": len(valid_sids),
            "n_points": int(len(valid_sids) * horizon),
            "first_origin": fmt_ts(origin_ts.to_pydatetime()),
            "last_origin": fmt_ts(origin_ts.to_pydatetime()),
            "mae": round(mae, 4),
            "mape": 0.0,
            "wape": round(wape, 5),
            "pinball": 0.0,
            "coverage80": round(cov80, 4),
            "naive_mae": round(naive_mae, 4),
            "naive_wape": round(naive_wape, 5),
            "rel_mae": round(rel_mae, 4),
        }
        db.insert_rows("backtest_runs", [bt_row])

        summary = {
            "run_id": run_id,
            "dataset": dataset,
            "model": model_name,
            "series_forecasted": len(valid_sids),
            "forecast_rows_written": len(fc_records),
            "elapsed_seconds": round(elapsed, 2),
            "wape_pct": round(wape * 100, 2),
            "naive_24h_wape_pct": round(naive_wape * 100, 2),
            "rel_mae": round(rel_mae, 3),
            "coverage80_pct": round(cov80 * 100, 1),
        }
        sp.update(output=summary)
        return summary


def run_batch_renewables(db: Database, s: Settings, n_per_dataset: int = 100, model_name: str = "mistralai/Timestral-28M") -> dict[str, Any]:
    with tracing.trace("energytwin.batch_renewables", metadata={"n_per_dataset": n_per_dataset, "model": model_name}) as root:
        solar = _batch_forecast_dataset(
            db, s, dataset="solar_1h", id_col="plant_id", ts_col="ts", val_col="power_mw", n_series=n_per_dataset, model_name=model_name
        )
        wind = _batch_forecast_dataset(
            db, s, dataset="wind_farms_hourly", id_col="farm_id", ts_col="ts", val_col="power_mw", n_series=n_per_dataset, model_name=model_name
        )
        tracing.score_trace("solar_100_wape", solar["wape_pct"] / 100.0, comment=f"100 solar plants WAPE ({solar['rel_mae']} relMAE)")
        tracing.score_trace("wind_100_wape", wind["wape_pct"] / 100.0, comment=f"100 wind farms WAPE ({wind['rel_mae']} relMAE)")
        out = {
            "solar_1h": solar,
            "wind_farms_hourly": wind,
            "total_series_forecasted": solar["series_forecasted"] + wind["series_forecasted"],
            "total_forecast_rows_written": solar["forecast_rows_written"] + wind["forecast_rows_written"],
            "langfuse_trace_id": tracing.current_trace_id(),
            "langfuse_url": tracing.trace_url(tracing.current_trace_id()),
        }
        root.update(output=out)
    tracing.flush()
    return out


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    settings = get_settings()
    database = Database(settings)
    print(json.dumps(run_batch_renewables(database, settings), indent=2))
