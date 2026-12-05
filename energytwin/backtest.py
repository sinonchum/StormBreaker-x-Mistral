"""Held-out backtest.

Timestral forecasts a set of weekly origins it is given no data after, the forecasts are stored in
ClickHouse, and the metrics are computed in SQL against the actuals and against a seasonal-naive
baseline (the same hour one week earlier). The results are stored in `backtest_runs` and logged as
Langfuse scores.
"""

from __future__ import annotations

import datetime as dt
import logging

from . import tracing
from .config import QUANTILE_COLUMNS, QUANTILES, Settings
from .db import Database, fmt_ts
from .forecast import forecast_zones

log = logging.getLogger("energytwin.backtest")


def backtest_origins(last_ts: dt.datetime, n_origins: int, horizon: int, step_hours: int = 168) -> list[dt.datetime]:
    """Weekly origins whose full horizon ends at or before `last_ts`, oldest first."""
    last_origin = last_ts - dt.timedelta(hours=horizon)
    return [last_origin - dt.timedelta(hours=step_hours * k) for k in reversed(range(n_origins))]


def _pinball_sql() -> str:
    terms = [
        f"greatest({level} * (actual - {col}), ({level} - 1) * (actual - {col}))"
        for level, col in zip(QUANTILES, QUANTILE_COLUMNS)
    ]
    return "(" + " + ".join(terms) + f") / {len(terms)}"


def metrics_sql(db: Database, run_id: str, per_series: bool) -> str:
    series = "series_id" if per_series else "'ALL'"
    group = "run_id, dataset, series_id" if per_series else "run_id, dataset"
    return f"""
        SELECT
            run_id,
            dataset,
            {series} AS series_id,
            any(model) AS model,
            any(model_size) AS model_size,
            any(covariates) AS covariates,
            max(step) AS horizon,
            uniqExact(origin) AS n_origins,
            count() AS n_points,
            min(origin) AS first_origin,
            max(origin) AS last_origin,
            avg(abs_err) AS mae,
            avg(abs_err / nullIf(abs(actual), 0)) AS mape,
            sum(abs_err) / sum(abs(actual)) AS wape,
            2 * sum({_pinball_sql()}) / sum(abs(actual)) AS pinball,
            avg(actual >= q10 AND actual <= q90) AS coverage80,
            avg(naive_abs_err) AS naive_mae,
            sum(naive_abs_err) / sum(abs(actual)) AS naive_wape,
            avg(abs_err) / avg(naive_abs_err) AS rel_mae
        FROM {db.t('forecast_errors')}
        WHERE run_id = '{run_id}' AND stage = 'backtest'
        GROUP BY {group}
    """


METRIC_COLUMNS = (
    "run_id, dataset, series_id, model, model_size, covariates, horizon, n_origins, n_points, "
    "first_origin, last_origin, mae, mape, wape, pinball, coverage80, naive_mae, naive_wape, rel_mae"
)


