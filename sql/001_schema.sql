-- EnergyTwin AI: ClickHouse schema.
-- Statements are separated by a line containing only ";". `{db}`, `{ercot_table}` and the `{col_*}` names
-- are replaced from the configuration (see energytwin/config.py).
-- Raw data: ercot_hourly holds the long format of autogluon/chronos_datasets; its columns are named by
-- ERCOT_COL_ID / ERCOT_COL_TS / ERCOT_COL_VALUE (zone, ts, load_mw in the team's ClickHouse Cloud).
-- All timestamps are stored as given by the source (naive local hours) and labelled UTC so that no
-- time-zone or daylight-saving conversion is ever applied.

CREATE DATABASE IF NOT EXISTS {db}
;
CREATE TABLE IF NOT EXISTS {db}.ercot_hourly
(
    {col_id}    LowCardinality(String),
    {col_ts}    DateTime('UTC'),
    {col_value} Float32
)
ENGINE = MergeTree
ORDER BY ({col_id}, {col_ts})
;
-- Optional hourly weather per zone (known-future covariate). Empty unless a loader fills it.
CREATE TABLE IF NOT EXISTS {db}.weather_hourly
(
    id             LowCardinality(String),
    timestamp      DateTime('UTC'),
    temperature_2m Float32,
    source         LowCardinality(String)
)
ENGINE = MergeTree
ORDER BY (id, timestamp)
;
-- Every Timestral forecast, one row per series and future step, with when it was made and by which model size.
CREATE TABLE IF NOT EXISTS {db}.forecasts
(
    run_id      String,
    stage       LowCardinality(String),   -- 'backtest' or 'live'
    dataset     LowCardinality(String),   -- source table, e.g. 'ercot_hourly'
    series_id   LowCardinality(String),
    origin      DateTime('UTC'),                 -- last observed timestamp given to the model
    step        UInt16,                   -- 1..horizon
    ts          DateTime('UTC'),                 -- origin + step hours
    q05         Float32,
    q10         Float32,
    q25         Float32,
    q50         Float32,
    q75         Float32,
    q90         Float32,
    q95         Float32,
    model       LowCardinality(String),
    model_size  LowCardinality(String),
    covariates  LowCardinality(String),   -- 'none', 'calendar', 'calendar+weather'
    context_len UInt32,
    made_at     DateTime('UTC') DEFAULT now()
)
ENGINE = MergeTree
ORDER BY (dataset, stage, run_id, series_id, origin, step)
;
-- Held-out backtest metrics per run and series, computed in SQL from `forecasts` joined to the actuals.
CREATE TABLE IF NOT EXISTS {db}.backtest_runs
(
    run_id       String,
    dataset      LowCardinality(String),
    series_id    LowCardinality(String),
    model        LowCardinality(String),
    model_size   LowCardinality(String),
    covariates   LowCardinality(String),
    horizon      UInt16,
    n_origins    UInt32,
    n_points     UInt64,
    first_origin DateTime('UTC'),
    last_origin  DateTime('UTC'),
    mae          Float64,
    mape         Float64,
    wape         Float64,
    pinball      Float64,                 -- mean pinball loss over the stored quantiles, divided by mean |actual|
    coverage80   Float64,                 -- share of actuals inside [q10, q90]
    naive_mae    Float64,                 -- seasonal naive: same hour one week earlier
    naive_wape   Float64,
    rel_mae      Float64,                 -- mae / naive_mae, below 1 means Timestral is better
    made_at      DateTime('UTC') DEFAULT now()
)
ENGINE = MergeTree
ORDER BY (dataset, run_id, series_id)
;
-- Every agent decision. Human status changes are new rows with a later updated_at (read with FINAL).
CREATE TABLE IF NOT EXISTS {db}.agent_decisions
(
    decision_id        String,
    run_id             String,
    created_at         DateTime('UTC'),
    updated_at         DateTime64(3, 'UTC'),
    question           String,
    origin             DateTime('UTC'),
    orchestrator_model LowCardinality(String),
    orchestrator_plan  String,            -- JSON: which agent took which step
    actions            String,            -- JSON list of prescribed actions with q50 / q90 figures
    summary            String,            -- Drafter text
    critic_verdict     LowCardinality(String),   -- 'APPROVED' or 'BLOCKED_FOR_HUMAN'
    critic_reasons     Array(String),
    critic_checks      String,            -- JSON
    powerflow          String,            -- JSON: pandapower AC power-flow metrics
    human_status       LowCardinality(String),   -- 'PENDING', 'APPROVED', 'REJECTED'
    human_actor        String,
    human_note         String,
    decided_at         Nullable(DateTime('UTC')),
    sql_queries        Array(String),
    langfuse_trace_id  String,
    cost_usd           Float64,
    latency_ms         UInt32,
    twin               String             -- JSON snapshot served to the 3D twin
)
ENGINE = ReplacingMergeTree(updated_at)
ORDER BY decision_id
;
-- Forecasts joined to actuals and to the seasonal-naive baseline (same hour one week earlier).
-- For horizons up to 168 hours the baseline only uses values observed at or before the origin.
CREATE OR REPLACE VIEW {db}.forecast_errors AS
SELECT
    f.run_id      AS run_id,
    f.stage       AS stage,
    f.dataset     AS dataset,
    f.series_id   AS series_id,
    f.origin      AS origin,
    f.step        AS step,
    f.ts          AS ts,
    f.model       AS model,
    f.model_size  AS model_size,
    f.covariates  AS covariates,
    a.{col_value} AS actual,
    n.{col_value} AS naive,
    f.q05 AS q05, f.q10 AS q10, f.q25 AS q25, f.q50 AS q50, f.q75 AS q75, f.q90 AS q90, f.q95 AS q95,
    abs(a.{col_value} - f.q50) AS abs_err,
    abs(a.{col_value} - n.{col_value}) AS naive_abs_err
FROM {db}.forecasts AS f
INNER JOIN {db}.{ercot_table} AS a ON a.{col_id} = f.series_id AND a.{col_ts} = f.ts
INNER JOIN {db}.{ercot_table} AS n ON n.{col_id} = f.series_id AND n.{col_ts} = f.ts - INTERVAL 168 HOUR
WHERE f.dataset = '{ercot_table}'
