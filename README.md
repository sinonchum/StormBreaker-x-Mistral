# StormBreaker x Mistral — EnergyTwin AI

**Ahead of Time: A Hackathon by Mistral and ClickHouse · Paris, December 5, 2026**
**Track 3 — The Plant Room**

> An agentic grid digital twin that forecasts multi-zone load, solar, and wind with **Timestral** in **ClickHouse**, validates physical grid constraints with **pandapower**, and prescribes human-approved dispatch and maintenance actions via **Mistral Large 4**.

## Overview

**EnergyTwin AI** turns probabilistic grid forecasts into physically verified operational decisions before overloads occur.

- **Data at Scale (Unified ClickHouse Cloud — 48.87M+ rows across 9 tables in `energytwin`):**
  - `energytwin.ercot_hourly`: 1,238,832 clean rows — hourly load across 8 Texas weather zones (2004–2021)
  - `energytwin.wind_farms_hourly`: 2,380,986 rows — 337 wind farms (2019–2020)
  - `energytwin.solar_1h`: 45,254,160 rows — 5,166 US solar plants (2006)
  - `energytwin.eia_fuel_mix`: 2,085 rows — live 2026 ERCOT hourly fuel mix (incl. Battery Storage, Solar, Wind, Gas)
  - `energytwin.eia_load`: 169 rows — live 2026 ERCOT hourly load & official EIA load forecast
  - `energytwin.eia_gas_prices`: 2 rows — live 2026 Natural Gas spot prices
  - Output tables: `energytwin.forecasts`, `energytwin.backtest_runs`, `energytwin.agent_decisions`
- **Probabilistic Forecasting (Timestral):** Zero-shot quantile forecasts (`q10`–`q90`) with held-out backtests benchmarked against seasonal naive baselines and transparent miss analysis.
- **Multi-Agent Orchestration (Mistral Large 4):**
  - **Orchestrator (Mistral Large 4):** Plans investigation, delegates steps, synthesizes final prescription.
  - **Data Agent:** Queries historical load, generation, and anomalies directly from ClickHouse via SQL.
  - **Forecast Agent:** Generates Timestral quantile forecasts and persists all outputs + backtest metrics to ClickHouse.
  - **Critic Agent (pandapower):** Runs AC power-flow checks (line loading & bus voltage limits) and inspects forecast uncertainty width — **genuinely blocking** unsafe dispatch plans and escalating to **Human-in-the-loop** approval.
  - **Drafter Agent:** Produces operator-ready maintenance, load-shifting, and battery dispatch orders with `q50` / `q90` uncertainty ranges attached.
- **Observability & Evaluation (Langfuse):** Full end-to-end trace of every prompt, SQL query, tool call, pandapower check, scored evaluation (backtest WAPE/MAE + physical constraint compliance), and per-run USD cost.

## Documentation

- [Project Proposal & Architecture](docs/project-proposal.md)
- [Work Division & Acceptance Testing](docs/work-division-and-acceptance.md)
- [Track Selection Analysis (EN / FR / ZH)](docs/track-analysis.md)
