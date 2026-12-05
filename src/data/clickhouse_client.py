"""ClickHouse client wrapper with SQL query tracing and batch persistence."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field
from typing import Any

import clickhouse_connect
from dotenv import load_dotenv

load_dotenv()


@dataclass
class QueryRecord:
    sql: str
    elapsed_ms: float
    row_count: int


@dataclass
class EnergyTwinDB:
    """Thin wrapper over clickhouse_connect that logs every executed SQL query."""

    host: str = field(default_factory=lambda: os.environ["CLICKHOUSE_HOST"])
    port: int = field(default_factory=lambda: int(os.environ.get("CLICKHOUSE_PORT", "8443")))
    username: str = field(default_factory=lambda: os.environ.get("CLICKHOUSE_USER", "default"))
    password: str = field(default_factory=lambda: os.environ["CLICKHOUSE_PASSWORD"])
    database: str = field(default_factory=lambda: os.environ.get("CLICKHOUSE_DATABASE", "energytwin"))
    query_log: list[QueryRecord] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.client = clickhouse_connect.get_client(
            host=self.host,
            port=self.port,
            username=self.username,
            password=self.password,
            database=self.database,
            secure=True,
        )

    def query(self, sql: str, parameters: dict[str, Any] | None = None) -> list[tuple[Any, ...]]:
        t0 = time.perf_counter()
        result = self.client.query(sql, parameters=parameters)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        rows = result.result_set
        self.query_log.append(QueryRecord(sql=sql.strip(), elapsed_ms=round(elapsed_ms, 2), row_count=len(rows)))
        return rows

    def query_dicts(self, sql: str, parameters: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        t0 = time.perf_counter()
        result = self.client.query(sql, parameters=parameters)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        cols = result.column_names
        rows = [dict(zip(cols, r)) for r in result.result_set]
        self.query_log.append(QueryRecord(sql=sql.strip(), elapsed_ms=round(elapsed_ms, 2), row_count=len(rows)))
        return rows

    def insert_rows(self, table: str, column_names: list[str], data: list[list[Any]]) -> None:
        if not data:
            return
        self.client.insert(table, data, column_names=column_names, database=self.database)

    def pop_sql_history(self) -> list[str]:
        sqls = [q.sql for q in self.query_log]
        self.query_log.clear()
        return sqls
