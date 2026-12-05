# Work Division & Acceptance Testing — StormBreaker x Mistral (EnergyTwin AI)

**Track:** Track 3 — The Plant Room  
**Target Freeze:** 16:00 CET (Buffer before 17:00 hard stop)  
**Guiding Principle:** *Evidence beats polish — every number comes from Timestral + ClickHouse, every unsafe action is blocked by pandapower + Critic, and every run appears in Langfuse.*

---

## 1. Frozen Shared Contracts (Zero-Conflict Boundaries)

Each lane owns a dedicated directory and communicates strictly through these frozen schemas:

- **ClickHouse Database (`energytwin`):**
  - Raw tables (already loaded, 48.87M rows): `ercot_hourly`, `wind_farms_hourly`, `solar_1h`
  - Output tables (already created): `forecasts`, `backtest_runs`, `agent_decisions`
- **Forecast Payload (`ForecastResult`):**
  ```json
  {
    "run_id": "uuid",
    "dataset": "ercot_hourly",
    "series_id": "COAST",
    "model_name": "mistralai/Timestral-209M",
    "horizon_hours": 24,
    "timestamps": ["2021-08-31T01:00:00Z"],
    "q10": [11200.0],
    "q25": [11650.0],
    "q50": [12100.0],
    "q75": [12600.0],
    "q90": [13250.0],
    "backtest": {
      "mae": 245.1,
      "wape": 0.021,
      "baseline_wape": 0.058,
      "improvement_pct": 63.8,
      "coverage_80": 0.84,
      "worst_misses": [{"ts": "...", "actual": 14100.0, "q50": 12900.0, "error_mw": 1200.0}]
    }
  }
  ```
- **Critic Payload (`CriticVerdict`):**
  ```json
  {
    "status": "BLOCKED_FOR_HUMAN",
    "reason": "Line 4 loading reaches 104.2% (>90% limit) under q90 peak load",
    "max_line_loading_pct": 104.2,
    "min_vm_pu": 0.938,
    "max_vm_pu": 1.012,
    "uncertainty_width_pct": 16.9,
    "counter_proposal": {
      "battery_discharge_mw": 18.0,
      "load_shift_pct": 8.0,
      "post_fix_max_loading_pct": 82.4,
      "post_fix_min_vm_pu": 0.968
    }
  }
  ```

---

## 2. Five-Lane Team Work Division & Acceptance Criteria

### Lane 1 — ClickHouse Data & SQL Scale (`src/data/`)
**Rubric Ownership:** Using ClickHouse at Scale (15 pts)

**Deliverables:**
1. Clean IEEE `NaN` rows in `energytwin.ercot_hourly` (`ALTER TABLE ... DELETE WHERE isNaN(load_mw)` or clean view) and verify zero `NaN`s across all 3 raw tables.
2. Create SQL analytical views in ClickHouse:
   - `energytwin.v_ercot_zone_summary` (peak, p95, ramp rates per zone)
   - `energytwin.v_solar_tx_hourly` (Texas-region solar aggregation from `solar_1h`)
   - `energytwin.v_wind_hourly_agg` (aggregate wind output + volatility from `wind_farms_hourly`)
   - `energytwin.v_backtest_leaderboard` (Timestral vs. seasonal naive WAPE/MAE across all zones)
3. Build `src/data/clickhouse_client.py` with parameterized query logging (returns `(rows, sql_text, elapsed_ms)` so every SQL query is traced in Langfuse) and batch writers for `forecasts`, `backtest_runs`, and `agent_decisions`.
4. Add SQL-driven batch forecast script (`src/data/sql_forecast_runner.py`) that pulls multi-series context windows via SQL, invokes Timestral, and writes results back to ClickHouse.

**Acceptance Tests:**
- [ ] `SELECT countIf(isNaN(load_mw)) FROM energytwin.ercot_hourly` returns `0`.
- [ ] `SELECT count() FROM energytwin.solar_1h` returns `45,254,160` and zone/plant aggregation query finishes in `< 1.0s`.
- [ ] `pytest tests/test_clickhouse.py` passes: round-trip insert + select on `forecasts`, `backtest_runs`, and `agent_decisions`, with SQL strings captured for Langfuse.

---

### Lane 2 — Timestral Forecasting & Held-Out Backtest (`src/forecasting/`)
**Rubric Ownership:** Forecast & Prescription Quality (25 pts — forecasting half)

**Deliverables:**
1. Build `src/forecasting/timestral_engine.py`:
   - Supports `mistralai/Timestral-28M` (fast dev, ~0.27s/call) and `mistralai/Timestral-209M` (production).
   - Outputs `q10`, `q25`, `q50`, `q75`, `q90` (non-crossing) for any horizon (default 24h / 168h).
   - Supports multivariate & covariate inputs (e.g., ERCOT load + hour-of-day/day-of-week known covariates).
