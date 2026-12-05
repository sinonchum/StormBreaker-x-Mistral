"""The multi-agent run: Orchestrator -> Data agent -> Forecast agent -> Critic -> Drafter.

Mistral Large 4 orchestrates through tool calls: it decides which agent takes the next step and
writes the final prescription. The agents themselves are deterministic where numbers are involved:
SQL for the data, Timestral for the forecast, rules and an AC power flow for the Critic. The LLM
never produces a number of its own; it words what the agents computed.

Without a MISTRAL_API_KEY (or with `offline=True`) the same agents run in a fixed order and the
briefing comes from a template, so the pipeline can be tested end to end without network access.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from . import critic as critic_mod
from . import planner, tracing
from .backtest import latest_backtest
from .config import ZONES, Settings
from .db import Database, fmt_ts
from .forecast import forecast_zones

log = logging.getLogger("energytwin.agents")

MAX_ORCHESTRATOR_TURNS = 8

ORCHESTRATOR_SYSTEM = """You are the orchestrator of EnergyTwin AI, a week-ahead planning desk for the Texas (ERCOT) grid.
You do not compute anything yourself. You delegate to four agents, exposed as tools, and then decide:
  1. data_agent      pulls history, design peaks and backtest results from ClickHouse with SQL
  2. forecast_agent  runs the Timestral forecast for the next 168 hours and stores it in ClickHouse
  3. critic_agent    checks the forecast against limits (design peak, forecast range, backtest, AC power flow)
  4. drafter_agent   drafts the operating plan (maintenance, load shifts, extra capacity) and has the Critic re-check it
Call each agent once, in that order, one tool call per turn. Then write the final prescription for the operator:
  - start with the Critic verdict and whether a human must review before anything proceeds
  - list the actions that need a decision, each with its zone, time window and BOTH figures (what covers the q90, what covers the median)
  - state the main uncertainty honestly (interval width, backtest error, the fact that the power-flow check uses a representative feeder)
  - use only numbers returned by the agents, never invent or round differently
  - plain text, at most 180 words, no markdown tables
