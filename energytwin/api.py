"""HTTP API for the 3D twin and the human approval step. Also serves the static frontend in web/.

    GET  /api/twin                         latest decision (or ?decision_id=...)
    POST /api/whatif                       shift load between two hours and re-run the Critic (not saved)
    POST /api/decisions/{id}/human         record APPROVED / REJECTED by a named human (nothing is executed)
    POST /api/run                          start a new agent run and return its twin
    GET  /api/backtest                     latest backtest metrics + worst misses of that run
    GET  /api/health                       clickhouse / timestral / mistral / langfuse: "ok" or a reason
    GET  /api/solar                        one row per solar plant (lat, lon, capacity) plus ERCOT zone cities
    POST /api/run-scenario                 {zone, scenario} -> run + critic.status, zone q50/q90, SQL, trace, cost
    GET  /api/decisions?limit=             recent decisions (latest state of each)
    POST /api/decisions/{id}/approve       wrapper over /human with status APPROVED
    POST /api/decisions/{id}/reject        wrapper over /human with status REJECTED
"""

from __future__ import annotations

import importlib.util
import os
import threading
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import agents
from .backtest import latest_backtest
from .config import ZONES, get_settings
from .db import Database, parse_ts

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

app = FastAPI(title="EnergyTwin AI")
_lock = threading.Lock()
_db: Database | None = None


def database() -> Database:
    global _db
    if _db is None:
        _db = Database(get_settings())
        _db.init_schema()
    return _db


class WhatIf(BaseModel):
    decision_id: str | None = None
    zone: str
    from_ts: str
    to_ts: str
    mw: float


class HumanDecision(BaseModel):
    status: str
    actor: str
    note: str | None = None


class RunRequest(BaseModel):
    question: str | None = None
    origin: str | None = None
    covariates: str = "calendar"
    offline: bool = False


def _twin(decision_id: str | None) -> dict:
    row = agents.load_decision(database(), decision_id)
    if row is None:
        raise HTTPException(404, "No decision found. Run the pipeline first: python -m energytwin run")
    return agents.twin_of(row)


@app.get("/api/twin")
def get_twin(decision_id: str | None = None) -> dict:
    with _lock:
        return _twin(decision_id)


@app.post("/api/whatif")
def post_whatif(body: WhatIf) -> dict:
    with _lock:
        twin = _twin(body.decision_id)
        try:
            return agents.what_if(twin, get_settings(), body.zone, body.from_ts, body.to_ts, body.mw)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc


@app.post("/api/decisions/{decision_id}/human")
def post_human(decision_id: str, body: HumanDecision) -> dict:
    with _lock:
        try:
            human = agents.record_human_decision(database(), decision_id, body.status, body.actor, body.note or "")
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True, "human": human}


@app.post("/api/run")
def post_run(body: RunRequest) -> dict:
    with _lock:
        kwargs = {"covariates": body.covariates, "offline": body.offline}
        if body.question:
            kwargs["question"] = body.question
        if body.origin:
            kwargs["origin"] = parse_ts(body.origin)
        try:
            return agents.run_pipeline(database(), get_settings(), **kwargs)
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(400, str(exc)) from exc


@app.get("/api/backtest")
def get_backtest() -> dict:
    with _lock:
        db = database()
        metrics = latest_backtest(db, get_settings())
        return {"metrics": metrics, "worst_misses": _worst_misses(db, metrics)}


def _worst_misses(db: Database, metrics: dict, limit: int = 3) -> list[dict]:
    """Top misses by absolute error (MW) of the latest backtest, from its stored forecasts joined to actuals."""
    run_id = next((row["run_id"] for row in metrics.values()), None)
    if not run_id:
        return []
    return db.query(
        f"""
        SELECT series_id AS zone, ts, origin, step, round(actual, 1) AS actual, round(q50, 1) AS q50,
               round(q10, 1) AS q10, round(q90, 1) AS q90, round(actual - q50, 1) AS error_mw
        FROM {db.t('forecast_errors')}
        WHERE run_id = '{run_id.replace("'", "")}'
        ORDER BY abs_err DESC
        LIMIT {int(limit)}
        """,
        label="worst_misses_abs",
    )


# -- Lane 4 contract -------------------------------------------------------------------------------
def _short(exc: Exception) -> str:
    return f"{type(exc).__name__}: {str(exc).splitlines()[0][:160] if str(exc) else ''}".rstrip(": ")


def _timestral_status(model: str) -> str:
    from . import forecast

    if model in forecast._forecasters:
        return "ok"
    if importlib.util.find_spec("timestral") is None:
        return "timestral package not installed"
    if Path(model).expanduser().is_dir():
        return "ok" if (Path(model).expanduser() / "config.json").exists() else f"no config.json in {model}"
    hub = os.environ.get("HF_HUB_CACHE") or os.path.join(
        os.environ.get("HF_HOME") or os.path.expanduser("~/.cache/huggingface"), "hub"
    )
    if (Path(hub) / ("models--" + model.replace("/", "--")) / "snapshots").is_dir():
        return "ok"
    return f"weights not cached for {model} (first run downloads them)"


