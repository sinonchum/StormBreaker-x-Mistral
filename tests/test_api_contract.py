"""Lane 4 API contract: health, run-scenario, decisions list, approve/reject, uncertainty score.

The end-to-end tests need the local chDB store with ERCOT data and the Timestral weights:
    CHDB_PATH=/path/to/chdb CLICKHOUSE_HOST= TIMESTRAL_MODEL=/path/to/Timestral-209M uv run pytest -q
They skip when CHDB_PATH or TIMESTRAL_MODEL does not point to an existing directory, or when
CLICKHOUSE_HOST is set (they write decision rows and must not touch a shared server).
Note: these tests add decision rows to the chDB store they run against.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from energytwin import agents, api
from energytwin.config import Settings

client = TestClient(api.app)

HAS_LOCAL_DATA = (
    not os.environ.get("CLICKHOUSE_HOST", "").strip()
    and bool(os.environ.get("CHDB_PATH"))
    and Path(os.environ["CHDB_PATH"]).is_dir()
    and Path(os.environ.get("TIMESTRAL_MODEL", "/nonexistent")).is_dir()
)
needs_data = pytest.mark.skipif(not HAS_LOCAL_DATA, reason="set CHDB_PATH, TIMESTRAL_MODEL (local dirs) and an empty CLICKHOUSE_HOST")


# -- no data needed -----------------------------------------------------------------------------
def test_health_shape_degrades_without_database(monkeypatch):
    def broken():
        raise RuntimeError("no server")

    monkeypatch.setattr(api, "database", broken)
    monkeypatch.delenv("MISTRAL_API_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    res = client.get("/api/health")
    assert res.status_code == 200
    body = res.json()
    assert set(body) == {"status", "clickhouse", "timestral", "mistral", "langfuse"}
    assert body["clickhouse"].startswith("unreachable")
    assert body["mistral"] == "no key" and body["langfuse"] == "no key"
    assert body["status"] == "degraded"


def test_unknown_scenario_is_422_with_valid_list():
    res = client.post("/api/run-scenario", json={"zone": "COAST", "scenario": "sudden_wind_drop"})
    assert res.status_code == 422
    assert set(res.json()["detail"]["valid_scenarios"]) == {"heatwave_peak", "normal_operations"}


def test_unknown_zone_is_422():
    res = client.post("/api/run-scenario", json={"zone": "ATLANTIS", "scenario": "heatwave_peak"})
    assert res.status_code == 422


def test_scenario_aliases():
    assert api._scenario_key("Texas Heatwave Peak") == "heatwave_peak"
    assert api._scenario_key("Normal Operations") == "normal_operations"


def test_uncertainty_attached_from_plan():
    full = [
        {"type": "shift_load", "mw_q50": 120.0, "mw_q90": 300.0},
        {"type": "schedule_maintenance", "mw_q50": None, "mw_q90": None},  # not a decision action
    ]
    assert agents.uncertainty_attached(full) == 1
    assert agents.uncertainty_attached(full + [{"type": "add_capacity", "mw_q50": 80.0, "mw_q90": None}]) == 0
    assert agents.uncertainty_attached(full + [{"type": "add_capacity", "mw_q90": 80.0}]) == 0
    assert agents.uncertainty_attached([]) == 1  # nothing needs a decision


def test_backtest_wape_improvement():
    assert agents.backtest_wape_improvement({}) is None
    assert agents.backtest_wape_improvement({"ALL": {"wape": 0.05, "naive_wape": 0.10}}) == pytest.approx(0.5)


def test_orchestrator_label_is_honest(monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "dummy-not-a-secret")
    s = Settings()
    state = agents.RunState(question="q", origin=None, run_id="r", decision_id="d")  # type: ignore[arg-type]
    assert agents.orchestrator_label(s, True, state) == s.orchestrator_model
    state.llm_error = "SDKError"
    assert agents.orchestrator_label(s, True, state).startswith("deterministic-fallback")
    assert agents.orchestrator_label(s, False, state).startswith("deterministic-fallback")


def test_approve_requires_named_human(monkeypatch):
    monkeypatch.setattr(api, "database", lambda: None)  # the actor check runs before any lookup
    res = client.post("/api/decisions/dec_x/approve", json={"actor": "   "})
    assert res.status_code == 400
    assert "named human" in res.json()["detail"]


# -- local chDB data and Timestral weights ------------------------------------------------------
@pytest.fixture(scope="module")
def scenario_runs():
    heat = client.post("/api/run-scenario", json={"zone": "COAST", "scenario": "heatwave_peak", "offline": True})
    normal = client.post("/api/run-scenario", json={"zone": "COAST", "scenario": "normal_operations", "offline": True})
    assert heat.status_code == 200, heat.text
    assert normal.status_code == 200, normal.text
    return heat.json(), normal.json()


@needs_data
def test_run_scenario_contract(scenario_runs):
    heat, normal = scenario_runs
    assert heat["critic"]["status"] == "BLOCKED_FOR_HUMAN"
    assert normal["critic"]["status"] == "APPROVED"
    for body in (heat, normal):
        assert body["zone"]["id"] == "COAST"
        assert body["zone"]["q90"] >= body["zone"]["q50"] > 0
        assert body["sql_queries"] and any("SELECT" in q for q in body["sql_queries"])
        for key in ("langfuse_trace_id", "langfuse_trace_url", "latency_ms", "cost_usd", "decision_id"):
            assert key in body
        assert body["latency_ms"] > 0
        assert body["orchestrator_model"].startswith("deterministic-fallback")


@needs_data
def test_decisions_list_and_approve_reject_guards(scenario_runs):
    heat, normal = scenario_runs
    res = client.get("/api/decisions", params={"limit": 5})
    assert res.status_code == 200
    rows = res.json()["decisions"]
    assert 1 <= len(rows) <= 5
    assert {"decision_id", "created_at", "critic_verdict", "human_status", "cost_usd", "langfuse_trace_id"} <= set(rows[0])
    ids = {r["decision_id"] for r in rows}
    assert heat["decision_id"] in ids and normal["decision_id"] in ids

    assert client.post(f"/api/decisions/{heat['decision_id']}/approve", json={"actor": ""}).status_code == 400
    ok = client.post(f"/api/decisions/{heat['decision_id']}/approve", json={"actor": "Test Operator", "note": "pytest"})
    assert ok.status_code == 200 and ok.json()["human"]["status"] == "APPROVED"
    again = client.post(f"/api/decisions/{heat['decision_id']}/reject", json={"actor": "Someone Else"})
    assert again.status_code == 400 and "already APPROVED" in again.json()["detail"]
    assert client.get("/api/twin", params={"decision_id": heat["decision_id"]}).json()["human"]["status"] == "APPROVED"

    rej = client.post(f"/api/decisions/{normal['decision_id']}/reject", json={"actor": "Test Operator"})
    assert rej.status_code == 200 and rej.json()["human"]["status"] == "REJECTED"
    assert client.post("/api/decisions/dec_does_not_exist/approve", json={"actor": "X"}).status_code == 404


@needs_data
def test_backtest_worst_misses():
    body = client.get("/api/backtest").json()
    if not body["metrics"]:
        pytest.skip("no backtest stored")
    misses = body["worst_misses"]
    assert 1 <= len(misses) <= 3
    assert {"zone", "ts", "actual", "q50", "error_mw"} <= set(misses[0])
    errs = [abs(m["error_mw"]) for m in misses]
    assert errs == sorted(errs, reverse=True)