Nothing is executed without human approval; say so in the last sentence."""

DRAFTER_SYSTEM = """You are the Drafter agent of EnergyTwin AI. Turn the structured plan you receive into a short briefing a
grid operator can sign off on. Rules: use only the numbers given; keep every MW figure with its q50 / q90 meaning;
name the zone and time window of each action; put actions that need a decision first, maintenance windows last
(summarise them in one or two sentences); mention what the Critic flagged and whether the plan resolves it;
plain text, at most 170 words, no markdown tables."""

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "data_agent",
            "description": "Query ClickHouse for the latest history, each zone's design peak and the most recent backtest results.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "forecast_agent",
            "description": "Run the Timestral forecast for all zones for the next week and store it in ClickHouse.",
            "parameters": {
                "type": "object",
                "properties": {
                    "covariates": {
                        "type": "string",
                        "enum": ["none", "calendar", "calendar+weather"],
                        "description": "Known-future inputs. 'calendar' = weekend and holiday flags. Use 'calendar' unless told otherwise.",
                    }
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "critic_agent",
            "description": "Check the stored forecast against limits. Returns a verdict and the reasons.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "drafter_agent",
            "description": "Draft the operating plan from the forecast and the Critic's findings, and re-check it with the Critic.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
]


@dataclass
class RunState:
    question: str
    origin: dt.datetime
    run_id: str
    decision_id: str
    covariates: str = "calendar"
    steps: list[dict] = field(default_factory=list)
    design: dict[str, dict] = field(default_factory=dict)
    backtest: dict[str, dict] = field(default_factory=dict)
    last_week: dict[str, dict] = field(default_factory=dict)
    frames: planner.Frames = field(default_factory=dict)
    base_critic: dict | None = None
    actions: list[dict] = field(default_factory=list)
    critic: dict | None = None
    summary: str = ""
    final_text: str = ""
    llm_error: str = ""  # set when the Mistral orchestrator failed and the fixed-order path finished the run
    usage: dict = field(default_factory=lambda: {"input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "llm_calls": 0})

    def done(self, agent: str) -> bool:
        return any(step["agent"] == agent for step in self.steps)


# ------------------------------------------------------------------------------------------------
# LLM helper
# ------------------------------------------------------------------------------------------------
_mistral_client: Any = None


def _mistral(s: Settings) -> Any:
    global _mistral_client
    if _mistral_client is None:
        from mistralai.client import Mistral

        _mistral_client = Mistral(api_key=s.mistral_api_key)
    return _mistral_client


def llm_chat(s: Settings, state: RunState, name: str, model: str, messages: list[dict], tools: list[dict] | None = None) -> Any:
    """One Mistral chat completion, traced as a Langfuse generation with tokens and cost."""
    params: dict[str, Any] = {"temperature": 0.2}
    if s.reasoning_effort:
        params["reasoning_effort"] = s.reasoning_effort
    with tracing.span(name, as_type="generation", model=model, input=messages, model_parameters=dict(params)) as gen:
        kwargs: dict[str, Any] = {"model": model, "messages": messages, **params}
        if tools:
            kwargs.update(tools=tools, tool_choice="auto", parallel_tool_calls=False)
        try:
            response = _mistral(s).chat.complete(**kwargs)
        except Exception as exc:
            if "reasoning_effort" not in kwargs or "reasoning_effort" not in str(exc):
                raise
            # A model without adjustable reasoning rejects the parameter: call it again without.
            kwargs.pop("reasoning_effort")
            response = _mistral(s).chat.complete(**kwargs)
        message = response.choices[0].message
        tokens_in = int(getattr(response.usage, "prompt_tokens", 0) or 0)
        tokens_out = int(getattr(response.usage, "completion_tokens", 0) or 0)
        cost_in = tokens_in * s.price_in_per_m / 1e6
        cost_out = tokens_out * s.price_out_per_m / 1e6
        state.usage["input_tokens"] += tokens_in
        state.usage["output_tokens"] += tokens_out
        state.usage["cost_usd"] += cost_in + cost_out
        state.usage["llm_calls"] += 1
        tool_calls = [
            {"name": call.function.name, "arguments": call.function.arguments} for call in (message.tool_calls or [])
        ]
        gen.update(
            output={"content": _text(message.content), "reasoning": _reasoning(message.content), "tool_calls": tool_calls},
            usage_details={"input_tokens": tokens_in, "output_tokens": tokens_out},
            cost_details={"input": cost_in, "output": cost_out, "total": cost_in + cost_out},
        )
    return message


def _text(content: Any) -> str:
    """Mistral message content is a string or a list of chunks."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content.strip()
    parts = []
    for chunk in content:
        text = getattr(chunk, "text", None) or (chunk.get("text") if isinstance(chunk, dict) else None)
        if text:
            parts.append(text)
    return "".join(parts).strip()


def _reasoning(content: Any) -> str:
    """The model's reasoning, which a reasoning model returns as separate chunks before the answer."""
    if content is None or isinstance(content, str):
        return ""
    parts = []
    for chunk in content:
        thinking = getattr(chunk, "thinking", None) or (chunk.get("thinking") if isinstance(chunk, dict) else None)
        if isinstance(thinking, str):
            parts.append(thinking)
        else:
            parts.extend(_text([piece]) for piece in thinking or [])
    return "".join(parts).strip()