@app.get("/api/health")
def get_health() -> dict:
    s = get_settings()
    checks: dict[str, str] = {}
    try:
        with _lock:
            database().query("SELECT 1 AS ok", label="health")
        checks["clickhouse"] = "ok"
    except Exception as exc:
        checks["clickhouse"] = f"unreachable: {_short(exc)}"
    try:
        checks["timestral"] = _timestral_status(s.timestral_model)
    except Exception as exc:
        checks["timestral"] = f"error: {_short(exc)}"
    # Cheap check only: the key is present. No completion is requested.
    checks["mistral"] = "ok" if s.mistral_enabled else "no key"
    if not s.langfuse_enabled:
        checks["langfuse"] = "no key"
    else:
        try:
            from . import tracing

            lf = tracing.client()
            checks["langfuse"] = "ok" if lf is not None and lf.auth_check() else "auth check failed"
        except Exception as exc:
            checks["langfuse"] = f"unreachable: {_short(exc)}"
    ok = all(v == "ok" for v in checks.values())
    return {"status": "ok" if ok else "degraded", **checks}


# Scenario -> forecast origin. Only scenarios that a real stored week backs are accepted.
SCENARIO_ORIGINS = {
    "heatwave_peak": "2019-08-08 00:00:00",  # August 2019 Texas heat: Critic blocks for a human
    "normal_operations": "2018-07-16 00:00:00",  # an ordinary summer week: Critic approves
}
SCENARIO_ALIASES = {
    "heatwave": "heatwave_peak",
    "texas_heatwave_peak": "heatwave_peak",
    "normal": "normal_operations",
}


def _scenario_key(name: str) -> str:
    key = "_".join(name.strip().lower().replace("-", " ").split())
    return SCENARIO_ALIASES.get(key, key)


class ScenarioRequest(BaseModel):
    zone: str = "COAST"
    scenario: str
    offline: bool = False
    covariates: str = "calendar"


@app.post("/api/run-scenario")
def post_run_scenario(body: ScenarioRequest) -> dict:
    scenario = _scenario_key(body.scenario)
    if scenario not in SCENARIO_ORIGINS:
        raise HTTPException(
            422,
            {
                "error": f"unknown or unsupported scenario {body.scenario!r}",
                "valid_scenarios": sorted(SCENARIO_ORIGINS),
                "aliases": SCENARIO_ALIASES,
                "note": "wind-drop and maintenance-only scenarios have no backing data in this store",
            },
        )
    zone = body.zone.strip().upper()
    if zone not in ZONES:
        raise HTTPException(422, {"error": f"unknown zone {body.zone!r}", "valid_zones": list(ZONES)})
    twin = post_run(RunRequest(origin=SCENARIO_ORIGINS[scenario], offline=body.offline, covariates=body.covariates))
    with _lock:
        row = agents.load_decision(database(), twin["decision_id"]) or {}
    zone_twin = next((z for z in twin["zones"] if z["id"] == zone), None)
    if zone_twin is None:
        raise HTTPException(422, {"error": f"zone {zone} has no forecast in this run"})
    peak50 = max(zone_twin["hours"], key=lambda h: h["q50"])
    peak90 = max(zone_twin["hours"], key=lambda h: h["q90"])
    trace = twin.get("trace") or {}
    return {
        **twin,
        "scenario": scenario,
        "critic": {**twin["critic"], "status": twin["critic"]["verdict"]},
        "zone": {
            "id": zone,
            "status": zone_twin["status"],
            "design_peak_mw": zone_twin["design_peak_mw"],
            "q50": peak50["q50"],
            "q50_peak_ts": peak50["ts"],
            "q90": peak90["q90"],
            "q90_peak_ts": peak90["ts"],
        },
        "sql_queries": list(row.get("sql_queries") or []),
        "orchestrator_model": row.get("orchestrator_model") or (twin.get("orchestrator") or {}).get("model"),
        "langfuse_trace_id": trace.get("langfuse_trace_id"),
        "langfuse_trace_url": trace.get("langfuse_url"),
        "latency_ms": trace.get("latency_ms"),
        "cost_usd": trace.get("cost_usd"),
    }


@app.get("/api/decisions")
def get_decisions(limit: int = 20) -> dict:
    limit = max(1, min(int(limit), 200))
    with _lock:
        db = database()
        rows = db.query(
            f"""
            SELECT decision_id, created_at, origin, orchestrator_model, critic_verdict, human_status, human_actor,
                   decided_at, cost_usd, latency_ms, langfuse_trace_id
            FROM {db.t('agent_decisions')} FINAL
            ORDER BY created_at DESC, decision_id DESC
            LIMIT {limit}
            """,
            label="list_decisions",
        )
    return {"decisions": rows}