def run_backtest(
    db: Database,
    s: Settings,
    n_origins: int = 8,
    end: dt.datetime | None = None,
    covariates: str = "calendar",
    run_id: str | None = None,
) -> dict:
    """Forecast `n_origins` weekly windows ending at `end` (default: end of the data) and score them."""
    run_id = run_id or f"bt_{dt.datetime.now(dt.timezone.utc):%Y%m%d_%H%M%S}_{s.model_size}_{covariates.replace('+', '_')}"
    horizon = s.horizon_hours
    last_ts = end or db.max_timestamp()
    origins = backtest_origins(last_ts, n_origins, horizon)

    with tracing.trace(
        "backtest",
        session_id=run_id,
        metadata={"model": s.timestral_model, "covariates": covariates, "n_origins": n_origins},
        input={"run_id": run_id, "origins": [fmt_ts(o) for o in origins], "horizon": horizon},
    ) as root:
        for origin in origins:
            log.info("backtest origin %s", fmt_ts(origin))
            forecast_zones(db, s, origin, run_id=run_id, stage="backtest", covariates=covariates)

        db.command(
            f"INSERT INTO {db.t('backtest_runs')} ({METRIC_COLUMNS}) {metrics_sql(db, run_id, per_series=True)}",
            label="backtest_metrics",
        )
        db.command(
            f"INSERT INTO {db.t('backtest_runs')} ({METRIC_COLUMNS}) {metrics_sql(db, run_id, per_series=False)}",
            label="backtest_metrics_all",
        )
        rows = db.query(
            f"SELECT * FROM {db.t('backtest_runs')} WHERE run_id = '{run_id}' ORDER BY series_id = 'ALL' DESC, series_id",
            label="backtest_read",
        )
        misses = worst_misses(db, run_id, limit=10)
        overall = next((r for r in rows if r["series_id"] == "ALL"), None)
        if overall:
            tracing.score_trace("backtest_wape", overall["wape"], comment=f"{run_id}: Timestral WAPE over all zones")
            tracing.score_trace(
                "backtest_wape_improvement",
                1.0 - overall["wape"] / overall["naive_wape"] if overall["naive_wape"] else 0.0,
                comment="1 - WAPE / seasonal-naive WAPE (same hour one week earlier); above 0 means Timestral is better",
            )
            tracing.score_trace(
                "uncertainty_calibration",
                1.0 - abs(overall["coverage80"] - 0.80),
                comment=f"1 - |coverage of the q10-q90 interval - 0.80|; coverage was {overall['coverage80']:.3f}",
            )
        root.update(output={"overall": overall, "worst_misses": misses[:3]})
        trace_id = tracing.current_trace_id()

    tracing.flush()
    return {"run_id": run_id, "origins": [fmt_ts(o) for o in origins], "metrics": rows, "worst_misses": misses, "trace_id": trace_id}


def worst_misses(db: Database, run_id: str, limit: int = 10) -> list[dict]:
    """The hours the forecast got most wrong, relative to the actual load."""
    return db.query(
        f"""
        SELECT series_id, origin, ts, step, round(actual, 1) AS actual, round(q10, 1) AS q10, round(q50, 1) AS q50,
               round(q90, 1) AS q90, round(abs_err / abs(actual), 4) AS rel_err,
               actual < q10 OR actual > q90 AS outside_80
        FROM {db.t('forecast_errors')}
        WHERE run_id = '{run_id}' AND stage = 'backtest'
        ORDER BY abs_err / abs(actual) DESC
        LIMIT {int(limit)}
        """,
        label="worst_misses",
    )


def latest_backtest(db: Database, s: Settings) -> dict[str, dict]:
    """Most recent backtest metrics per zone (and 'ALL'), or an empty dict."""
    rows = db.query(
        f"""
        SELECT series_id, run_id, wape, naive_wape, coverage80, mae, rel_mae, covariates, model_size, n_origins
        FROM {db.t('backtest_runs')}
        WHERE dataset = '{s.ercot_table}' AND run_id = (
            SELECT argMax(run_id, made_at) FROM {db.t('backtest_runs')} WHERE dataset = '{s.ercot_table}'
        )
        """,
        label="latest_backtest",
    )
    return {row["series_id"]: row for row in rows}


def format_report(result: dict) -> str:
    lines = [f"Backtest {result['run_id']}", f"origins: {result['origins'][0]} .. {result['origins'][-1]} ({len(result['origins'])} weekly windows)", ""]
    lines.append(f"{'zone':<10}{'WAPE':>8}{'naive':>8}{'relMAE':>8}{'MAE':>10}{'cov80':>8}{'pinball':>9}")
    for row in result["metrics"]:
        lines.append(
            f"{row['series_id']:<10}{row['wape']:>8.3%}{row['naive_wape']:>8.3%}{row['rel_mae']:>8.3f}"
            f"{row['mae']:>10.1f}{row['coverage80']:>8.1%}{row['pinball']:>9.4f}"
        )
    lines += ["", "Worst misses (relative error):"]
    for miss in result["worst_misses"][:5]:
        lines.append(
            f"  {miss['series_id']:<9} {miss['ts']}  actual {miss['actual']:>9.1f}  q50 {miss['q50']:>9.1f}  "
            f"[{miss['q10']:.0f}, {miss['q90']:.0f}]  off by {miss['rel_err']:.1%}"
        )
    return "\n".join(lines)