# ------------------------------------------------------------------------------------------------
# The four agents
# ------------------------------------------------------------------------------------------------
def data_agent(state: RunState, db: Database, s: Settings) -> dict:
    with tracing.span("agent.data", as_type="agent", input={"origin": fmt_ts(state.origin)}) as sp:
        origin = fmt_ts(state.origin)
        t = db.t(s.ercot_table)
        window = (
            f"{s.col_ts} > toDateTime('{origin}', 'UTC') - INTERVAL {s.design_window_days} DAY" if s.design_window_days > 0 else "1"
        )
        rows = db.query(
            f"""
            SELECT
                {s.col_id} AS id,
                quantileExactIf({s.design_peak_quantile})({s.col_value}, {window}) AS design_peak_mw,
                max({s.col_value}) AS hist_max_mw,
                avgIf({s.col_value}, {s.col_ts} > toDateTime('{origin}', 'UTC') - INTERVAL 7 DAY) AS last_week_mean_mw,
                maxIf({s.col_value}, {s.col_ts} > toDateTime('{origin}', 'UTC') - INTERVAL 7 DAY) AS last_week_peak_mw,
                count() AS hours
            FROM {t}
            WHERE {s.col_ts} <= '{origin}' AND isFinite({s.col_value})
            GROUP BY id
            ORDER BY id
            """,
            label="zone_stats",
        )
        if not rows:
            raise RuntimeError(f"No data in {t} at or before {origin}")
        state.design = {r["id"]: {"design_peak_mw": float(r["design_peak_mw"]), "hist_max_mw": float(r["hist_max_mw"])} for r in rows}
        state.last_week = {
            r["id"]: {"mean_mw": round(float(r["last_week_mean_mw"]), 1), "peak_mw": round(float(r["last_week_peak_mw"]), 1)} for r in rows
        }
        state.backtest = latest_backtest(db, s)
        overall = state.backtest.get("ALL")
        result = {
            "origin": origin,
            "zones": {
                r["id"]: {
                    "design_peak_mw": round(float(r["design_peak_mw"]), 1),
                    "all_time_max_mw": round(float(r["hist_max_mw"]), 1),
                    "last_week_mean_mw": round(float(r["last_week_mean_mw"]), 1),
                    "last_week_peak_mw": round(float(r["last_week_peak_mw"]), 1),
                }
                for r in rows
            },
            "design_peak_definition": (
                ("highest" if s.design_peak_quantile >= 1 else f"{s.design_peak_quantile:.1%} quantile of")
                + " hourly load the zone has served "
                + (f"in the trailing {s.design_window_days} days" if s.design_window_days > 0 else "up to the forecast origin")
                + "; a proxy for the operating limit, not a real capacity figure"
            ),
            "backtest": (
                {
                    "run_id": overall["run_id"],
                    "wape": round(float(overall["wape"]), 4),
                    "seasonal_naive_wape": round(float(overall["naive_wape"]), 4),
                    "coverage_q10_q90": round(float(overall["coverage80"]), 3),
                    "weekly_windows": int(overall["n_origins"]),
                }
                if overall
                else "no backtest stored yet"
            ),
        }
        sp.update(output=result)
    state.steps.append({"agent": "data_agent", "summary": f"zone statistics and design peaks up to {origin}; backtest: {'found' if overall else 'none'}"})
    return result


def forecast_agent(state: RunState, db: Database, s: Settings, covariates: str | None = None) -> dict:
    if covariates in ("none", "calendar", "calendar+weather"):
        state.covariates = covariates
    with tracing.span("agent.forecast", as_type="agent", input={"origin": fmt_ts(state.origin), "covariates": state.covariates}) as sp:
        frame = forecast_zones(db, s, state.origin, run_id=state.run_id, stage="live", covariates=state.covariates)
        state.frames = {zone: part.sort_values("ts").reset_index(drop=True) for zone, part in frame.groupby("series_id")}
        zones = {}
        for zone, part in state.frames.items():
            peak = int(part["q90"].to_numpy().argmax())
            zones[zone] = {
                "peak_q50_mw": round(float(part["q50"].max()), 1),
                "peak_q90_mw": round(float(part["q90"].iloc[peak]), 1),
                "peak_q90_at": part["ts"].iloc[peak].strftime("%a %Y-%m-%d %H:%M"),
                "max_relative_spread": round(float(((part["q90"] - part["q10"]) / part["q50"]).max()), 3),
            }
        result = {
            "model": s.timestral_model,
            "covariates": state.covariates,
            "horizon_hours": int(len(next(iter(state.frames.values())))),
            "stored_in": f"{db.t('forecasts')} (run_id {state.run_id})",
            "zones": zones,
        }
        sp.update(output=result)
    state.steps.append({"agent": "forecast_agent", "summary": f"Timestral {s.model_size} forecast, covariates={state.covariates}, stored as {state.run_id}"})
    return result


def critic_agent(state: RunState, s: Settings) -> dict:
    with tracing.span("agent.critic", as_type="agent") as sp:
        state.base_critic = critic_mod.evaluate(state.frames, state.design, s, backtest=state.backtest, label="base")
        pf = state.base_critic["powerflow"] or {}
        result = {
            "verdict": state.base_critic["verdict"],
            "reasons": state.base_critic["reasons"],
            "powerflow": {k: pf.get(k) for k in ("network", "hour", "converged", "max_line_loading_pct", "min_vm_pu", "max_vm_pu", "violations")},
            "note": "The power-flow check uses a representative CIGRE MV benchmark feeder, not the real Texas grid.",
        }
        sp.update(output=result)
    state.steps.append({"agent": "critic_agent", "summary": f"verdict {state.base_critic['verdict']} with {len(state.base_critic['reasons'])} blocking reason(s)"})
    return result