2. Build `src/forecasting/backtest.py`:
   - Strict held-out backtest on unseen final 168 hours (7 days) across all 8 ERCOT zones + sample wind farms & solar plants.
   - Implements **Seasonal Naive Baseline** (`y_hat[t] = y[t - 168]` / `y[t - 24]`).
   - Computes `MAE`, `MAPE`, `WAPE`, `Pinball Loss (q50, q90)`, `80% Interval Coverage (q10..q90)`, and `% improvement over baseline`.
   - Generates **Honesty About Misses** report: top-3 worst-forecast hours/zones with error magnitude and physical explanation (e.g., sudden weather front / evening ramp).
   - Persists all backtest forecasts and metrics into `energytwin.forecasts` and `energytwin.backtest_runs`.

**Acceptance Tests:**
- [ ] `pytest tests/test_forecasting.py` passes: non-crossing quantiles (`q10 <= q25 <= q50 <= q75 <= q90`), zero NaN outputs, deterministic shapes.
- [ ] Live backtest CLI (`python -m src.forecasting.backtest --dataset ercot --horizon 24`) writes rows for all 8 ERCOT zones into ClickHouse `energytwin.backtest_runs`.
- [ ] Verified evidence: Timestral beats seasonal naive baseline on average WAPE across the 8 ERCOT zones, AND worst-3 misses are explicitly printed & stored.

---

### Lane 3 — Physics Critic (`pandapower`) & Grid Simulation (`src/grid/`)
**Rubric Ownership:** Multi-Agent Design (Critic gate, 25 pts) + Decision & Impact (15 pts)

**Deliverables:**
1. Build `src/grid/simulator.py` using `pandapower` CIGRE MV network (`create_cigre_network_mv(with_der="pv_wind")`):
   - Maps ERCOT zone forecast (`q50` and `q90` normalized peak factor) + solar/wind generation scaling to feeder bus loads and DER outputs.
   - Runs AC power flow (`pp.runpp(net)`) and extracts `max_line_loading_pct`, `overloaded_lines`, `min_vm_pu`, `max_vm_pu`, and `total_losses_mw`.
2. Build `src/grid/critic.py` implementing deterministic safety & uncertainty gates:
   - **Rule 1 (Thermal Overload):** `max_line_loading_pct > 90.0%` → `BLOCKED_FOR_HUMAN`
   - **Rule 2 (Voltage Violation):** `min_vm_pu < 0.95` or `max_vm_pu > 1.05` → `BLOCKED_FOR_HUMAN`
   - **Rule 3 (High Forecast Uncertainty):** `(q90 - q10) / max(q50, 1e-3) > 0.25` → `BLOCKED_FOR_HUMAN`
3. Implement **Counter-Proposal Verification**: when blocked, automatically simulates mitigation levers (battery storage dispatch + demand-response load shifting + maintenance rescheduling) via `pp.runpp` to prove a physically safe alternative exists before handing to the human operator.

**Acceptance Tests:**
- [ ] `pytest tests/test_grid_critic.py` passes all 3 mandatory cases:
  1. Baseline nominal load (`1.0x`) → `status == "APPROVED"`, `max_line_loading_pct < 90%`, voltages within `[0.95, 1.05]`.
  2. Heatwave peak (`q90` spike / `1.45x` load, low wind) → `status == "BLOCKED_FOR_HUMAN"` with real `max_line_loading_pct > 90%` or `min_vm_pu < 0.95`.
  3. Post-mitigation simulation (battery discharge + load shift) → `post_fix_max_loading_pct < 85%` and voltages restored to `[0.95, 1.05]`.
- [ ] Single scenario AC power flow + counter-proposal completes in `< 1.0s`.

---

### Lane 4 — Multi-Agent Orchestrator (Mistral Large 4), Langfuse & FastAPI (`src/agents/`, `src/api/`)
**Rubric Ownership:** Multi-Agent Design (25 pts) + Observability & Evaluation (20 pts)

**Deliverables:**
1. Build `src/agents/orchestrator.py` orchestrated by **`mistral-large-4-0`** with 4 explicit roles and handoffs:
   - `DataAgent`: queries ClickHouse via `src/data/clickhouse_client.py` (historical load, recent anomalies, renewable output).
   - `ForecastAgent`: runs Timestral via `src/forecasting/timestral_engine.py`, retrieves held-out backtest accuracy, writes to `energytwin.forecasts`.
   - `CriticAgent`: invokes `src/grid/critic.py` (pandapower AC power flow + uncertainty check) and **genuinely blocks** risky actions.
   - `DrafterAgent`: drafts operator-ready dispatch/maintenance prescriptions with `q50` vs. `q90` uncertainty ranges and explicit trade-offs (e.g., *"Dispatch 18 MW battery + shift 8% non-critical load in COAST to cover q90 peak of 13,250 MW, vs. 12,100 MW median"*).
