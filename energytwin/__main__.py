"""Command line.

    python -m energytwin init-db                      create tables and views
    python -m energytwin load-ercot                   load ERCOT load from Hugging Face (if not loaded yet)
    python -m energytwin backtest --origins 8         held-out backtest, metrics computed in SQL
    python -m energytwin run                          one agent run: forecast, Critic, plan, decision record
    python -m energytwin serve                        API and 3D twin on http://127.0.0.1:8000
    python -m energytwin status                       what is in the database
"""

from __future__ import annotations

import argparse
import json
import logging
import sys

from . import agents
from .backtest import format_report, run_backtest
from .config import get_settings
from .db import Database, parse_ts
from .forecast import COVARIATE_MODES


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="energytwin", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init-db", help="create the database, tables and views")

    p = sub.add_parser("load-ercot", help="load the ERCOT zone load from Hugging Face")
    p.add_argument("--force", action="store_true", help="reload even if the table has rows")

    p = sub.add_parser("load-weather", help="load Texas hourly temperature_2m from Open-Meteo into weather_hourly")
    p.add_argument("--start", default="2018-01-01")
    p.add_argument("--end", default="2021-09-01")

    p = sub.add_parser("eia-bench", help="benchmark Timestral vs official 2026 EIA load forecast in ClickHouse")
    p.add_argument("--horizon", type=int, default=24)

    p = sub.add_parser("backtest", help="held-out backtest against the seasonal-naive baseline")
    p.add_argument("--origins", type=int, default=8, help="number of weekly windows (default 8)")
    p.add_argument("--end", help="last timestamp to score, 'YYYY-MM-DD HH:MM:SS' (default: end of the data)")
    p.add_argument("--covariates", choices=COVARIATE_MODES, default="calendar")

    p = sub.add_parser("run", help="one full agent run")
    p.add_argument("--origin", help="last observed hour, 'YYYY-MM-DD HH:MM:SS' (default: end of the data)")
    p.add_argument("--question", help="the operator's question")
    p.add_argument("--covariates", choices=COVARIATE_MODES, default="calendar")
    p.add_argument("--offline", action="store_true", help="no LLM calls: fixed agent order and a template briefing")
    p.add_argument("--json", action="store_true", help="print the full twin snapshot")

    p = sub.add_parser("serve", help="serve the API and the 3D twin")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)

    sub.add_parser("status", help="row counts and the latest decision")

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, format="%(asctime)s %(name)s %(message)s")
    settings = get_settings()

    if args.command == "serve":
        import uvicorn

        uvicorn.run("energytwin.api:app", host=args.host, port=args.port, log_level="info")
        return 0

    db = Database(settings)
    db.init_schema()

    if args.command == "init-db":
        print(f"schema ready in {db.backend} (database {db.db})")
    elif args.command == "load-ercot":
        from .load_data import load_ercot

        print(f"{db.t(settings.ercot_table)}: {load_ercot(db, settings, force=args.force):,} rows")
    elif args.command == "load-weather":
        from .load_weather import load_weather

        print(f"{db.t('weather_hourly')}: {load_weather(db, settings, start_date=args.start, end_date=args.end):,} rows")
    elif args.command == "eia-bench":
        from .eia_benchmark import run_eia_benchmark

        res = run_eia_benchmark(db, settings, horizon=args.horizon)
        print(json.dumps(res, indent=2))
    elif args.command == "backtest":
        result = run_backtest(db, settings, n_origins=args.origins, end=parse_ts(args.end) if args.end else None, covariates=args.covariates)
        print(format_report(result))
        if result["trace_id"]:
            print(f"\nLangfuse trace: {result['trace_id']}")
    elif args.command == "run":
        kwargs = {"covariates": args.covariates, "offline": args.offline}
        if args.origin:
            kwargs["origin"] = parse_ts(args.origin)
        if args.question:
            kwargs["question"] = args.question
        twin = agents.run_pipeline(db, settings, **kwargs)
        if args.json:
            print(json.dumps(twin, indent=2))
        else:
            print(f"decision {twin['decision_id']}  origin {twin['origin']}  model {twin['model']['name']} ({twin['model']['covariates']})")
            print(f"Critic verdict: {twin['critic']['verdict']}")
            for reason in twin["critic"]["reasons"]:
                print(f"  - {reason}")
            print("\nSteps:")
            for step in twin["steps"]:
                print(f"  {step['agent']}: {step['summary']}")
            print(f"\n{twin['plan']['summary']}")
            trace = twin["trace"]
            print(f"\ncost ${trace['cost_usd']}  latency {trace['latency_ms']} ms  trace {trace['langfuse_url'] or trace['langfuse_trace_id'] or 'not traced (no Langfuse keys)'}")
    elif args.command == "status":
        for table in (settings.ercot_table, "forecasts", "backtest_runs", "agent_decisions"):
            print(f"{db.t(table):<32} {db.query(f'SELECT count() AS n FROM {db.t(table)}')[0]['n']:>12,} rows")
        row = agents.load_decision(db)
        if row:
            print(f"latest decision: {row['decision_id']}  {row['critic_verdict']}  human: {row['human_status']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
