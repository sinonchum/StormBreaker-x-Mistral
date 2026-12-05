"""Load the ERCOT zone load into ClickHouse from its public source.

Source: Hugging Face `autogluon/chronos_datasets`, config `ercot` (the dataset named in the
hackathon resource pack): 8 Texas weather zones, hourly, 2004-01-01 to 2021-09-01.
Only needed when the table is not already loaded (for example for local development).
"""

from __future__ import annotations

import logging
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

from .config import Settings
from .db import Database

log = logging.getLogger("energytwin.load_data")

HF_REPO = "autogluon/chronos_datasets"


def fetch_ercot_long() -> pd.DataFrame:
    """Download the ERCOT parquet file(s) and return long rows: id, timestamp (string), target."""
    from huggingface_hub import hf_hub_download, list_repo_files

    files = [f for f in list_repo_files(HF_REPO, repo_type="dataset") if f.startswith("ercot/") and f.endswith(".parquet")]
    if not files:
        raise RuntimeError(f"no ercot parquet files found in {HF_REPO}")
    parts = []
    for name in files:
        wide = pd.read_parquet(hf_hub_download(HF_REPO, filename=name, repo_type="dataset"))
        for row in wide.itertuples(index=False):
            stamps = pd.to_datetime(np.asarray(row.timestamp)).strftime("%Y-%m-%d %H:%M:%S")
            parts.append(pd.DataFrame({"id": row.id, "timestamp": stamps, "target": np.asarray(row.target, dtype=np.float32)}))
    return pd.concat(parts, ignore_index=True)


def load_ercot(db: Database, s: Settings, force: bool = False) -> int:
    """Fill `ercot_hourly`. Skips when the table already has rows unless `force` is set."""
    table = db.t(s.ercot_table)
    existing = db.query(f"SELECT count() AS n FROM {table}", label="count")[0]["n"]
    if existing and not force:
        log.info("%s already has %s rows, skipping", table, existing)
        return int(existing)
    if existing:
        db.command(f"TRUNCATE TABLE {table}")

    frame = fetch_ercot_long().dropna(subset=["target"])  # the shared table holds clean rows only
    columns = f"{s.col_id}, {s.col_ts}, {s.col_value}"
    if db._local is not None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ercot_long.parquet"
            frame.to_parquet(path, index=False)
            db.command(
                f"INSERT INTO {table} ({columns}) "
                f"SELECT id, toDateTime(timestamp, 'UTC'), target FROM file('{path}', 'Parquet')",
                label="load_ercot",
            )
    else:
        renamed = frame.rename(columns={"id": s.col_id, "timestamp": s.col_ts, "target": s.col_value})
        db.insert_rows(s.ercot_table, renamed.to_dict("records"), chunk=100000)
    return int(db.query(f"SELECT count() AS n FROM {table}", label="count")[0]["n"])