class HumanActor(BaseModel):
    actor: str
    note: str | None = None


@app.post("/api/decisions/{decision_id}/approve")
def post_approve(decision_id: str, body: HumanActor) -> dict:
    return post_human(decision_id, HumanDecision(status="APPROVED", actor=body.actor, note=body.note))


@app.post("/api/decisions/{decision_id}/reject")
def post_reject(decision_id: str, body: HumanActor) -> dict:
    return post_human(decision_id, HumanDecision(status="REJECTED", actor=body.actor, note=body.note))


@app.get("/api/health")
def get_health() -> dict:
    with _lock:
        s = get_settings()
        db = database()
        rows = db.query(
            f"""
            SELECT name, total_rows
            FROM system.tables
            WHERE database = '{db.db}' AND total_rows IS NOT NULL
            ORDER BY name
            """,
            label="health_tables",
        )
        counts = {r["name"]: int(r["total_rows"]) for r in rows}
        return {
            "status": "ok",
            "clickhouse_backend": db.backend,
            "database": db.db,
            "total_rows": sum(counts.values()),
            "tables": counts,
            "timestral_model": s.timestral_model,
            "mistral_enabled": s.mistral_enabled,
            "langfuse_enabled": s.langfuse_enabled,
        }


TEXAS_SOLAR_SUBSETS = ("tx-pv-2006", "tx-east-pv-2006")


@app.get("/api/solar")
def get_solar() -> dict:
    """One row per solar plant. The hourly table is aggregated here so the map does not read 45M rows."""
    with _lock:
        db = database()
        s = get_settings()
        rows = db.query(
            f"""
            SELECT
                plant_id,
                any(subset) AS subset,
                any(latitude) AS latitude,
                any(longitude) AS longitude,
                any(capacity_mw) AS capacity_mw,
                avg(power_mw) AS mean_power_mw,
                max(power_mw) AS peak_power_mw
            FROM {db.t('solar_1h')}
            GROUP BY plant_id
            ORDER BY plant_id
            """,
            label="solar_plants",
        )
        plants = []
        for row in rows:
            subset = str(row["subset"])
            state = subset.split("-", 1)[0].upper()
            plants.append(
                {
                    "id": int(row["plant_id"]),
                    "subset": subset,
                    "state": state,
                    "lat": round(float(row["latitude"]), 4),
                    "lon": round(float(row["longitude"]), 4),
                    "capacity_mw": round(float(row["capacity_mw"]), 2),
                    "mean_power_mw": round(float(row["mean_power_mw"]), 2),
                    "peak_power_mw": round(float(row["peak_power_mw"]), 2),
                    "texas": subset in TEXAS_SOLAR_SUBSETS,
                }
            )
        zones = [{"id": zone_id, "name": meta["name"], "lat": meta["lat"], "lon": meta["lon"]} for zone_id, meta in ZONES.items()]
        return {
            "source": "NREL Solar Power Data for Integration Studies, hourly, year 2006",
            "mapbox_token": s.mapbox_token,
            "zones": zones,
            "plants": plants,
            "notes": [
                "Each dot is one solar plant. Size follows nameplate capacity.",
                "Texas plants are the tx-pv-2006 and tx-east-pv-2006 subsets. Several plant ids share one coordinate.",
                "Mean and peak power are the 2006 hourly series, not a live reading and not the same years as the ERCOT load twin.",
                "Wind farms in this database have no coordinates, so they are not on the map.",
                "The eight ERCOT markers are representative cities used by the twin, not official weather-zone boundaries or substations.",
            ],
        }


@app.get("/api/eia-live")
def get_eia_live() -> dict:
    with _lock:
        db = database()
        load_rows = db.query(
            f"SELECT timestamp, load, load_forecast, net_generation FROM {db.t('eia_load')} ORDER BY timestamp DESC LIMIT 24",
            label="eia_live_load",
        )
        batt = db.query(
            f"""
            SELECT max(generation) AS max_discharge_mw, min(generation) AS max_charge_mw, count() AS hours
            FROM {db.t('eia_fuel_mix')}
            WHERE respondent = 'ERCO' AND fuel_type = 'Battery Storage'
            """,
            label="eia_live_battery",
        )
        gas = db.query(
            f"SELECT timestamp, price FROM {db.t('eia_gas_prices')} ORDER BY timestamp DESC LIMIT 1",
            label="eia_live_gas",
        )
        return {
            "recent_24h": list(reversed(load_rows)),
            "battery_storage": batt[0] if batt else None,
            "natural_gas_spot_usd": gas[0] if gas else None,
        }


if WEB_DIR.exists():
    app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")