def drafter_agent(state: RunState, s: Settings, use_llm: bool) -> dict:
    with tracing.span("agent.drafter", as_type="agent") as sp:
        state.actions = planner.build_actions(state.frames, state.design, s)
        after_frames, boosts = planner.apply_actions(state.frames, state.actions)
        after = critic_mod.evaluate(after_frames, state.design, s, backtest=state.backtest, boosts=boosts, label="with_plan")
        state.critic = critic_mod.combine(state.base_critic, after)
        facts = {
            "forecast_origin": fmt_ts(state.origin),
            "critic_verdict": state.critic["verdict"],
            "critic_reasons": state.critic["reasons"],
            "plan_resolves_all_checks": state.critic.get("with_plan", {}).get("resolves_all"),
            "actions": [{k: a[k] for k in ("type", "zone", "start", "end", "to_start", "to_end", "mw_q50", "mw_q90", "rationale")} for a in state.actions],
        }
        state.summary = planner.template_summary(fmt_ts(state.origin), state.critic, state.actions)
        if use_llm:
            try:
                message = llm_chat(
                    s,
                    state,
                    "drafter.llm",
                    s.subagent_model,
                    [
                        {"role": "system", "content": DRAFTER_SYSTEM},
                        {"role": "user", "content": json.dumps(facts, default=str)},
                    ],
                )
                state.summary = _text(message.content) or state.summary
            except Exception as exc:
                log.warning("Drafter LLM failed, using the template briefing: %s", exc)
        result = {
            "actions_needing_decision": [a for a in facts["actions"] if a["type"] != "schedule_maintenance"],
            "maintenance_windows": [{k: a[k] for k in ("zone", "start", "end", "mw_q50", "mw_q90")} for a in facts["actions"] if a["type"] == "schedule_maintenance"],
            "critic_verdict": state.critic["verdict"],
            "critic_reasons": state.critic["reasons"],
            "briefing": state.summary,
        }
        sp.update(output=result)
    risky = sum(1 for a in state.actions if a["type"] != "schedule_maintenance")
    state.steps.append({"agent": "drafter_agent", "summary": f"{len(state.actions)} actions drafted ({risky} need a decision), re-checked by the Critic"})
    return result


# ------------------------------------------------------------------------------------------------
# Orchestration
# ------------------------------------------------------------------------------------------------
def _call_tool(name: str, arguments: Any, state: RunState, db: Database, s: Settings, use_llm: bool) -> dict:
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments or "{}")
        except json.JSONDecodeError:
            arguments = {}
    arguments = arguments or {}
    if name == "data_agent":
        return data_agent(state, db, s)
    if name == "forecast_agent":
        if not state.done("data_agent"):
            data_agent(state, db, s)
        return forecast_agent(state, db, s, arguments.get("covariates"))
    if name == "critic_agent":
        if not state.done("forecast_agent"):
            return {"error": "Run forecast_agent first."}
        return critic_agent(state, s)
    if name == "drafter_agent":
        if not state.done("critic_agent"):
            return {"error": "Run critic_agent first."}
        return drafter_agent(state, s, use_llm)
    return {"error": f"unknown tool {name}"}


def _finish_missing_steps(state: RunState, db: Database, s: Settings, use_llm: bool) -> None:
    """Guard: whatever the LLM did, the four agents must all have run before a decision is stored."""
    if not state.done("data_agent"):
        data_agent(state, db, s)
    if not state.done("forecast_agent"):
        forecast_agent(state, db, s)
    if not state.done("critic_agent"):
        critic_agent(state, s)
    if not state.done("drafter_agent"):
        drafter_agent(state, s, use_llm)


