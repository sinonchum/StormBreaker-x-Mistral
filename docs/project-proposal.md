# StormBreaker x Mistral — EnergyTwin AI (Track 3 Proposal)

**Event:** Ahead of Time — Mistral × ClickHouse Hackathon (Paris, December 5, 2026)
**Team:** StormBreaker
**Track:** Track 3 — The Plant Room (*Plan the week around weather and schedules*)

---

## 1. Problem & Registration Summary

- **One-liner:** An agentic grid digital twin that forecasts multi-zone load, solar, and wind with Timestral in ClickHouse, validates physical grid constraints with pandapower, and prescribes human-approved dispatch and maintenance actions via Mistral Large 4.
- **Short Description:** EnergyTwin AI turns probabilistic grid forecasts into physically verified operational decisions before overloads occur. Built on 48.87M+ rows of ERCOT load, US solar, and wind farm time series in ClickHouse, our multi-agent system orchestrated by Mistral Large 4 runs zero-shot Timestral quantile forecasts (q10–q90) and held-out backtests, then passes candidate dispatch, load-shifting, and maintenance plans through a pandapower-backed Critic agent that genuinely blocks unsafe voltage or line-loading violations for human-in-the-loop approval. Every SQL query, forecast, agent handoff, evaluation score, and per-run cost is traced end-to-end in Langfuse.

---

## 2. Official Track 3 Data in ClickHouse Cloud

All raw series are loaded from `autogluon/chronos_datasets` into our ClickHouse Cloud database `energytwin`:

- `energytwin.ercot_hourly`: **1,238,976 rows** — 8 Texas weather zones (`COAST`, `EAST`, `FAR_WEST`, `NORTH`, `NORTH_C`, `SOUTHERN`, `SOUTH_C`, `WEST`), hourly 2004–2021.
- `energytwin.wind_farms_hourly`: **2,380,986 rows** — 337 wind farms, hourly Aug 2019–Jul 2020.
- `energytwin.solar_1h`: **45,254,160 rows** — 5,166 US solar plants, hourly 2006.
- Output & audit tables:
  - `energytwin.forecasts` — every Timestral forecast with `run_id`, timestamp, model size, and quantiles (`q10`, `q25`, `q50`, `q75`, `q90`).
  - `energytwin.backtest_runs` — held-out backtest metrics (`MAE`, `MAPE`, `WAPE`, pinball loss, 80% coverage) vs. seasonal naive baseline.
  - `energytwin.agent_decisions` — every multi-agent recommendation, pandapower AC load-flow metrics, Critic verdict (`APPROVED` / `BLOCKED_FOR_HUMAN`), human-in-the-loop status, SQL queries executed, Langfuse trace ID, and cost.

---

## 3. Alignment with Judging Rubric (100 Points)

- **Forecast & Prescription Quality (25 pts):**
  - 100% of forecasts produced by **Timestral**; seasonal naive used strictly as baseline.
  - Held-out backtest on unseen horizon windows with exact WAPE/MAE/coverage comparison and explicit analysis of worst-forecast periods (e.g., extreme weather / sharp load ramps).
  - Operator-ready prescriptions (maintenance scheduling, load shifting, battery/capacity dispatch) with uncertainty ranges (`q50` vs. `q90`) beside every MW figure.
- **Multi-Agent Design (25 pts):**
  - Clear role separation orchestrated by **Mistral Large 4**: `Data Agent → Forecast Agent → Critic Agent → Drafter Agent`.
  - **Differentiator — Physics-Aware Critic:** Validates candidate actions via **pandapower** AC power flow (CIGRE MV / feeder model) plus forecast uncertainty width; genuinely halts execution and routes to **Human-in-the-loop** whenever line loading > 90%, bus voltage leaves `[0.95, 1.05]` p.u., or `q90 - q10` spread exceeds safety threshold.
- **Observability & Evaluation (20 pts):**
  - Every orchestrator step, sub-agent call, SQL query, Timestral inference, and pandapower check traced in **Langfuse**.
  - Automated scored evaluations logged directly to Langfuse (`backtest_wape_improvement`, `grid_safety_compliance`, `uncertainty_calibration`) alongside per-run latency and USD cost.
- **ClickHouse at Scale (15 pts):**
  - 48.87M+ rows across 5,511 energy series queried with SQL aggregations; batch forecasts and agent outputs persisted back into ClickHouse for longitudinal comparison.
- **Decision & Impact (15 pts):**
  - Actionable operational orders with explicit trade-offs (e.g., covering `q90` peak load vs. `q50` median cost) and zero unsupervised real-world actuation.

---

## 4. Demo Flow (3–5 Minutes)

1. **Live Trigger / Operator Question:** Inject a Texas summer heatwave / peak-load scenario across ERCOT zones.
2. **Orchestrator Plan:** Show Mistral Large 4 delegating to Data, Forecast, Critic, and Drafter agents.
3. **ClickHouse SQL + Timestral Forecast:** Show SQL queries, batch quantile curves (`q10`–`q90`), and held-out backtest vs. seasonal naive baseline (including worst misses).
4. **Critic Block & Human-in-the-Loop Decision:** Show pandapower detecting a feeder overload under `q90` peak demand, Critic blocking naive dispatch, and Drafter issuing a revised battery/load-shift prescription with uncertainty bounds for human approval.
5. **Langfuse Trace:** Open the exact trace for that run showing full spans, eval scores, latency, and cost.