2. Build `src/agents/observability.py` using **Langfuse**:
   - Root trace per operator run with nested spans for Orchestrator, DataAgent (including SQL text), ForecastAgent (model size + horizon), CriticAgent (pandapower metrics), and DrafterAgent.
   - Automated scored evaluations posted to Langfuse on every run:
     - `backtest_wape_improvement` (float)
     - `grid_safety_compliance` (0 or 1)
     - `uncertainty_attached` (0 or 1)
   - Tracks and returns exact `langfuse_trace_id`, `langfuse_trace_url`, latency (ms), and estimated USD cost per run.
3. Build FastAPI backend (`src/api/main.py`):
   - `GET /api/health` — verifies ClickHouse, Timestral, Mistral, and Langfuse connectivity.
   - `POST /api/run-scenario` — runs the full multi-agent workflow, persists to `energytwin.agent_decisions`, returns full payload + trace link.
   - `GET /api/backtest` — returns ClickHouse `backtest_runs` + worst-miss analysis.
   - `GET /api/decisions` — lists recent prescriptions from ClickHouse.
   - `POST /api/decisions/{decision_id}/approve` & `/reject` — updates Human-in-the-loop status in ClickHouse and logs human feedback score to Langfuse.

**Acceptance Tests:**
- [ ] `GET /api/health` returns `200 OK` with all 4 services (`clickhouse`, `timestral`, `mistral`, `langfuse`) reporting `"ok"`.
- [ ] `POST /api/run-scenario` with `{"zone": "COAST", "scenario": "heatwave_peak"}` returns `200 OK`, `critic.status == "BLOCKED_FOR_HUMAN"`, non-empty `sql_queries`, `q50`/`q90` values, `langfuse_trace_id`, and `cost_usd > 0`.
- [ ] Verified via Langfuse API (`GET /api/public/traces/{trace_id}`): trace exists, contains nested spans for all 4 agents, and has `>= 1` scored evaluation attached.
- [ ] `POST /api/decisions/{id}/approve` persists `human_status = 'APPROVED'` in ClickHouse and attaches a human-approval score in Langfuse.

---

### Lane 5 — Operator HITL Dashboard, Demo Video & Submission (`frontend/`, `docs/demo-script.md`)
**Rubric Ownership:** Decision & Impact (15 pts UX) + Judging Delivery

**Deliverables:**
1. Build a fast, clean Operator Dashboard (`frontend/`, served by FastAPI or Vite) structured around the **exact 5-step judging demo flow**:
   - **Panel 1 (Trigger):** Zone selector (8 ERCOT zones) + Scenario buttons (`Normal Operations`, `Texas Heatwave Peak`, `Sudden Wind Drop`, `Scheduled Maintenance`).
   - **Panel 2 (Multi-Agent Plan & Handoffs):** Visual timeline of `Orchestrator → Data → Forecast → Critic → Drafter` with status badges and latency per step.
   - **Panel 3 (Forecast, Backtest & SQL):** Interactive chart showing `q10–q90` uncertainty band, `q50` median, actuals, seasonal naive baseline, backtest WAPE table, worst-miss callout, and expandable ClickHouse SQL queries.
   - **Panel 4 (Physics Critic & HITL Gate):** Red/green pandapower gauge (line loading %, bus voltage p.u.), Critic block reason, counter-proposal comparison, and **Approve / Reject** buttons wired to `/api/decisions/{id}/approve|reject`.
   - **Panel 5 (Observability):** Clickable **Open in Langfuse** button for that exact run, displaying run latency, token usage, eval scores, and cost in USD.
2. *(Stretch goal ONLY after 15:00 freeze)*: Lightweight Three.js grid topology view.
3. Prepare `docs/demo-script.md` (3-minute pitch script) and record the short demo video before 16:00.

**Acceptance Tests:**
- [ ] End-to-end live browser click-through (trigger heatwave → inspect SQL & Timestral fan chart → see Critic block → click Approve → open Langfuse trace) completes in `< 90 seconds` with zero browser console errors and zero hardcoded mock numbers.
- [ ] Submission checklist verified before 16:00:
  - Public GitHub repo clean & documented (`https://github.com/sinonchum/StormBreaker-x-Mistral`)
  - Short demo video recorded & exported
  - Langfuse project link accessible for judges

---

## 3. Execution Timeline & Gates (Paris CET)

- **12:30** — Team registered (`StormBreaker`); each lane has module skeleton + unit tests passing.
- **14:00 (Gate 1 — Backend Integration):** ClickHouse + Timestral + pandapower + Mistral Large 4 + Langfuse end-to-end `/api/run-scenario` passing live.
- **15:00 (Gate 2 — Feature Freeze):** Frontend connected to live FastAPI; all acceptance tests green; no new features after 15:00.
- **15:30 (Gate 3 — Media & Polish):** 3-minute demo video recorded; README & Langfuse links verified.
- **16:00 (Target Submit):** Ready to submit (1-hour safety buffer before 17:00 hard stop).