def orchestrate(state: RunState, db: Database, s: Settings, use_llm: bool) -> None:
    if not use_llm:
        _finish_missing_steps(state, db, s, use_llm=False)
        state.final_text = state.summary
        return

    messages: list[dict] = [
        {"role": "system", "content": ORCHESTRATOR_SYSTEM},
        {
            "role": "user",
            "content": f"{state.question}\n\nForecast origin (last observed hour): {fmt_ts(state.origin)}. Plan the following 168 hours.",
        },
    ]
    try:
        for turn in range(MAX_ORCHESTRATOR_TURNS):
            message = llm_chat(s, state, f"orchestrator.turn_{turn + 1}", s.orchestrator_model, messages, tools=TOOLS)
            calls = message.tool_calls or []
            if not calls:
                state.final_text = _text(message.content)
                break
            messages.append(
                {
                    "role": "assistant",
                    "content": _text(message.content),
                    "tool_calls": [
                        {
                            "id": call.id,
                            "type": "function",
                            "function": {
                                "name": call.function.name,
                                "arguments": call.function.arguments if isinstance(call.function.arguments, str) else json.dumps(call.function.arguments),
                            },
                        }
                        for call in calls
                    ],
                }
            )
            for call in calls:
                result = _call_tool(call.function.name, call.function.arguments, state, db, s, use_llm)
                messages.append({"role": "tool", "name": call.function.name, "tool_call_id": call.id, "content": json.dumps(result, default=str)})
    except Exception as exc:
        log.warning("Orchestrator LLM failed, finishing the run deterministically: %s", exc)
        state.llm_error = type(exc).__name__
        state.steps.append({"agent": "orchestrator", "summary": f"LLM error, deterministic fallback: {type(exc).__name__}"})

    _finish_missing_steps(state, db, s, use_llm)
    if not state.final_text:
        state.final_text = state.summary


def orchestrator_label(s: Settings, use_llm: bool, state: RunState) -> str:
    """What actually orchestrated the run. Never claims Mistral when the fixed-order path ran."""
    if not use_llm:
        return "deterministic-fallback (offline)" if s.mistral_enabled else "deterministic-fallback (no MISTRAL_API_KEY)"
    if state.llm_error:
        return f"deterministic-fallback (mistral error: {state.llm_error})"
    return s.orchestrator_model


def uncertainty_attached(actions: list[dict]) -> int:
    """1 when every action needing a decision (all but maintenance) carries both a q50 and a q90 MW figure."""
    def has(value: Any) -> bool:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and np.isfinite(value)

    return int(all(has(a.get("mw_q50")) and has(a.get("mw_q90")) for a in actions if a.get("type") != "schedule_maintenance"))


def backtest_wape_improvement(backtest: dict[str, dict]) -> float | None:
    """1 - WAPE / seasonal-naive WAPE of the latest stored backtest (same formula as backtest.py), or None."""
    overall = backtest.get("ALL")
    if not overall or not overall.get("naive_wape"):
        return None
    return 1.0 - float(overall["wape"]) / float(overall["naive_wape"])


# ------------------------------------------------------------------------------------------------
# Twin snapshot and persistence
# ------------------------------------------------------------------------------------------------
def build_twin(
    *,
    decision_id: str,
    run_id: str,
    origin: str,
    frames: planner.Frames,
    design: dict[str, dict],
    backtest: dict[str, dict],
    flags: dict[str, list[str]],
    critic: dict,
    actions: list[dict],
    summary: str,
    model: dict,
    human: dict | None = None,
    trace: dict | None = None,
    whatif: dict | None = None,
    steps: list[dict] | None = None,
) -> dict:
    """The JSON served to the 3D twin (see docs/twin-contract.md)."""
    zones = []
    for zone, frame in frames.items():
        meta = ZONES.get(zone, {"name": zone, "lat": 31.0, "lon": -99.0})
        bt = backtest.get(zone)
        zones.append(
            {
                "id": zone,
                "name": meta["name"],
                "lat": meta["lat"],
                "lon": meta["lon"],
                "design_peak_mw": round(float(design[zone]["design_peak_mw"]), 1),
                "hist_max_mw": round(float(design[zone]["hist_max_mw"]), 1),
                "backtest": (
                    {"wape": round(float(bt["wape"]), 4), "naive_wape": round(float(bt["naive_wape"]), 4), "coverage80": round(float(bt["coverage80"]), 4)}
                    if bt
                    else None
                ),
                "status": critic_mod.worst(flags[zone]),
                "hours": [
                    {
                        "ts": pd.Timestamp(row.ts).strftime("%Y-%m-%dT%H:%M:%S"),
                        "q10": round(float(row.q10), 1),
                        "q50": round(float(row.q50), 1),
                        "q90": round(float(row.q90), 1),
                        "flag": flag,
                    }
                    for row, flag in zip(frame.itertuples(index=False), flags[zone])
                ],
            }
        )
    first = next(iter(frames.values()))
    totals = {q: np.sum([f[q].to_numpy(dtype=float) for f in frames.values()], axis=0) for q in ("q10", "q50", "q90")}
    peak = int(np.argmax(totals["q90"]))
    return {
        "decision_id": decision_id,
        "run_id": run_id,
        "generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "origin": origin.replace(" ", "T"),
        "horizon_hours": int(len(first)),
        "units": "MW",
        "model": model,
        "zones": zones,
        "system": {
            "hours": [
                {
                    "ts": pd.Timestamp(ts).strftime("%Y-%m-%dT%H:%M:%S"),
                    "q10": round(float(totals["q10"][i]), 1),
                    "q50": round(float(totals["q50"][i]), 1),
                    "q90": round(float(totals["q90"][i]), 1),
                }
                for i, ts in enumerate(first["ts"])
            ],
            "peak_ts": pd.Timestamp(first["ts"].iloc[peak]).strftime("%Y-%m-%dT%H:%M:%S"),
            "peak_q90_mw": round(float(totals["q90"][peak]), 1),
            # Sum of per-zone quantiles: an upper bound for the system q90, not a joint quantile.
            "note": "system values are sums of per-zone quantiles",
        },
        "critic": critic,
        "plan": {"summary": summary, "actions": actions},
        "human": human or {"status": "PENDING", "actor": None, "note": None, "decided_at": None},
        "trace": trace or {"langfuse_trace_id": None, "langfuse_url": None, "cost_usd": None, "latency_ms": None},
        "whatif": whatif,
        "steps": steps or [],
    }


