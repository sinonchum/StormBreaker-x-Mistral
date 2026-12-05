# 3-Minute Demo & Pitch Script — StormBreaker x Mistral (EnergyTwin AI)

**Track 3 — The Plant Room · Ahead of Time Hackathon (Paris, Dec 5, 2026)**  
**Target Duration:** 2:55–3:00 (leaves 2 min for Q&A in the 5-minute Round 1 judging slot)

---

## Pre-Recording Setup (Have These 3 Tabs Ready)

1. **Tab 1:** EnergyTwin 3D Twin — `http://127.0.0.1:8000` (loaded with live `2019-08-08` ERCOT peak decision)
2. **Tab 2:** Live Langfuse Trace — `https://cloud.langfuse.com/project/cmxaafvbf02vwad0entni0zut/traces/11b2da5cc008e7794fca7230846b01f4`
3. **Tab 3:** ClickHouse Cloud (`energytwin` database — 49.17M+ rows, `backtest_runs` & `forecast_errors` view)

---

## Timed Script (Aligned to the 5 Official Judging Beats)

### [0:00–0:25] Beat 1 — The Problem & Live Trigger
**On Screen:** Tab 1 (`http://127.0.0.1:8000`), 3D Texas 8-zone digital twin showing ERCOT week of `2019-08-08`.

> "Grid operators don't need another dashboard that tells them an overload *already* happened — they need an agent that sees trouble a week ahead and proves a fix is physically safe before anyone acts.
>
> We're **Team StormBreaker**, and this is **EnergyTwin AI** for Track 3. On screen is our live digital twin of the 8 Texas ERCOT weather zones, backed by **49 million rows** in ClickHouse Cloud — ERCOT load, 5,166 US solar plants, 337 wind farms, live 2026 EIA telemetry, and 257,000 rows of hourly Texas temperatures.
>
> Let's trigger our planning desk on **August 8, 2019** — the week Texas hit its all-time summer demand record."

---

### [0:25–0:55] Beat 2 — Multi-Agent Orchestrator Plan (`Mistral Large 4`)
**On Screen:** Highlight the Agent Steps / Plan panel on Tab 1 (`Data → Forecast → Critic → Drafter`).

> "**Mistral Large 4** orchestrates four specialized agents via tool calls — and critically, **the LLM never invents a single MW number**:
> 1. **Data Agent** runs SQL on ClickHouse to pull each zone's history, design peak, and latest backtest accuracy.
> 2. **Forecast Agent** calls **Timestral-209M** jointly across all 8 zones for 168 hours ahead — storing all 7 quantiles (`q05` to `q95`), timestamp, and model size straight back into ClickHouse.
> 3. **Critic Agent** checks four hard gates: design-peak breaches, interval width, backtest coverage, and a **pandapower AC power-flow** check on a CIGRE MV feeder.
> 4. **Drafter Agent** builds a deterministic operating plan — load shifts, extra capacity, and maintenance windows — and hands it back to the **Critic to re-check**."

---

### [0:55–1:40] Beat 3 — ClickHouse SQL & Timestral Backtest (Plus Honesty About Misses)
**On Screen:** Show the Forecast Fan Chart (`q10–q90` + `q50`) & Backtest panel (or flash Tab 3 `backtest_runs` SQL table).

> "Every number here is proven with a rolling-origin held-out backtest computed right inside ClickHouse SQL via our `forecast_errors` view — eight unseen weekly windows, 10,752 scored hours per season, benchmarked against a 1-week seasonal naive baseline:
>
> - With calendar covariates alone, **Timestral-209M** achieves **5.80% WAPE** vs **7.65%** seasonal naive — and notice our first honest finding: calendar flags barely helped, and August heatwaves still caused 38% misses in North Texas.
> - So we loaded **257,000 rows of hourly Texas temperatures** into ClickHouse `weather_hourly` and re-ran Timestral-209M with `calendar+weather`. **Summer WAPE dropped in half — to 2.86%** (`relMAE = 0.374`, 84.2% q10–q90 coverage).
> - In Winter 2021 — including the historic February Texas freeze — weather-conditioned Timestral-209M cut WAPE from **19.59%** naive down to **8.33%**. And we're transparent about the misses: on February 16–17, Timestral predicted 3,610 MW of true heating demand in Far West while served load collapsed to 1,305 MW due to forced blackouts — unserved demand no load meter records. We also note our weather backtest uses observed ERA5 temperatures as an upper bound; live ops would feed NWP forecasts.
> - For ClickHouse scale, we also batch-forecasted **200 renewable assets** — 100 solar plants and 100 wind farms — writing 4,800 quantile rows back to ClickHouse in 2.25 seconds, beating naive on wind by 14.3%."

