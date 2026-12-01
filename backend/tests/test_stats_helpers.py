"""Fast canonical-warehouse builder for the analytics test suites (stats / anomaly / predictive).

``make_db(path, data, as_of)`` creates EVERY canonical table with the contract DDL from
``canonical_schema.yaml`` (canonical columns, ``<ref>_raw`` columns and lineage columns) plus the
``meta.*`` tables, and bulk-inserts ``data`` (table -> DataFrame | list of dicts). Lineage is filled
deterministically: ``_record_id = "src_<table>:-:<row>"``, ``_source_file = "<table>.csv"``,
``_source_row = row`` (1-based + 1 for a header line). All ids are synthetic and exist only here.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
import pandas as pd

from nexus.semantic.layer import load_canonical_schema
from nexus.sql.guard import META_TABLE_COLUMNS


def make_db(path: Path, data: dict[str, Any], as_of: datetime | str | None = None) -> Path:
    schema = load_canonical_schema()
    con = duckdb.connect(str(path))
    try:
        con.execute("CREATE SCHEMA IF NOT EXISTS meta")
        for name, t in schema.tables.items():
            cols = t.ddl_columns()
            con.execute(f"CREATE TABLE main.{name} (" + ", ".join(f'"{c}" {typ}' for c, typ in cols) + ")")
            rows = data.get(name)
            if rows is None or len(rows) == 0:
                continue
            df = rows.copy() if isinstance(rows, pd.DataFrame) else pd.DataFrame(rows)
            n = len(df)
            df["_record_id"] = [f"src_{name}:-:{i + 2}" for i in range(n)]
            df["_source_id"] = f"src_{name}"
            df["_source_file"] = f"{name}.csv"
            df["_source_sheet"] = "-"
            df["_source_row"] = np.arange(2, n + 2)
            if "_is_duplicate" not in df:
                df["_is_duplicate"] = False
            df["_is_duplicate"] = df["_is_duplicate"].fillna(False).astype(bool)
            names = [c for c, _ in cols]
            for c in names:
                if c not in df:
                    df[c] = None
            df = df[names]
            con.register("__df", df)
            con.execute(f"INSERT INTO main.{name} SELECT " + ", ".join(f'CAST("{c}" AS {typ})' for c, typ in cols)
                        + " FROM __df")
            con.unregister("__df")
        for q, cols in META_TABLE_COLUMNS.items():
            con.execute(f"CREATE TABLE {q} (" + ", ".join(f'"{c}" {typ}' for c, typ in cols.items()) + ")")
        if as_of is not None:
            v = as_of.isoformat() if isinstance(as_of, datetime) else str(as_of)
            con.execute("INSERT INTO meta.build_info VALUES ('as_of', ?)", [v])
    finally:
        con.close()
    return path


def hourly(sensor_id: str, start: str, hours: int, values: np.ndarray | list[float]) -> pd.DataFrame:
    ts = pd.date_range(start, periods=hours, freq="h")
    return pd.DataFrame({"sensor_id": sensor_id, "ts": ts, "value": np.asarray(values, dtype=float)[:hours]})


class FakeCtx:
    """Minimal AppContext stand-in: ``connect()``, ``settings`` (data_dir, as_of), ``version``."""

    def __init__(self, db: Path, data_dir: Path, version: str = "v1"):
        from nexus.core.config import Settings
        from nexus.storage.warehouse import connect_readonly

        self._db = db
        self._connect = connect_readonly
        self.settings = Settings(data_dir=data_dir, as_of=None)
        self.version = version

    def connect(self) -> duckdb.DuckDBPyConnection:
        return self._connect(self._db)


def test_make_db_creates_contract_tables(tmp_path: Path) -> None:
    db = make_db(tmp_path / "w.duckdb", {"sensor": [{"sensor_id": "S1", "equipment_id": "E1", "measure": "vibration"}]},
                 as_of="2026-01-31T00:00:00")
    con = duckdb.connect(str(db), read_only=True)
    try:
        assert set(load_canonical_schema().tables) <= {r[0] for r in con.execute(
            "SELECT table_name FROM information_schema.tables WHERE table_schema='main'").fetchall()}
        assert con.execute("SELECT _record_id, _source_row FROM main.sensor").fetchone() == ("src_sensor:-:2", 2)
        assert con.execute("SELECT value FROM meta.build_info WHERE key='as_of'").fetchone()[0].startswith("2026-01-31")
    finally:
        con.close()