def run_pipeline(
    db: Database,
    s: Settings,
    question: str = "Plan next week for the Texas grid: where is the risk, and what should we do about it?",
    origin: dt.datetime | None = None,
    covariates: str = "calendar",
    offline: bool = False,
) -> dict:
    """One full agent run. Stores the forecast and the decision in ClickHouse and returns the twin snapshot."""
    started = time.time()
    origin = origin or db.max_timestamp()
    stamp = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%d_%H%M%S")
    state = RunState(question=question, origin=origin, run_id=f"live_{stamp}", decision_id=f"dec_{stamp}", covariates=covariates)
    use_llm = s.mistral_enabled and not offline
    sql_start = len(db.sql_log)

    with tracing.trace(
        "energytwin.run",
        session_id=state.decision_id,
        metadata={"origin": fmt_ts(origin), "model": s.timestral_model, "orchestrator": s.orchestrator_model if use_llm else "offline"},
        input={"question": question, "origin": fmt_ts(origin)},
    ) as root:
        orchestrate(state, db, s, use_llm)
        trace_id = tracing.current_trace_id()
        latency_ms = int((time.time() - started) * 1000)
        cost = round(state.usage["cost_usd"], 6)

        resolves = state.critic.get("with_plan", {}).get("resolves_all", True)
        tracing.score_trace("critic_blocked", 1.0 if state.critic["verdict"] == "BLOCKED_FOR_HUMAN" else 0.0, comment="; ".join(state.critic["reasons"])[:500] or None)
        tracing.score_trace("grid_safety_compliance", 1.0 if resolves else 0.0, comment="1 when every Critic check passes once the proposed plan is applied")
        orchestrator = orchestrator_label(s, use_llm, state)
        needing = [a for a in state.actions if a.get("type") != "schedule_maintenance"]
        tracing.score_trace("uncertainty_attached", uncertainty_attached(state.actions), comment=f"{len(needing)} action(s) needing a decision checked for q50 and q90 MW figures")
        improvement = backtest_wape_improvement(state.backtest)
        if improvement is not None:
            tracing.score_trace("backtest_wape_improvement", improvement, comment=f"latest backtest {state.backtest['ALL'].get('run_id')}: 1 - WAPE / seasonal-naive WAPE")
        tracing.score_trace("run_cost_usd", cost, comment=f"{state.usage['llm_calls']} LLM calls, {state.usage['input_tokens']} in / {state.usage['output_tokens']} out tokens")

        twin = build_twin(
            decision_id=state.decision_id,
            run_id=state.run_id,
            origin=fmt_ts(origin),
            frames=state.frames,
            design=state.design,
            backtest=state.backtest,
            flags=state.base_critic["flags"],
            critic=state.critic,
            actions=state.actions,
            summary=state.final_text or state.summary,
            model={"name": s.timestral_model, "size": s.model_size, "covariates": state.covariates},
            trace={"langfuse_trace_id": trace_id or None, "langfuse_url": tracing.trace_url(trace_id), "cost_usd": cost, "latency_ms": latency_ms},
            steps=state.steps,
        )
        twin["orchestrator"] = {"model": orchestrator, "llm_used": use_llm and not state.llm_error}
        now = dt.datetime.now(dt.timezone.utc)
        db.insert_rows("agent_decisions", shared_decision_rows(state, twin, sql=db.sql_log[sql_start:], trace_id=trace_id, cost=cost, created_at=now))
        db.insert_rows(
            "decision_snapshots",
            [
                {
                    "decision_id": state.decision_id,
                    "run_id": state.run_id,
                    "created_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                    "updated_at": now.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
                    "question": question,
                    "origin": fmt_ts(origin),
                    "orchestrator_model": orchestrator,
                    "orchestrator_plan": json.dumps(state.steps),
                    "actions": json.dumps(state.actions),
                    "summary": state.final_text or state.summary,
                    "critic_verdict": state.critic["verdict"],
                    "critic_reasons": state.critic["reasons"],
                    "critic_checks": json.dumps(state.critic["checks"]),
                    "powerflow": json.dumps(state.critic["powerflow"]),
                    "human_status": "PENDING",
                    "human_actor": "",
                    "human_note": "",
                    "decided_at": None,
                    "sql_queries": db.sql_log[sql_start:],
                    "langfuse_trace_id": trace_id,
                    "cost_usd": cost,
                    "latency_ms": latency_ms,
                    "twin": json.dumps(twin),
                }
            ],
        )
        root.update(output={"decision_id": state.decision_id, "verdict": state.critic["verdict"], "steps": state.steps, "prescription": state.final_text or state.summary})

    tracing.flush()
    return twin


