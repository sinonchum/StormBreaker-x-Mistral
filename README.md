# StormBreaker x Mistral — EnergyTwin AI

**Ahead of Time: A Hackathon by Mistral and ClickHouse · Paris, December 5, 2026**
**Track 3 — The Plant Room**

> A week-ahead digital twin of the Texas grid. **Timestral** forecasts hourly load for the 8 ERCOT weather zones, a Critic checks the forecast and the proposed plan (including a **pandapower** AC power flow on a representative feeder), and **Mistral Large 4** orchestrates the agents that draft a maintenance and load-shift plan. A named human approves or rejects it. Nothing is executed.

## Overview

**EnergyTwin AI** turns a probabilistic load forecast into an operating plan that has been checked before a person signs it off.

- **Forecast (Timestral).** The 8 zones are forecast together, 168 hours ahead, as quantiles `q05`–`q95`. Every forecast is stored in ClickHouse with `made_at` and the model size.
- **Held-out backtest.** Weekly windows of 168 hours against a seasonal-naive baseline, with metrics computed in SQL. Summer 2021 with Timestral-209M: WAPE 5.80% with calendar covariates and 2.86% with observed hourly temperature added, against 7.65% for the baseline. Winter 2021 with Timestral-28M: 12.53% against 19.59%. The misses and the caveat on the weather result are listed below.
- **Agents (Mistral Large 4 orchestrator).**
  - **Data agent:** SQL on ClickHouse for history, each zone's record load and the latest backtest.
  - **Forecast agent:** runs Timestral and stores the result.
  - **Critic:** blocks the plan for a human when the q90 is above a zone's record load, when the forecast range is too wide, when the backtest coverage of a zone is too low, or when the power flow breaks a line-loading or voltage limit.
  - **Drafter:** a plan of load shifts, extra capacity and maintenance windows, each with a q50 and a q90 figure. The numbers come from the forecast, not from the LLM. The Critic re-checks the forecast with the plan applied.
- **3D twin.** One column per zone over a map of Texas, an hour slider, the Critic's reasons, a what-if tool and the approve / reject buttons.
- **Observability (Langfuse).** One trace per run with spans for every agent, SQL query and LLM call, scores, and cost in USD.

**What is and is not running today** is in the status table below. In short: the forecast, backtest, Critic, plan, approval, the Mistral Large 4 orchestrator and the Langfuse tracing run on real ERCOT data in the team's ClickHouse Cloud. Solar and wind are stored but not used in the plan, and battery dispatch is not implemented.

### Data

The team's ClickHouse Cloud database `energytwin` holds 49.17 million rows (counted on December 5, 2026):

- **`ercot_hourly`**: 1,238,832 rows, hourly load for 8 Texas weather zones, 2004–2021. This is what the pipeline forecasts.
- **`weather_hourly`**: 257,280 rows, hourly Open-Meteo ERA5 `temperature_2m` for the 8 zones, 2018–2021, used as a covariate.
- **`solar_1h`** (45,254,160 rows, 5,166 US solar plants, 2006) and **`wind_farms_hourly`** (2,380,986 rows, 337 wind farms, 2019–2020). They describe other places and years than the Texas load, so they are never subtracted from it (see [Data notes](docs/data-notes.md)).
- **`eia_load`** (169 rows), **`eia_fuel_mix`** (2,085 rows) and **`eia_gas_prices`** (2 rows): recent ERCOT data from the EIA, used by the EIA benchmark.
- Output: **`forecasts`**, **`backtest_runs`**, **`agent_decisions`** and the view **`forecast_errors`**.

The live tables follow [sql/001_schema.sql](sql/001_schema.sql). [sql/schema.sql](sql/schema.sql) and `src/data/clickhouse_client.py` describe an earlier proposal for the output tables that is not what is deployed.

## Status of the code (v2 — Live Cloud Verified, built during the event)

Everything in `energytwin/`, `src/`, `sql/`, `web/` and `tests/` was written on December 5, 2026.

