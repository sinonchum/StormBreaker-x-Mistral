-- EnergyTwin AI: objects the v1 pipeline adds on top of the shared tables in sql/schema.sql.
-- Nothing here changes a shared table. Statements are separated by a line containing only ";".
-- `{db}`, `{ercot_table}` and the `{col_*}` names are replaced from the configuration (energytwin/config.py).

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
-- One row per agent run with everything the 3D twin and the audit trail need. The shared table
-- `agent_decisions` holds one flat row per prescribed action; this table holds the whole decision.
-- Human status changes are new rows with a later updated_at (read with FINAL).
CREATE TABLE IF NOT EXISTS {db}.decision_snapshots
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
-- The forecast origin is not stored in `forecasts`; it is target_ts minus horizon_step hours.
CREATE OR REPLACE VIEW {db}.forecast_errors AS
SELECT
    f.run_id       AS run_id,
    f.dataset      AS dataset,
    f.series_id    AS series_id,
    f.target_ts - toIntervalHour(f.horizon_step) AS origin,
    f.horizon_step AS step,
    f.target_ts    AS ts,
    f.model_name   AS model_name,
    a.{col_value}  AS actual,
    n.{col_value}  AS naive,
    f.q10 AS q10, f.q25 AS q25, f.q50 AS q50, f.q75 AS q75, f.q90 AS q90,
    abs(a.{col_value} - f.q50) AS abs_err,
    abs(a.{col_value} - n.{col_value}) AS naive_abs_err
FROM {db}.forecasts AS f
INNER JOIN {db}.{ercot_table} AS a ON a.{col_id} = f.series_id AND a.{col_ts} = f.target_ts
INNER JOIN {db}.{ercot_table} AS n ON n.{col_id} = f.series_id AND n.{col_ts} = f.target_ts - INTERVAL 168 HOUR
WHERE f.dataset = '{ercot_table}' AND isFinite(a.{col_value}) AND isFinite(n.{col_value})