def shared_decision_rows(state: RunState, twin: dict, sql: list[str], trace_id: str | None, cost: float, created_at: dt.datetime) -> list[dict]:
    """Rows for the shared `agent_decisions` table (sql/schema.sql): one flat row per prescribed action.

    q50_mw and q90_mw are the zone's forecast peak of the week, recommended_mw is what the action needs
    to cover the q90. The SQL log and the run cost sit on the first row only, so that sums over the
    table do not count them once per action.
    """
    critic = state.critic
    flow = critic.get("powerflow") or {}
    zones = {z["id"]: z for z in twin["zones"]}

    def peak(zone: str, key: str) -> float:
        values = [h[key] for h in zones.get(zone, {}).get("hours", []) if h.get(key) is not None]
        return float(max(values)) if values else 0.0

    def width(zone: str) -> float:
        values = [(h["q90"] - h["q10"]) / max(h["q50"], 1e-3) for h in zones.get(zone, {}).get("hours", [])]
        return round(100 * max(values), 2) if values else 0.0

    actions = state.actions or [{"zone": "ALL", "type": "none", "mw_q90": 0.0, "rationale": state.final_text or state.summary}]
    rows = []
    for i, action in enumerate(actions):
        zone = action["zone"]
        rows.append(
            {
                "decision_id": state.decision_id,
                "run_id": state.run_id,
                "langfuse_trace_id": trace_id or "",
                "created_at": created_at.strftime("%Y-%m-%d %H:%M:%S"),
                "zone": zone,
                "scenario": "week_ahead",
                "action_type": action["type"],
                "recommended_mw": float(action.get("mw_q90") or 0.0),
                "q50_mw": peak(zone, "q50"),
                "q90_mw": peak(zone, "q90"),
                "uncertainty_width_pct": width(zone),
                "critic_status": critic["verdict"],
                "critic_reason": "; ".join(critic["reasons"]),
                "pandapower_max_loading_pct": float(flow.get("max_line_loading_pct") or 0.0),
                "pandapower_min_vm_pu": float(flow.get("min_vm_pu") or 0.0),
                "pandapower_max_vm_pu": float(flow.get("max_vm_pu") or 0.0),
                "human_status": "PENDING",
                "prescription_text": action.get("rationale") or "",
                "sql_queries": sql if i == 0 else [],
                "cost_usd": cost if i == 0 else 0.0,
            }
        )
    return rows


# ------------------------------------------------------------------------------------------------
# Reading decisions, human approval and what-if
# ------------------------------------------------------------------------------------------------
def load_decision(db: Database, decision_id: str | None = None) -> dict | None:
    """Latest state of a decision (the most recent one when no id is given)."""
    where = f"WHERE decision_id = '{decision_id}'" if decision_id else ""
    rows = db.query(
        f"SELECT * FROM {db.t('decision_snapshots')} FINAL {where} ORDER BY created_at DESC, decision_id DESC LIMIT 1",
        label="load_decision",
    )
    return rows[0] if rows else None