---

### [1:40–2:25] Beat 4 — Critic Block, Prescription with Ranges, What-If & Human-in-the-Loop
**On Screen:** Back on Tab 1: point to `BLOCKED_FOR_HUMAN`, click `COAST`, run a quick What-If shift, then enter your name and click **Approve**.

> "Now look at the decision. The Critic **genuinely blocks** — verdict: **`BLOCKED_FOR_HUMAN`** — because `q90` breaches the historical design peak in **Coast by up to 509 MW**, **Far West by 72 MW**, and **West by 54 MW**.
>
> Every single prescribed action carries **both `q90` and median figures** — for example:
> - *Shift 509 MW in Coast on Monday 15:00–18:00 to 03:00–06:00 to cover the `q90` peak — vs. 0 MW needed at the median.*
> - *Add 72.5 MW of extra capacity in Far West (4.3 MW at the median) where even the median crosses the limit.*
> - And schedule 6-hour maintenance windows overnight at 03:00–09:00 where `q90` headroom stays above 16%.
>
> After the Drafter applies this plan, **pandapower** re-runs AC power flow — max line loading holds safely at **70.13%** with zero voltage violations. Operators can also test a live **What-If** load shift right here in the 3D twin and see the Critic re-evaluate in real time. Nothing touches the grid unsupervised — an operator signs off by name, appending an immutable audit row to ClickHouse."

---

### [2:25–2:55] Beat 5 — Full Langfuse Observability, Eval Scores & Cost
**On Screen:** Switch to Tab 2 (Live Langfuse Trace `11b2da5cc008e7794fca7230846b01f4`), expand the trace tree and point to Scores & Cost.

> "Finally, every single run shows up in **Langfuse**. Here is the exact trace for this August 8 run: **21 nested spans** covering Mistral Large 4's tool-calling turns, every ClickHouse SQL query, the Timestral-209M forecast, both pandapower AC power-flow checks, and the Drafter.
>
> Right alongside the trace are our automated **numeric evaluation scores** — `critic_blocked = 1`, `grid_safety_compliance = 1`, plus backtest WAPE & coverage — and the exact cost: **$0.0178 for the entire multi-agent planning run**.
>
> Probabilistic forecasts from **Timestral**, 49 million rows in **ClickHouse**, physics-checked orchestration by **Mistral Large 4**, and full auditability in **Langfuse**. Thank you — happy to take questions!"

---

## Rapid-Fire Judge Q&A Cheat Sheet

- **Q: Is the weather backtest leaking future weather?**  
  *A:* "We state this explicitly in the README: over the 168h held-out horizon we used ERA5 observed temperatures as a clean upper bound to prove weather covariates cut summer WAPE from 5.80% to 2.86%. In production, the exact same `weather_hourly` table ingests 7-day NWP weather forecasts."
- **Q: Is pandapower running on the real Texas transmission grid?**  
  *A:* "No — we state transparently it's a representative CIGRE medium-voltage feeder scaled to each ERCOT zone's load share relative to its design peak. It proves the Critic enforces real AC power-flow thermal and voltage constraints before any plan passes; a utility simply swaps in their own PSS/E or MATPOWER grid model."
- **Q: Why did solar batch WAPE look high on Dec 31?**  
  *A:* "Dec 31 winter overcast had near-zero solar output (tiny WAPE denominator) and no solar irradiance covariate — that's why we log `cov80 = 87.2%` and call out the miss transparently rather than cherry-picking a sunny day."
