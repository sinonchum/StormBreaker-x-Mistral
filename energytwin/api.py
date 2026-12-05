"""HTTP API for the 3D twin and the human approval step. Also serves the static frontend in web/.

    GET  /api/twin                         latest decision (or ?decision_id=...)
    POST /api/whatif                       shift load between two hours and re-run the Critic (not saved)
    POST /api/decisions/{id}/human         record APPROVED / REJECTED by a named human (nothing is executed)
    POST /api/run                          start a new agent run and return its twin
    GET  /api/backtest                     latest backtest metrics
"""

from __future__ import annotations

import threading
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import agents
from .backtest import latest_backtest
from .config import get_settings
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
        return {"metrics": latest_backtest(database(), get_settings())}


if WEB_DIR.exists():
    app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")