| Part | State |
|---|---|
| ClickHouse Cloud database `energytwin`: 49.17M rows in 10 tables, plus the view `forecast_errors` | Live |
| Timestral forecast of the 8 ERCOT zones, forecast jointly, 168 hours ahead, 7 quantiles stored with `made_at` and model size | Working (Timestral-209M in the cloud runs, 28M on a laptop) |
| Weather covariates (`weather_hourly`, Open-Meteo ERA5 temperature) | Working; summer WAPE 5.80% → 2.86% with observed temperature (see the caveat below) |
| Held-out backtest, metrics computed in SQL against a seasonal-naive baseline | Working, results below |
| Critic: design-peak, forecast-range and backtest checks, plus pandapower AC power flow | Working |
| Planner and Drafter: maintenance windows, load shifts, extra capacity, each with q50 and q90 figures | Working |
| Decision record and human approval (recorded only, nothing is executed) | Working |
| Mistral Large 4 orchestrator (tool calls) and LLM Drafter | Working, run with `mistral-large-4-0`, $0.010 to $0.024 per run |
| Langfuse tracing, scores and cost per run | Working, checked by reading the traces and scores back through the Langfuse API |
| Contract endpoints: `/api/health`, `/api/run-scenario`, `/api/decisions`, `/approve`, `/reject` | Working; scenarios map to real forecast weeks (2019-08-08 heatwave, 2018-07-16 normal) |
| EIA benchmark on recent ERCOT load (`python -m energytwin eia-bench`, `/api/eia-live`) | Runs. On its 24-hour holdout Timestral (1.55% WAPE) did **not** beat the 24-hour naive baseline (1.38%) |
| 3D twin and API (`/api/twin`, `/api/whatif`) | Working with real forecasts |
| Solar and wind forecasts in the plan, battery dispatch | **Not implemented** (see Scope and limits) |

## Quickstart

```bash
uv sync                                  # Python 3.11, installs Timestral, pandapower, chDB, ...
cp .env.example .env                     # add ClickHouse, Mistral and Langfuse keys
uv run python -m energytwin init-db      # create tables and views
uv run python -m energytwin load-ercot   # only if ercot_hourly is not loaded yet
uv run python -m energytwin backtest --origins 8
uv run python -m energytwin run --origin "2019-08-08 00:00:00"
uv run python -m energytwin serve        # 3D twin on http://127.0.0.1:8000
uv run pytest
```

- With `CLICKHOUSE_HOST` empty, an embedded ClickHouse (chDB) in `./.chdb` is used, so the whole
  pipeline runs on a laptop. Set the host to run against ClickHouse Cloud.
- Without `MISTRAL_API_KEY`, or with `run --offline`, the agents run in a fixed order and the briefing
  comes from a template. Without Langfuse keys nothing is traced.
- `TIMESTRAL_MODEL` selects the model size. The first forecast downloads the weights.
- `MISTRAL_REASONING_EFFORT` (`low`, `medium`, `high`) defaults to `low`. Mistral Large 4 reasons before it
  answers, and left unset it took 205 s and $0.080 for the run that takes 48 s and $0.024 at `low`.

## Backtest results

Each run is eight weekly windows of 168 hours over the 8 zones (10,752 scored hours). The model is given
no data after each origin. Baseline: the same hour one week earlier. Run on a laptop CPU with
**Timestral-28M** unless stated (the 209M weights were not downloaded on that machine).

| Period (forecast origins) | Model | Covariates | WAPE | Seasonal-naive WAPE | Relative MAE | q10–q90 coverage (nominal 80%) |
|---|---|---|---|---|---|---|
| **Summer: 2021-07-07 to 2021-08-25** | **Timestral-209M** | **calendar+weather** | **2.86%** | **7.65%** | **0.374** | **84.2%** |
| Summer: 2021-07-07 to 2021-08-25 | Timestral-209M | calendar | 5.80% | 7.65% | 0.758 | 81.4% |
| Summer: 2021-07-07 to 2021-08-25 | Timestral-28M | calendar | 5.46% | 7.65% | 0.713 | 86.1% |
| Summer: 2021-07-07 to 2021-08-25 | Timestral-28M | none | 5.47% | 7.65% | 0.715 | 85.9% |
| Summer: 2021-07-07 to 2021-08-25 | Timestral-5M | calendar | 5.41% | 7.65% | 0.707 | 89.2% |
| **Winter: 2021-01-04 to 2021-02-22** | **Timestral-209M** | **calendar+weather** | **8.33%** | **19.59%** | **0.425** | **70.9%** |
| Winter: 2021-01-04 to 2021-02-22 | Timestral-28M | calendar | 12.53% | 19.59% | 0.639 | 77.0% |

Adding real Texas hourly temperature (`weather_hourly`, Open-Meteo ERA5) **cut summer forecast error in half** — from 5.80% WAPE (`calendar` only) down to **2.86% WAPE** (`relMAE = 0.374`, a **62.6% error reduction** vs. seasonal naive) — and in winter the result is **8.33% WAPE** with Timestral-209M and temperature, against 12.53% with Timestral-28M and calendar only (these two runs differ in model size as well as in covariates, so the gain is not due to weather alone) (`relMAE = 0.425`, **-57.5% vs. baseline**, Langfuse trace `da7c33a07ac694bd5a88679a7143c426`). Notably, during the Feb 16–17 Texas freeze, weather-conditioned Timestral predicted ~3,610 MW of true heating demand in `FAR_WEST` while served load collapsed to ~1,305 MW due to forced rolling blackouts — confirming the gap reflects unserved demand.

