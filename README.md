# StormBreaker x Mistral — EnergyTwin AI

**Ahead of Time: A Hackathon by Mistral and ClickHouse · Paris, December 5, 2026**
**Track 3 — The Plant Room**

> A week-ahead digital twin of the Texas grid. **Timestral** forecasts hourly load for the 8 ERCOT weather zones, a Critic checks the forecast and the proposed plan (including a **pandapower** AC power flow on a representative feeder), and **Mistral Large 4** orchestrates the agents that draft a maintenance and load-shift plan. A named human approves or rejects it. Nothing is executed.

## Overview

**EnergyTwin AI** turns a probabilistic load forecast into an operating plan that has been checked before a person signs it off.

- **Forecast (Timestral).** The 8 zones are forecast together, 168 hours ahead, as quantiles `q10`–`q90`. Every forecast is stored in ClickHouse with `created_at` and the model name, which carries the size.
- **Held-out backtest.** Sixteen weekly windows (summer and winter 2021) against a seasonal-naive baseline, with metrics computed in SQL. Summer WAPE 5.46% against 7.65% for the baseline, winter 12.53% against 19.59%. The misses are listed below.
- **Agents (Mistral Large 4 orchestrator).**
  - **Data agent:** SQL on ClickHouse for history, each zone's record load and the latest backtest.
  - **Forecast agent:** runs Timestral and stores the result.
  - **Critic:** blocks the plan for a human when the q90 is above a zone's record load, when the forecast range is too wide, when the backtest coverage of a zone is too low, or when the power flow breaks a line-loading or voltage limit.
  - **Drafter:** a plan of load shifts, extra capacity and maintenance windows, each with a q50 and a q90 figure. The numbers come from the forecast, not from the LLM. The Critic re-checks the forecast with the plan applied.
- **3D twin.** One column per zone over a map of Texas, an hour slider, the Critic's reasons, a what-if tool and the approve / reject buttons.
- **Observability (Langfuse).** One trace per run with spans for every agent, SQL query and LLM call, scores, and cost in USD.

**What is and is not running today** is in the status table below. In short: the forecast, backtest, Critic, plan, approval and 3D twin run on real ERCOT data. The Mistral orchestrator and the Langfuse tracing are written but have not completed a run yet. Solar, wind and battery dispatch are not implemented.

### Data

- The pipeline uses **`ercot_hourly`**: hourly load for 8 Texas weather zones, 2004–2021, 1,238,832 rows.
- The team's ClickHouse Cloud database `energytwin` also holds `wind_farms_hourly` (2,380,986 rows, 337 wind farms, 2019–2020), `solar_1h` (45,254,160 rows, 5,166 US solar plants, 2006) and three small EIA tables (`eia_fuel_mix`, `eia_load`, `eia_gas_prices`). The pipeline does not use them yet. Solar and wind describe other places and years than the Texas load, so they are never subtracted from it (see [Data notes](docs/data-notes.md)).
- **One table layout.** The pipeline reads and writes the shared tables exactly as defined in [sql/schema.sql](sql/schema.sql): `ercot_hourly`, `forecasts`, `backtest_runs` and `agent_decisions` (one row per prescribed action). [sql/v1_additions.sql](sql/v1_additions.sql) adds, without touching a shared table, `decision_snapshots` (one row per run: the full decision, the twin snapshot and who approved it), the view `forecast_errors` and an empty `weather_hourly`. This has been run on an embedded local ClickHouse (chDB) only, not yet on the cloud database.

## Status of the code (v1, built during the event)

Everything in `energytwin/`, `src/`, `sql/`, `web/` and `tests/` was written on December 5, 2026.

| Part | State |
|---|---|
| ClickHouse schema: shared `forecasts`, `backtest_runs`, `agent_decisions`, plus `decision_snapshots` and view `forecast_errors` | Working |
| Timestral forecast of the 8 ERCOT zones, forecast jointly, 168 hours ahead, 5 quantiles stored | Working |
| Held-out backtest, metrics computed in SQL against a seasonal-naive baseline | Working, results below |
| Critic: design-peak, forecast-range and backtest checks, plus pandapower AC power flow | Working |
| Planner and Drafter: maintenance windows, load shifts, extra capacity, each with q50 and q90 figures | Working |
| Decision record and human approval (recorded only, nothing is executed) | Working |
| 3D twin and API | Working with real forecasts |
| Contract endpoints: `/api/health`, `/api/run-scenario`, `/api/decisions`, `/approve`, `/reject` | Working; scenarios map to real forecast weeks (2019-08-08 heatwave, 2018-07-16 normal) |
| Mistral Large 4 orchestrator (tool calls) and LLM Drafter | Working, run with `mistral-large-4-0` |
| Langfuse tracing, scores and cost per run | Working, checked by reading the traces and scores back through the Langfuse API |
| Running the pipeline on the ClickHouse Cloud tables | Same table layout as the cloud since this change, **not yet run against the cloud** |
| Weather covariates | Table and code path exist, **no weather loaded yet** |
| Solar and wind forecasts, battery dispatch | **Not implemented** (see Scope and limits) |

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
| Summer: 2021-07-07 to 2021-08-25 | Timestral-28M | calendar | 5.46% | 7.65% | 0.713 | 86.1% |
| Summer: 2021-07-07 to 2021-08-25 | Timestral-28M | none | 5.47% | 7.65% | 0.715 | 85.9% |
| Summer: 2021-07-07 to 2021-08-25 | Timestral-5M | calendar | 5.41% | 7.65% | 0.707 | 89.2% |
| Winter: 2021-01-04 to 2021-02-22 | Timestral-28M | calendar | 12.53% | 19.59% | 0.639 | 77.0% |

Timestral beats the baseline in every zone in both periods. Relative MAE per zone ranges from 0.60 to 0.91
in summer and from 0.48 to 0.77 in winter.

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
  per step: `q10, q25, q50, q75, q90`, with `created_at` and the model name (which carries the size).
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
  `decision_snapshots` and updates `human_status` in `agent_decisions`. Nothing is sent anywhere else.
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
sql/schema.sql          shared tables (cloud and local)
sql/v1_additions.sql    decision_snapshots, forecast_errors view, weather_hourly
web/             3D twin (Three.js, no build step)
tests/           deterministic parts, no network needed
```

## Documentation

- [Project Proposal & Architecture](docs/project-proposal.md)
- [Work Division & Acceptance Testing](docs/work-division-and-acceptance.md)
- [Data notes](docs/data-notes.md)
- [Track Selection Analysis (EN / FR / ZH)](docs/track-analysis.md)