def twin_of(row: dict) -> dict:
    twin = json.loads(row["twin"])
    twin["human"] = {
        "status": row["human_status"],
        "actor": row["human_actor"] or None,
        "note": row["human_note"] or None,
        "decided_at": row["decided_at"].replace(" ", "T") + "Z" if row.get("decided_at") else None,  # stored in UTC
    }
    return twin


def record_human_decision(db: Database, decision_id: str, status: str, actor: str, note: str = "") -> dict:
    """Record an approval or rejection. Nothing is executed: this only writes the audit row."""
    if status not in ("APPROVED", "REJECTED"):
        raise ValueError("status must be APPROVED or REJECTED")
    if not actor.strip():
        raise ValueError("a named human is required")
    row = load_decision(db, decision_id)
    if row is None:
        raise LookupError(f"unknown decision {decision_id}")
    if row["human_status"] != "PENDING":
        raise ValueError(f"decision already {row['human_status']} by {row['human_actor']}")
    now = dt.datetime.now(dt.timezone.utc)
    updated = dict(row)
    updated.update(
        human_status=status,
        human_actor=actor.strip(),
        human_note=note.strip(),
        decided_at=now.strftime("%Y-%m-%d %H:%M:%S"),
        updated_at=now.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
    )
    with tracing.trace("human.decision", session_id=decision_id, input={"decision_id": decision_id, "status": status, "actor": actor}):
        db.insert_rows("decision_snapshots", [updated])
        # Keep the shared table in step: its rows carry the human status too.
        db.command(
            f"ALTER TABLE {db.t('agent_decisions')} UPDATE human_status = '{status}' WHERE decision_id = '{decision_id}' SETTINGS mutations_sync = 1",
            label="human_status",
        )
        if row.get("langfuse_trace_id"):
            lf = tracing.client()
            if lf is not None:
                try:
                    lf.create_score(name="human_approved", value=1.0 if status == "APPROVED" else 0.0, trace_id=row["langfuse_trace_id"], data_type="NUMERIC", comment=f"{actor}: {note}"[:500])
                except Exception as exc:  # pragma: no cover
                    log.warning("could not attach the human score: %s", exc)
    tracing.flush()
    return {"status": status, "actor": actor.strip(), "note": note.strip() or None, "decided_at": now.strftime("%Y-%m-%dT%H:%M:%SZ")}


def _frames_from_twin(twin: dict) -> planner.Frames:
    frames = {}
    for zone in twin["zones"]:
        frame = pd.DataFrame(zone["hours"])[["ts", "q10", "q50", "q90"]]
        frame["ts"] = pd.to_datetime(frame["ts"])
        frames[zone["id"]] = frame
    return frames


def what_if(twin: dict, s: Settings, zone: str, from_ts: str, to_ts: str, mw: float) -> dict:
    """Move `mw` MW of load from one hour to another in one zone and re-run the Critic. Not saved."""
    if mw <= 0:
        raise ValueError("mw must be positive")
    frames = _frames_from_twin(twin)
    design = {z["id"]: {"design_peak_mw": z["design_peak_mw"], "hist_max_mw": z["hist_max_mw"]} for z in twin["zones"]}
    backtest = {z["id"]: z["backtest"] for z in twin["zones"] if z.get("backtest")}
    shifted = planner.shift(frames, zone, from_ts, from_ts, to_ts, to_ts, float(mw))
    with tracing.trace("energytwin.whatif", session_id=twin["decision_id"], input={"zone": zone, "from_ts": from_ts, "to_ts": to_ts, "mw": mw}) as root:
        result = critic_mod.evaluate(shifted, design, s, backtest=backtest, label="whatif")
        root.update(output={"verdict": result["verdict"], "reasons": result["reasons"]})
    tracing.flush()
    critic = {"verdict": result["verdict"], "reasons": result["reasons"], "checks": result["checks"], "powerflow": result["powerflow"]}
    return build_twin(
        decision_id=twin["decision_id"],
        run_id=twin["run_id"],
        origin=twin["origin"],
        frames=shifted,
        design=design,
        backtest=backtest,
        flags=result["flags"],
        critic=critic,
        actions=twin["plan"]["actions"],
        summary=twin["plan"]["summary"],
        model=twin["model"],
        human=twin["human"],
        trace=twin["trace"],
        whatif={"zone": zone, "from_ts": from_ts, "to_ts": to_ts, "mw": float(mw)},
        steps=twin.get("steps"),
    )