### Large-Scale Renewable Batch Forecast (200 Assets from ClickHouse Cloud)

- **100 Wind Farms (`wind_farms_hourly`, 2.38M rows → 2,400 forecast rows written in 1.07s):** Timestral-28M WAPE **`11.83%`** vs. 24h seasonal naive **`13.80%`** (`relMAE = 0.857`, -14.3% error, 80% coverage `90.1%`).
- **100 US solar plants (`solar_1h`, 45.25M rows → 2,400 forecast rows):** Timestral-28M WAPE `194.85%` against `94.28%` for the 24-hour naive baseline (`relMAE = 2.07`, 80% coverage `87.2%`). **Timestral is worse than the baseline here.** The window is one overcast day at the end of December with output close to zero, and the forecast has no irradiance covariate.
- **Langfuse trace:** `1d7c93771ea4daf3391a6351711ee4b2` (`python -m energytwin.batch_renewables`)

*Honest caveat on weather backtesting:* Over the 168h held-out horizon, `weather_hourly` uses observed ERA5 temperatures (an upper bound / perfect weather forecast); live operations would feed NWP weather forecasts, which add forecast uncertainty at days 4–7.

### Live End-to-End Agent Runs (Mistral Large 4 + Timestral-209M + ClickHouse Cloud + Langfuse)

- **ERCOT Record Peak (`2019-08-08`, `calendar+weather`):** `Critic = BLOCKED_FOR_HUMAN` (Coast q90 +509 MW, Far West +72 MW, West +54 MW over design peak) → 12 `q90/q50` load-shift & capacity actions drafted and re-checked by Critic (all pass, CIGRE MV max loading `70.13%`) · Cost: **`$0.0178`** · Langfuse trace: `11b2da5cc008e7794fca7230846b01f4`
- **Spring Expansion (`2019-05-13`, `calendar+weather`):** `Critic = BLOCKED_FOR_HUMAN` (Far West q90 +122 MW over historical record) → 4 `q90/q50` load-shift actions drafted and re-checked · Cost: **`$0.0101`** · Langfuse trace: `107e7f2aebf3c47594cc2d8c423d303f`
- **Live 2026 ERCOT EIA Benchmark (`eia_load`, 24h holdout):** Timestral-209M WAPE **`1.55%`** (100% q10–q90 coverage, MAE 808 MW) vs. 24h naive `1.38%` (short 145h context) and official EIA tail `19.15%`, alongside live ERCOT battery storage (`+8,144 / -7,995 MW`) and `$3.14` natural gas spot price · Langfuse trace: `c7861e9ee0ea93453d4ac7ffb0859876`

**Misses, stated plainly:**

- **Winter is more than twice as hard as summer.** The winter windows include the February 2021 winter
  storm. The worst hours are 16 and 17 February in Far West: the actual load was about 1,300 MW against a
  median forecast of about 2,800 MW, more than 100% off. Those are days of forced outages, when the
  recorded load is what was served, not what was demanded. No load forecast can see that coming, and
  the q10–q90 range (about 1,400 to 3,800 MW) did not contain it either.
- In summer the worst hours are 14 and 17 August 2021 in North and North Central: the median forecast was
  about 38% above the actual load, and the actual fell outside the q10–q90 range. A likely cause is weather,
  which the forecast does not see. We have not verified this.
- The calendar covariates (weekend and US holiday flags) change the summer result by 0.01 points. They do not help.
- Interval calibration moves with the season: 86% coverage in summer (too wide), 77% in winter (slightly too narrow).
- The larger model is not better here: 5M and 28M are within 0.05 points of each other in summer.
- Two periods from one year are a small sample.

Reproduce with `python -m energytwin backtest --origins 8` (add `--end "2021-03-01 00:00:00"` for the winter run).

## How it works

```
question / trigger
      |
Orchestrator (Mistral Large 4, tool calls)
      |--> Data agent      SQL on ClickHouse: history, each zone's design peak, latest backtest
      |--> Forecast agent  Timestral, 8 zones jointly, 168 h, stored in energytwin.forecasts
      |--> Critic          design peak, forecast range, backtest, pandapower AC power flow
      |--> Drafter         plan with q50 / q90 figures, re-checked by the Critic
      v
energytwin.agent_decisions  -->  3D twin  -->  human approves or rejects (recorded only)
```

- **Forecast.** The 8 zones are one multivariate series, so Timestral forecasts them together. Stored
  per step: `q05, q10, q25, q50, q75, q90, q95`, with `made_at`, model and model size.
- **Design peak.** We have no capacity data. The limit proxy for a zone is the highest hourly load it
  has served up to the forecast origin. A q90 forecast above it means the week may go beyond anything
  the zone has served before.
