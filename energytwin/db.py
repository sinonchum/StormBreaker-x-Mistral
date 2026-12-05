"""ClickHouse access.

Two backends behind one interface:
  - a ClickHouse server or ClickHouse Cloud over HTTP (set CLICKHOUSE_HOST), used for the real run;
  - chDB, an embedded ClickHouse, for local development when no host is configured.

Results are read as JSONEachRow in both cases, so timestamps come back as plain
'YYYY-MM-DD HH:MM:SS' strings and behave the same on both backends.
Every statement is recorded in `sql_log` and traced in Langfuse.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from pathlib import Path
from typing import Any

from . import tracing
from .config import Settings, get_settings

log = logging.getLogger("energytwin.db")

SQL_DIR = Path(__file__).resolve().parent.parent / "sql"
SHARED_SCHEMA_FILE = SQL_DIR / "schema.sql"  # the team's tables, used as they are
V1_SCHEMA_FILE = SQL_DIR / "v1_additions.sql"  # extra table and view of this pipeline
JSON_SETTINGS = "output_format_json_quote_64bit_integers=0, output_format_json_quote_denormals=1"


def fmt_ts(value: Any) -> str:
    """Timestamp as ClickHouse expects it in SQL and in JSON inserts."""
    if isinstance(value, str):
        return value.replace("T", " ")[:19]
    if hasattr(value, "to_pydatetime"):
        value = value.to_pydatetime()
    if isinstance(value, dt.datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    raise TypeError(f"cannot format {value!r} as a timestamp")


def parse_ts(value: str) -> dt.datetime:
    return dt.datetime.strptime(fmt_ts(value), "%Y-%m-%d %H:%M:%S")


class Database:
    def __init__(self, settings: Settings | None = None) -> None:
        self.s = settings or get_settings()
        self.db = self.s.ch_database
        self.sql_log: list[str] = []
        self._remote: Any = None
        self._local: Any = None
        if self.s.ch_host:
            import clickhouse_connect

            self._remote = clickhouse_connect.get_client(
                host=self.s.ch_host,
                port=self.s.ch_port,
                username=self.s.ch_user,
                password=self.s.ch_password,
                secure=self.s.ch_secure,
                settings={"session_timezone": "UTC"},
            )
            self.backend = f"clickhouse://{self.s.ch_host}"
        else:
            from chdb import session as chdb_session

            path = Path(self.s.chdb_path).resolve()
            path.mkdir(parents=True, exist_ok=True)
            self._local = chdb_session.Session(str(path))
            self._local.query("SET session_timezone = 'UTC'")
            self.backend = f"chdb://{path}"

    # -- helpers ---------------------------------------------------------------------------------
    def t(self, name: str) -> str:
        """Fully qualified table name."""
        return f"{self.db}.{name}"

    def _raw(self, sql: str, fmt: str | None = None) -> bytes:
        if self._remote is not None:
            if fmt is None:
                self._remote.command(sql)
                return b""
            return self._remote.raw_query(sql, fmt=fmt)
        result = self._local.query(sql, fmt) if fmt else self._local.query(sql)
        if result is not None and result.has_error():
            raise RuntimeError(result.error_message())
        return bytes(result.bytes()) if (fmt and result is not None) else b""

    def _log(self, sql: str) -> str:
        text = " ".join(sql.split())
        self.sql_log.append(text if len(text) <= 2000 else text[:2000] + " ...")
        return text

    # -- public API ------------------------------------------------------------------------------
    def query(self, sql: str, label: str = "query") -> list[dict]:
        """Run a SELECT and return rows as dicts."""
        text = self._log(sql)
        with tracing.span(f"clickhouse.{label}", input={"sql": text}) as sp:
            statement = sql.rstrip().rstrip(";")
            if " SETTINGS " not in statement.upper().replace("\n", " "):
                statement += f"\nSETTINGS {JSON_SETTINGS}"
            payload = self._raw(statement, "JSONEachRow")
            rows = [json.loads(line) for line in payload.decode("utf-8").splitlines() if line.strip()]
            sp.update(output={"rows": len(rows)})
        return rows

    def command(self, sql: str, label: str = "command") -> None:
        """Run a statement that returns nothing (DDL, INSERT ... SELECT)."""
        text = self._log(sql)
        with tracing.span(f"clickhouse.{label}", input={"sql": text}):
            self._raw(sql.rstrip().rstrip(";"))

    def insert_rows(self, table: str, rows: list[dict], chunk: int = 20000) -> int:
        """Insert dict rows (timestamps as 'YYYY-MM-DD HH:MM:SS' strings)."""
        if not rows:
            return 0
        columns = list(rows[0].keys())
        target = self.t(table)
        self._log(f"INSERT INTO {target} ({', '.join(columns)}) -- {len(rows)} rows")
        with tracing.span("clickhouse.insert", input={"table": target, "rows": len(rows)}):
            for start in range(0, len(rows), chunk):
                block = "\n".join(json.dumps(row, separators=(",", ":"), default=str) for row in rows[start : start + chunk])
                if self._remote is not None:
                    self._remote.raw_insert(target, column_names=columns, insert_block=block + "\n", fmt="JSONEachRow")
                else:
                    self._raw(f"INSERT INTO {target} ({', '.join(columns)}) FORMAT JSONEachRow\n{block}\n")
        return len(rows)

    def init_schema(self) -> None:
        """Create the database, tables and views if they are missing."""
        shared = "\n".join(line for line in SHARED_SCHEMA_FILE.read_text().splitlines() if not line.strip().startswith("--"))
        if self.db != "energytwin":
            shared = shared.replace("energytwin.", f"{self.db}.").replace("DATABASE IF NOT EXISTS energytwin", f"DATABASE IF NOT EXISTS {self.db}")
        for statement in shared.split(";"):
            if statement.strip():
                self.command(statement.strip(), label="schema")
        text = V1_SCHEMA_FILE.read_text()
        replacements = {
            "{db}": self.db,
            "{ercot_table}": self.s.ercot_table,
            "{col_id}": self.s.col_id,
            "{col_ts}": self.s.col_ts,
            "{col_value}": self.s.col_value,
        }
        for key, value in replacements.items():
            text = text.replace(key, value)
        for statement in text.split("\n;\n"):
            lines = [line for line in statement.splitlines() if not line.strip().startswith("--")]
            body = "\n".join(lines).strip().rstrip(";").strip()
            if body:
                self.command(body, label="schema")

    def max_timestamp(self) -> dt.datetime:
        rows = self.query(f"SELECT max({self.s.col_ts}) AS ts, count() AS n FROM {self.t(self.s.ercot_table)}", label="max_ts")
        if not rows or not rows[0]["n"]:
            raise RuntimeError(f"{self.t(self.s.ercot_table)} is empty. Load the data first (python -m energytwin load-ercot).")
        return parse_ts(rows[0]["ts"])
