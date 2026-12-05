-- Unified ClickHouse Schema for StormBreaker x Mistral (EnergyTwin AI)
-- Database: energytwin

CREATE DATABASE IF NOT EXISTS energytwin;

-- 1. Historical multi-zone ERCOT hourly load (8 Texas weather zones, 2004-2021)
CREATE TABLE IF NOT EXISTS energytwin.ercot_hourly (
    zone LowCardinality(String),
    ts DateTime('UTC'),
    load_mw Float32
) ENGINE = MergeTree()
ORDER BY (zone, ts);

-- 2. Historical wind farm hourly output (337 wind farms, 2019-2020)
CREATE TABLE IF NOT EXISTS energytwin.wind_farms_hourly (
    farm_id LowCardinality(String),
    ts DateTime('UTC'),
    power_mw Float32
) ENGINE = MergeTree()
ORDER BY (farm_id, ts);

-- 3. Historical US solar plant hourly output (5,166 solar plants, 2006)
CREATE TABLE IF NOT EXISTS energytwin.solar_1h (
    plant_id UInt32,
    subset LowCardinality(String),
    latitude Float32,
    longitude Float32,
    capacity_mw Float32,
    ts DateTime('UTC'),
    power_mw Float32
) ENGINE = MergeTree()
ORDER BY (plant_id, ts);

-- 4. Live EIA ERCOT hourly fuel mix (incl. Battery Storage, Solar, Wind, Gas, Nuclear)
CREATE TABLE IF NOT EXISTS energytwin.eia_fuel_mix (
    timestamp DateTime,
    respondent String,
    fuel_type String,
    generation Float64
) ENGINE = MergeTree()
ORDER BY (respondent, fuel_type, timestamp);

-- 5. Live EIA ERCOT hourly load & official EIA load forecast
CREATE TABLE IF NOT EXISTS energytwin.eia_load (
    timestamp DateTime,
    interval_end DateTime,
    respondent String,
    respondent_name String,
    load Float64,
    load_forecast Float64,
    net_generation Float64,
    total_interchange Float64
) ENGINE = MergeTree()
ORDER BY (respondent, timestamp);

-- 6. Live EIA Natural Gas spot prices
CREATE TABLE IF NOT EXISTS energytwin.eia_gas_prices (
    timestamp DateTime,
    product String,
    price_type String,
    price Float64
) ENGINE = MergeTree()
ORDER BY (product, price_type, timestamp);

-- 7. Timestral quantile forecasts persisted by the Forecast Agent
CREATE TABLE IF NOT EXISTS energytwin.forecasts (
    run_id String,
    created_at DateTime('UTC') DEFAULT now(),
    dataset LowCardinality(String),
    series_id LowCardinality(String),
    model_name LowCardinality(String),
    horizon_step UInt16,
    target_ts DateTime('UTC'),
    q10 Float32,
    q25 Float32,
    q50 Float32,
    q75 Float32,
    q90 Float32,
    actual Nullable(Float32)
) ENGINE = MergeTree()
ORDER BY (dataset, series_id, run_id, target_ts);

-- 8. Held-out backtest evaluation metrics vs. seasonal naive & EIA baselines
CREATE TABLE IF NOT EXISTS energytwin.backtest_runs (
    run_id String,
    created_at DateTime('UTC') DEFAULT now(),
    dataset LowCardinality(String),
    series_id LowCardinality(String),
    model_name LowCardinality(String),
    horizon_hours UInt16,
    mae Float32,
    mape Float32,
    wape Float32,
    pinball_q50 Float32,
    pinball_q90 Float32,
    coverage_80 Float32,
    baseline_mae Float32,
    baseline_wape Float32,
    improvement_pct Float32
) ENGINE = MergeTree()
ORDER BY (dataset, model_name, created_at, series_id);

-- 9. Multi-agent prescriptions, pandapower Critic checks, HITL approvals & Langfuse trace links
CREATE TABLE IF NOT EXISTS energytwin.agent_decisions (
    decision_id String,
    run_id String,
    langfuse_trace_id String,
    created_at DateTime('UTC') DEFAULT now(),
    zone LowCardinality(String),
    scenario LowCardinality(String),
    action_type LowCardinality(String),
    recommended_mw Float32,
    q50_mw Float32,
    q90_mw Float32,
    uncertainty_width_pct Float32,
    critic_status LowCardinality(String),
    critic_reason String,
    pandapower_max_loading_pct Float32,
    pandapower_min_vm_pu Float32,
    pandapower_max_vm_pu Float32,
    human_status LowCardinality(String),
    prescription_text String,
    sql_queries Array(String),
    cost_usd Float64
) ENGINE = MergeTree()
ORDER BY (created_at, zone, decision_id);