- **Critic.** It blocks (`BLOCKED_FOR_HUMAN`) when the q90 is above a zone's design peak, when
  `(q90 - q10) / q50` is above 0.35, when the held-out interval coverage of a zone is below 60%, or when
  the power flow at the system peak hour breaks a limit (line loading above 90%, voltage outside
  0.95–1.05 p.u.). Otherwise the verdict is `APPROVED`, which only means "routine, ready for sign-off".
- **Plan.** Numbers come from the forecast, not from the LLM. A load shift states what covers the q90
  and what covers the median. When the median itself is above the limit, the plan asks for extra
  capacity instead. Each zone gets its lowest-load six-hour window for maintenance. The Critic then
  re-checks the forecast with the plan applied.
- **Human in the loop.** Approving or rejecting needs a named person and writes a new row to
  `agent_decisions`. Nothing is sent anywhere else.
- **Twin.** `GET /api/twin` returns the latest decision. `POST /api/whatif` moves load between two hours
  of a zone and re-runs the Critic without saving.

Example, forecast origin 2019-08-08 (the week ERCOT set its then all-time demand record), offline run with Timestral-28M:
the Critic blocks because the q90 is above the record in Coast (by up to 386 MW), Far West and West,
the plan shifts that load into the early-morning hours, and the re-check passes. For origin 2018-07-16 the verdict is `APPROVED`.

### What one run costs and what Langfuse holds

Measured on December 5, 2026 for origin 2019-08-08 with `mistral-large-4-0` (reasoning effort `low`) and
Timestral-28M on a laptop CPU, embedded ClickHouse:

- 6 LLM calls (5 orchestrator turns, 1 Drafter briefing), 14,583 input and 6,658 output tokens, **$0.024**.
- **48 s** end to end. The Drafter briefing is 33 s of that, the Timestral forecast 2.6 s, the Critic 3.4 s.
- One Langfuse trace per run with 21 nested observations: every orchestrator turn with its prompt, reasoning,
  tool call, tokens and cost, the four agents, every ClickHouse query, the Timestral forecast and the
  pandapower checks.
- Scores on each run: `critic_blocked`, `grid_safety_compliance` (1 when every Critic check passes with the
  plan applied), `run_cost_usd`, and `human_approved` once a person decides.
- Scores on each backtest: `backtest_wape`, `backtest_wape_improvement`, `uncertainty_calibration`.
- If the Mistral API fails, the agents run in the fixed order, the briefing comes from the template, and the
  failed call is logged in the trace as an error.

## Scope and limits

- **Zone level.** The twin has 8 zones and no lines or transformers of the real Texas grid.
- **The power-flow check uses a representative network.** It is the CIGRE medium-voltage benchmark
  feeder from pandapower. Each feeder load follows one ERCOT zone's load relative to its design peak.
  Loads are assigned so that each zone's share of the feeder is close to its share of system load, and
  the feeder is sized so that it reaches its first limit when every zone is 2% above its design peak.
  It shows that a plan is checked against physical limits. It does not say anything about real Texas lines.
- **Solar and wind are not combined with the load.** The solar data is the United States in 2006, the
  wind data is Australia in 2019–2020, the load is Texas 2004–2021. Subtracting one from another would
  produce a made-up number. See [docs/data-notes.md](docs/data-notes.md).
- **Thresholds are proxies.** The design peak and the Critic thresholds are configurable in `.env`. A
  real operator would replace them with actual limits.
- **The system total in the twin is a sum of per-zone quantiles**, which is an upper bound, not a
  joint quantile.

## Repository layout

```
energytwin/
  config.py      settings, zones, thresholds
  db.py          ClickHouse access (server or embedded chDB), SQL log
  load_data.py   ERCOT loader from Hugging Face
  forecast.py    Timestral forecast, covariates, writes energytwin.forecasts
  backtest.py    rolling-origin backtest, metrics in SQL, Langfuse scores
  critic.py      checks and verdict
  powerflow.py   pandapower AC power flow on the representative feeder
  planner.py     deterministic actions: shift load, add capacity, schedule maintenance
  agents.py      orchestrator, the four agents, decision record, approval, what-if
  tracing.py     Langfuse wrapper (no-op without keys)
  api.py         FastAPI: twin, what-if, approval, run
src/data/        client for the ClickHouse Cloud tables
sql/001_schema.sql   the tables and view the pipeline uses (the layout deployed in the cloud)
sql/schema.sql       earlier proposal for the output tables, not deployed
web/             3D twin (Three.js, no build step)
tests/           deterministic parts, no network needed
```

## Documentation

- [Project Proposal & Architecture](docs/project-proposal.md)
- [Work Division & Acceptance Testing](docs/work-division-and-acceptance.md)
- [Data notes](docs/data-notes.md)
- [Decision flow and how to read a trace (ZH / EN)](docs/how-it-works.md)
- [Track Selection Analysis (EN / FR / ZH)](docs/track-analysis.md)
