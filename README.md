# StormBreaker × Mistral — EnergyTwin AI

> **Ahead of Time: A Hackathon by Mistral and ClickHouse · Paris, December 5, 2026**
> **Track 3 — The Plant Room** · *Plan the week around weather and schedules*

[![Track](https://img.shields.io/badge/Track%203-The%20Plant%20Room-1E3A8A?style=flat-square)](#)
[![ClickHouse](https://img.shields.io/badge/ClickHouse%20Cloud-49.17M%20rows-111827?style=flat-square)](#clickhouse-data-catalog)
[![Forecast](https://img.shields.io/badge/Timestral--209M-2.86%25%20Summer%20WAPE-166534?style=flat-square)](#backtest-results)
[![Orchestrator](https://img.shields.io/badge/Orchestrator-Mistral%20Large%204-1E3A8A?style=flat-square)](#multi-agent-sequence--safety-loop)
[![Observability](https://img.shields.io/badge/Langfuse-21%20Spans%20%7C%20%240.0178%2Frun-166534?style=flat-square)](#observability-cost--langfuse-traces)
[![Tests](https://img.shields.io/badge/pytest-18%20passed-166534?style=flat-square)](#quickstart)

**EnergyTwin AI** is an agentic week-ahead digital twin of the Texas ERCOT power grid. It forecasts hourly load across all 8 ERCOT weather zones jointly with **Timestral-209M**, validates physical grid limits via a **pandapower** AC power-flow Critic that genuinely blocks unsafe plans, and uses **Mistral Large 4** to orchestrate deterministic load-shift, capacity, and maintenance prescriptions for named **human-in-the-loop** sign-off. Every dataset, forecast, SQL backtest, and approval lands in **ClickHouse Cloud**, and every run is traced end-to-end in **Langfuse**.

**Core design rule:** *The LLM never invents a single megawatt number.* Every MW figure, quantile, and thermal limit comes from ClickHouse SQL, Timestral-209M, or pandapower. Nothing executes without named human approval.

---

## Key Verified Results

| Metric | Result | Benchmark / Context |
|---|---|---|
| **ClickHouse Cloud Scale** | **49,177,348 rows** (10 tables + SQL view) | `ercot_hourly`, `weather_hourly`, `solar_1h`, `wind_farms_hourly`, live 2026 `eia_*` |
| **Summer 2021 Held-Out WAPE** | **2.86%** (`relMAE 0.374`, **-62.6%**) | vs. `7.65%` seasonal naive · `5.80%` calendar-only · `84.2%` q10–q90 coverage |
| **Winter 2021 Held-Out WAPE** | **8.33%** (`relMAE 0.425`, **-57.5%**) | vs. `19.59%` seasonal naive (includes Feb 2021 Texas freeze) |
| **Renewable Batch Scale** | **200 plants in 2.25 s** (4,800 rows written) | 100 wind farms (`11.83%` vs `13.80%` naive) + 100 US solar plants |
| **Critic Safety Gate** | **`BLOCKED_FOR_HUMAN`** → **`70.13%` safe** | Aug 2019 record peak (`Coast +509 MW` at q90); mitigated plan passes pandapower |
| **Langfuse Observability** | **21 nested spans · `$0.010–$0.024`/run** | Automated eval scores (`critic_blocked`, `grid_safety_compliance`, `backtest_wape`) |

---

## System Architecture

```mermaid
flowchart LR
    subgraph CH["ClickHouse Cloud · energytwin (49.17M rows)"]
        RAW["Raw Time Series\nercot_hourly (1.24M)\nweather_hourly (257K)\nsolar_1h (45.25M)\nwind_farms_hourly (2.38M)\neia_* live 2026"]
        OUT["Audit & Forecast Tables\nforecasts (7 quantiles, made_at, model_size)\nbacktest_runs\nagent_decisions (ReplacingMergeTree)\nforecast_errors (SQL View)"]
    end

    subgraph ORCH["Mistral Large 4 Orchestrator (Tool Calling)"]
        DA["1. Data Agent\nSQL peaks & backtest"]
        FA["2. Forecast Agent\nTimestral-209M\n8 zones × 168h"]
        CA["3. Critic Agent\n4 hard gates +\npandapower AC flow"]
        DR["4. Drafter Agent\nDeterministic q90/q50\nplan + briefing"]
        DA --> FA --> CA --> DR
        DR -. "Re-check mitigated grid" .-> CA
    end

    subgraph UI["Operator Interface (FastAPI + Three.js)"]
        TWIN["3D Texas Digital Twin\n/api/twin · /api/whatif\n/solar.html"]
        HITL["Named Human Approval\n/approve · /reject\n(Zero unsupervised actuation)"]
        TWIN --> HITL
    end

    LF["Langfuse Cloud\n21 nested spans · SQL + LLM\nScored Evals · Exact USD Cost"]

    RAW --> DA
    RAW --> FA
    FA --> OUT
    CA --> OUT
    DR --> OUT
    OUT --> TWIN
    HITL --> OUT
    ORCH -. "OpenTelemetry + Scores" .-> LF
    HITL -. "human_approved score" .-> LF
```

---

## Multi-Agent Sequence & Safety Loop

```mermaid
sequenceDiagram
    actor Op as Grid Operator
    participant M as Orchestrator (Mistral Large 4)
    participant D as Data Agent (ClickHouse SQL)
    participant F as Forecast Agent (Timestral-209M)
    participant C as Critic Agent (Rules + pandapower)
    participant P as Drafter Agent (Planner + LLM)
    participant CH as ClickHouse Cloud
    participant LF as Langfuse Cloud

    Op->>M: Plan ERCOT week (e.g. 2019-08-08 peak)
    M->>D: Fetch 8-zone design peaks & latest backtest
    D->>CH: SELECT max(load_mw), backtest_runs
    CH-->>D: Zone limits + WAPE 2.86% / cov80 84.2%
    D-->>M: Context summary

    M->>F: Run 168h multivariate forecast (calendar+weather)
    F->>CH: Fetch 8,760h history + ERA5 temperatures
    F->>F: Timestral-209M joint 8-zone inference (q05–q95)
    F->>CH: INSERT INTO energytwin.forecasts
    F-->>M: Forecast ID + peak quantiles

    M->>C: Audit raw forecast
    C->>C: Check design peak, spread >35%, cov80 <60%, pandapower AC flow
    C-->>M: BLOCKED_FOR_HUMAN (Coast +509 MW, Far West +72 MW, West +54 MW)

    M->>P: Draft deterministic mitigations (q90 & q50)
    P->>P: Compute load shifts, extra capacity, 6h maintenance windows
    P->>C: Re-check mitigated forecast + pandapower AC flow
    C-->>P: All gates pass (max line loading 70.13%, 0.962–1.030 p.u.)
    P->>CH: INSERT INTO energytwin.agent_decisions (BLOCKED_FOR_HUMAN)
    P-->>M: Verified operator briefing

    M-->>LF: Flush 21 spans + eval scores + USD cost ($0.0178)
    M-->>Op: Present plan in 3D Twin (What-If + Approve/Reject)
    Op->>CH: Named sign-off → immutable ReplacingMergeTree row
```

---

## ClickHouse Data Catalog

The unified ClickHouse Cloud database `energytwin` holds **49.17 million rows** across 10 tables plus the `forecast_errors` SQL view (schema defined in [`sql/001_schema.sql`](sql/001_schema.sql)):

```mermaid
flowchart TD
    E["ercot_hourly\n1,238,832 rows · 8 TX zones (2004–2021)"] --> F["forecasts\n7 quantiles + made_at + model_size"]
    W["weather_hourly\n257,280 rows · Open-Meteo ERA5 temp"] --> F
    F --> FE["forecast_errors (SQL View)\nJoins actuals & t-168h seasonal naive"]
    E --> FE
    FE --> BT["backtest_runs\nWAPE, naive WAPE, relMAE, cov80, pinball"]
    F --> AD["agent_decisions (ReplacingMergeTree)\nCritic verdict, actions, HITL approvals"]
    BT --> AD
    S["solar_1h · 45.25M rows (5,166 US plants)"] -. "Batch scale (2.25s)" .-> F
    WI["wind_farms_hourly · 2.38M rows (337 farms)"] -. "Batch scale (2.25s)" .-> F
    EIA["eia_load / eia_fuel_mix / eia_gas_prices\nLive 2026 ERCOT + ±8GW Battery + $3.14 Gas"] -. "Live benchmark" .-> BT
```

- **Deployed schema:** [`sql/001_schema.sql`](sql/001_schema.sql) (`ercot_hourly` columns: `zone`, `ts`, `load_mw`).
- **Data separation discipline:** `solar_1h` (2006 US) and `wind_farms_hourly` (2019–2020 Australia) cover different regions/years than Texas ERCOT load, so they are **never** subtracted from ERCOT load (see [`docs/data-notes.md`](docs/data-notes.md)).

---

## Backtest Results

Every rolling-origin backtest scores **8 weekly windows × 168 hours × 8 zones = 10,752 hours** inside ClickHouse SQL (`forecast_errors` view). No data after each forecast origin is visible to the model. Baseline: same hour one week earlier (`t - 168h`).

| Period (8 Weekly Origins) | Model | Covariates | WAPE | Seasonal Naive | Relative MAE | q10–q90 Coverage (80% nom.) |
|---|---|---|---:|---:|---:|---:|
| **Summer 2021 (Jul 7 – Aug 25)** | **Timestral-209M** | **calendar+weather** | **2.86%** | **7.65%** | **0.374** | **84.2%** |
| Summer 2021 (Jul 7 – Aug 25) | Timestral-209M | calendar | 5.80% | 7.65% | 0.758 | 81.4% |
| Summer 2021 (Jul 7 – Aug 25) | Timestral-28M | calendar | 5.46% | 7.65% | 0.713 | 86.1% |
| Summer 2021 (Jul 7 – Aug 25) | Timestral-28M | none | 5.47% | 7.65% | 0.715 | 85.9% |
| Summer 2021 (Jul 7 – Aug 25) | Timestral-5M | calendar | 5.41% | 7.65% | 0.707 | 89.2% |
| **Winter 2021 (Jan 4 – Feb 22)** | **Timestral-209M** | **calendar+weather** | **8.33%** | **19.59%** | **0.425** | **70.9%** |
| Winter 2021 (Jan 4 – Feb 22) | Timestral-28M | calendar | 12.53% | 19.59% | 0.639 | 77.0% |

### Large-Scale Renewable Batch Forecast (200 Assets · ClickHouse Cloud)

- **100 Wind Farms (`wind_farms_hourly`, 2.38M rows → 2,400 forecast rows in 1.07 s):** Timestral-28M WAPE **`11.83%`** vs. 24h naive **`13.80%`** (`relMAE = 0.857`, **-14.3%**, `cov80 = 90.1%`).
- **100 US Solar Plants (`solar_1h`, 45.25M rows → 2,400 forecast rows in 1.18 s):** Timestral-28M WAPE `194.85%` vs. `94.28%` 24h naive (`relMAE = 2.07`, `cov80 = 87.2%`) — **Timestral underperforms baseline here** on an overcast Dec 31 day with near-zero output and no irradiance covariate.
- **Langfuse trace:** `1d7c93771ea4daf3391a6351711ee4b2` (`python -m energytwin.batch_renewables`)

### Misses & Honest Caveats

- **Feb 16–17, 2021 Texas Freeze (Far West):** With temperature covariates, Timestral predicted ~3,610 MW of true heating demand while forced rolling blackouts capped metered load at ~1,305 MW. The error measures **unserved demand** during a supply-side collapse that no load-only series can anticipate.
- **Weather Backtest Upper Bound:** Over the 168h held-out horizon, `weather_hourly` uses observed Open-Meteo ERA5 temperatures (perfect-weather upper bound). Live production consumes 7-day NWP weather forecasts, whose error sits between `2.86%` and `5.80%`.
- **Calendar-Only Covariates:** Weekend/US-holiday flags move summer WAPE by only `0.01` pts; temperature is the true driver.
- **EIA 24h Holdout (`eia_load`):** On the short 145h live context, Timestral-209M (`1.55%` WAPE, 100% coverage) trailed the 24h naive baseline (`1.38%`) while beating the official EIA tail (`19.15%`).

---

## Observability, Cost & Langfuse Traces

Every run emits a single public root trace via OpenTelemetry (`set_current_trace_as_public()`) with **21 nested observations**, automated numeric evaluation scores (`critic_blocked`, `grid_safety_compliance`, `backtest_wape`, `backtest_wape_improvement`, `uncertainty_calibration`, `run_cost_usd`, `human_approved`), and exact token pricing:

| Run / Experiment | Verdict / Outcome | Cost | Langfuse Trace ID |
|---|---|---:|---|
| **ERCOT Peak (`2019-08-08`, `calendar+weather`)** | `BLOCKED_FOR_HUMAN` → 12 actions verified (`70.13%` max loading) | **$0.0178** | `11b2da5cc008e7794fca7230846b01f4` |
| **Spring Expansion (`2019-05-13`, `calendar+weather`)** | `BLOCKED_FOR_HUMAN` (Far West +122 MW) → 4 shifts verified | **$0.0101** | `107e7f2aebf3c47594cc2d8c423d303f` |
| **Summer 2021 Backtest (`209M`, `calendar+weather`)** | `2.86%` WAPE vs `7.65%` naive · `84.2%` cov80 | — | `e22fac08a534be9eeb4adf8445636e6f` |
| **Winter 2021 Backtest (`209M`, `calendar+weather`)** | `8.33%` WAPE vs `19.59%` naive · `70.9%` cov80 | — | `da7c33a07ac694bd5a88679a7143c426` |
| **200-Plant Renewable Batch (100 solar + 100 wind)** | Wind `11.83%` vs `13.80%` naive (2.25 s total) | — | `1d7c93771ea4daf3391a6351711ee4b2` |
| **Live 2026 EIA Benchmark (`eia_load` + Battery/Gas)** | `1.55%` WAPE · ±8 GW Battery · `$3.14` Gas | — | `c7861e9ee0ea93453d4ac7ffb0859876` |

---

## Scope & Boundaries

| Component | Status | Notes |
|---|---|---|
| ClickHouse Cloud 49.17M rows + SQL `forecast_errors` view | **Live** | Embedded `chDB` fallback supported when `CLICKHOUSE_HOST` is empty |
| Timestral-209M multivariate forecast + ERA5 weather covariates | **Live** | Stored with `made_at`, `model_size`, 7 quantiles (`q05`–`q95`) |
| Mistral Large 4 tool-calling orchestrator + 4 agents | **Live** | `MISTRAL_REASONING_EFFORT=low` keeps cost at `$0.010–$0.024`/run |
| Deterministic Critic + `pandapower` CIGRE MV AC power flow | **Live** | Representative feeder proxy (real ERCOT line topology is CEII-restricted) |
| 3D Texas Digital Twin (`/`), Renewable Explorer (`/solar.html`), HITL API | **Live** | Interactive What-If re-runs Critic live; Approve writes immutable audit row |
| Nodal LMP electricity prices & battery SoC dispatch | **Not yet implemented** | Load-shift windows (`03:00–06:00 → 15:00–18:00`) map directly to battery charge/discharge; live EIA battery & `$3.14` gas ingested |

---

## Quickstart

```bash
uv sync                                  # Python 3.11+ (Timestral, pandapower, clickhouse-connect, Langfuse)
cp .env.example .env                     # Configure ClickHouse Cloud, Mistral, and Langfuse keys
uv run python -m energytwin init-db      # Create tables and forecast_errors SQL view
uv run python -m energytwin load-ercot   # Load 1.24M ERCOT rows (skip if already in ClickHouse Cloud)
uv run python -m energytwin backtest --origins 8 --covariates calendar+weather
uv run python -m energytwin run --origin "2019-08-08 00:00:00" --covariates calendar+weather
uv run python -m energytwin serve        # 3D Twin at http://127.0.0.1:8000 & /solar.html
uv run pytest                            # 18 unit & API contract tests (no network required)
```

---

## Repository Layout

```text
energytwin/
  config.py            Environment config, 8 ERCOT zones, Critic thresholds
  db.py                ClickHouse Cloud / embedded chDB client + SQL query logger
  forecast.py          Timestral multivariate forecaster + calendar/weather covariates
  backtest.py          Rolling-origin SQL backtest + Langfuse evaluation scoring
  batch_renewables.py  200-plant solar & wind ClickHouse batch forecaster
  eia_benchmark.py     Live 2026 ERCOT EIA load, battery storage & gas price benchmark
  critic.py            4 deterministic safety gates + Critic verdict
  powerflow.py         pandapower CIGRE MV AC power flow check
  planner.py           Deterministic load-shift, capacity & maintenance planner (q90/q50)
  agents.py            Mistral Large 4 orchestrator, 4 agents, HITL approval & What-If
  tracing.py           Langfuse v5 OpenTelemetry spans, scores, cost & auto-public traces
  api.py               FastAPI backend (/api/twin, /api/whatif, /api/health, /api/eia-live, /approve)
sql/001_schema.sql     Deployed ClickHouse Cloud schema & forecast_errors view
web/                   Zero-build Three.js 3D Texas Twin (index.html) & Renewable view (solar.html)
tests/                 18 deterministic unit & contract tests
docs/                  Proposal, architecture, data notes, work division & demo script
```

## Documentation

- [Project Proposal & Architecture](docs/project-proposal.md)
- [Decision Flow & How to Read a Trace (ZH / EN)](docs/how-it-works.md)
- [Data Notes](docs/data-notes.md)
- [Work Division & Acceptance Testing](docs/work-division-and-acceptance.md)
- [Track Selection Analysis (EN / FR / ZH)](docs/track-analysis.md)
