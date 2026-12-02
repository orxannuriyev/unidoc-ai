"""Read-only connectors: only SELECT reaches a database, nothing is ever written, snapshots are faithful."""
import sqlite3

import pytest

from nexus.ingest.connectors import Connector, ConnectorError, check_select_only, fetch_database, snapshot_bytes


def test_only_single_select_is_accepted():
    assert check_select_only("SELECT a FROM t WHERE b = 'drop table x'")
    assert check_select_only("WITH x AS (SELECT 1 AS a) SELECT a FROM x")
    for bad in ["DELETE FROM t", "SELECT 1; DROP TABLE t", "UPDATE t SET a = 1", "INSERT INTO t VALUES (1)",
                "CREATE TABLE x (a int)", "PRAGMA writable_schema=1", "ATTACH DATABASE 'x' AS y", ""]:
        with pytest.raises(ConnectorError):
            check_select_only(bad)


def test_sqlite_snapshot_is_read_only_and_faithful(tmp_path):
    db = tmp_path / "mes.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE runs (run_id TEXT, line TEXT, good_qty INTEGER)")
    con.executemany("INSERT INTO runs VALUES (?, ?, ?)", [("R1", "L1", 100), ("R2", "L2", 90)])
    con.commit()
    con.close()
    c = Connector(name="MES runs", kind="database", dsn=f"sqlite:///{db}", query="SELECT run_id, line, good_qty FROM runs ORDER BY run_id")
    cols, rows = fetch_database(c)
    assert cols == ["run_id", "line", "good_qty"] and rows == [["R1", "L1", 100], ["R2", "L2", 90]]
    name, data, n = snapshot_bytes(c)
    assert name.endswith(".csv") and n == 2 and data.decode().splitlines()[0] == "run_id,line,good_qty"
    # the remote database is untouched
    assert sqlite3.connect(db).execute("SELECT count(*) FROM runs").fetchone()[0] == 2


def test_public_view_masks_secrets():
    c = Connector(name="pg", kind="database", dsn="postgresql://reader:s3cret@db:5432/mes", query="SELECT 1",
                  headers={"Authorization": "Bearer abc"})
    p = c.public()
    assert "s3cret" not in p["dsn"] and p["headers"]["Authorization"] == "***"
