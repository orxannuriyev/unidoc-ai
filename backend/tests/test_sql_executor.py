"""Executor: read-only execution, timeout, row cap, evidence and row-level lineage."""
from __future__ import annotations

import time
from pathlib import Path

import duckdb
import pytest

from nexus.core.evidence import EvidenceKind
from nexus.sql.executor import QueryTimeout, SqlExecutor, run_sql_tool, run_with_timeout
from nexus.sql.guard import GuardConfig
from nexus.storage.warehouse import connect_readonly
from tests.test_semantic_fixture import canonical_db  # noqa: F401  (pytest fixture)


@pytest.fixture()
def ex(canonical_db: Path) -> SqlExecutor:  # noqa: F811
    return SqlExecutor.from_path(canonical_db, timeout_s=5.0, max_rows=1000)


def _lin(res) -> dict[str, set[str]]:
    assert res.lineage is not None and res.lineage.supported, res.lineage
    return {t.table: set(t.record_ids) for t in res.lineage.tables}


def test_plain_select_and_evidence(ex: SqlExecutor) -> None:
    r = ex.execute("SELECT downtime_id, duration_min FROM main.downtime_event WHERE category = 'planned'", purpose="planned stops")
    assert r.ok and r.columns == ["downtime_id", "duration_min"] and r.rows == [["D3", 45.0]]
    assert r.evidence and r.evidence.kind == EvidenceKind.sql and r.evidence.sql == r.sql
    assert r.evidence.record_ids == ["src_mes:Stops:3"]
    loc = r.evidence.locators[0]
    assert (loc.source_file, loc.sheet, loc.row) == ("mes_runs.xlsx", "Stops", 3)
    assert r.lineage.exact


def test_aggregate_lineage_returns_contributing_rows(ex: SqlExecutor) -> None:
    r = ex.execute("SELECT sum(duration_min) AS total FROM main.downtime_event WHERE NOT _is_duplicate AND category = 'unplanned'")
    assert r.rows == [[390.0]]  # D4 has NULL duration (SQL sum ignores it)
    assert _lin(r) == {"main.downtime_event": {"src_mes:Stops:1", "src_mes:Stops:2", "src_mes:Stops:4", "src_mes:Stops:6"}}
    assert r.lineage.exact


def test_group_lineage_honours_having_and_limit(ex: SqlExecutor) -> None:
    r = ex.execute("SELECT coalesce(d.line_id, e.line_id) AS line, sum(d.duration_min) AS total FROM main.downtime_event d "
                   "LEFT JOIN main.equipment e ON e.equipment_id = d.equipment_id WHERE NOT d._is_duplicate "
                   "AND d.category = 'unplanned' GROUP BY 1 ORDER BY total DESC LIMIT 1")
    assert r.rows == [["L3", 240.0]]
    lin = _lin(r)
    assert lin["main.downtime_event"] == {"src_mes:Stops:6"}
    assert lin["main.equipment"] == {"src_master:Assets:4"}
    r = ex.execute("SELECT equipment_id, count(*) AS n FROM main.downtime_event WHERE NOT _is_duplicate "
                   "GROUP BY equipment_id HAVING count(*) > 1")
    assert r.rows == [["E1", 2]]
    assert _lin(r) == {"main.downtime_event": {"src_mes:Stops:1", "src_mes:Stops:4"}}


def test_cte_lineage_traced_through(ex: SqlExecutor) -> None:
    r = ex.execute("WITH x AS (SELECT * FROM main.failure WHERE severity = 'high') SELECT count(*) AS n FROM x")
    assert r.rows == [[2]]
    assert _lin(r) == {"main.failure": {"src_cmms:-:1", "src_cmms:-:3"}}


def test_distinct_and_union_lineage(ex: SqlExecutor) -> None:
    r = ex.execute("SELECT DISTINCT product_id FROM main.sales_order WHERE ship_date > due_date")
    assert r.rows == [["P1"]] and _lin(r) == {"main.sales_order": {"src_erp2:Orders:2"}}
    r = ex.execute("SELECT order_id FROM main.sales_order WHERE order_id = 'O1' UNION ALL SELECT run_id FROM main.production_run WHERE run_id = 'R3'")
    assert _lin(r) == {"main.sales_order": {"src_erp2:Orders:1"}, "main.production_run": {"src_mes:Runs:3"}}
    assert not r.lineage.exact  # set operations are traced per branch


def test_lineage_unsupported_for_generators(ex: SqlExecutor) -> None:
    r = ex.execute("SELECT count(*) FROM range(5)")
    assert r.ok and r.rows == [[5]]
    assert r.lineage is not None and not r.lineage.supported


def test_rejected_query_not_executed(ex: SqlExecutor) -> None:
    r = ex.execute("DROP TABLE main.line")
    assert not r.ok and r.error.code == "NOT_SELECT" and r.sql is None


def test_execution_error_is_reported(ex: SqlExecutor) -> None:
    r = ex.execute("SELECT CAST(name AS INTEGER) FROM main.line")
    assert not r.ok and r.error.code == "EXECUTION_ERROR"


def test_timeout_interrupts_long_query(canonical_db: Path) -> None:  # noqa: F811
    slow = SqlExecutor.from_path(canonical_db, timeout_s=0.3)
    t0 = time.perf_counter()
    r = slow.execute("SELECT count(*) FROM range(1000000000000) a, range(1000) b", with_lineage=False)
    assert time.perf_counter() - t0 < 5
    assert not r.ok and r.error.code == "TIMEOUT"


def test_run_with_timeout_raises(canonical_db: Path) -> None:  # noqa: F811
    con = connect_readonly(canonical_db)
    try:
        with pytest.raises(QueryTimeout):
            run_with_timeout(con, "SELECT count(*) FROM range(1000000000000) a, range(1000) b", timeout_s=0.2)
        assert run_with_timeout(con, "SELECT 42", timeout_s=1)[1] == [(42,)]  # connection still usable
    finally:
        con.close()


def test_row_cap_truncates(canonical_db: Path) -> None:  # noqa: F811
    small = SqlExecutor.from_path(canonical_db, max_rows=3, guard_config=GuardConfig(max_rows=3))
    r = small.execute("SELECT * FROM main.downtime_event", with_lineage=False)
    assert r.ok and r.row_count == 3 and r.truncated


def test_connection_is_readonly_even_without_guard(canonical_db: Path) -> None:  # noqa: F811
    con = connect_readonly(canonical_db)
    try:
        with pytest.raises(duckdb.Error):
            con.execute("SELECT * FROM read_csv('/etc/passwd')").fetchall()
        with pytest.raises(duckdb.Error):
            con.execute("DELETE FROM main.line")
    finally:
        con.close()


def test_shared_connection_mode(canonical_db: Path) -> None:  # noqa: F811
    con = connect_readonly(canonical_db)
    try:
        r = SqlExecutor(con).execute("SELECT count(*) AS n FROM main.line")
        assert r.rows == [[3]]
        assert con.execute("SELECT 1").fetchone() == (1,)  # not closed by the executor
    finally:
        con.close()


def test_run_sql_tool_ok_and_rejected(canonical_db: Path) -> None:  # noqa: F811
    ex = SqlExecutor.from_path(canonical_db)
    tr = run_sql_tool(ex, "SELECT line_id, count(*) AS n FROM main.equipment GROUP BY line_id ORDER BY line_id", "assets per line")
    assert tr.status == "ok" and tr.data["rows"] == [["L1", 2], ["L2", 1], ["L3", 1]]
    kinds = [e.kind for e in tr.evidence]
    assert kinds[0] == EvidenceKind.sql and EvidenceKind.record in kinds
    rec = next(e for e in tr.evidence if e.kind == EvidenceKind.record)
    assert rec.table == "main.equipment" and len(rec.record_ids) == 4
    bad = run_sql_tool(ex, "SELECT * FROM read_csv('/etc/passwd')", "attack")
    assert bad.status == "rejected" and bad.data["errors"][0]["code"] == "FORBIDDEN_FUNCTION"


def test_run_sql_tool_accepts_context_with_connect(canonical_db: Path) -> None:  # noqa: F811
    class Ctx:
        version = "v1"

        def connect(self) -> duckdb.DuckDBPyConnection:
            return connect_readonly(canonical_db)

    tr = run_sql_tool(Ctx(), "SELECT count(*) AS n FROM main.failure", "count failures")
    assert tr.status == "ok" and tr.data["rows"] == [[4]]


# ---- review fixes: bounded result size, one shared deadline for query + lineage ------------------


def test_long_cells_are_clipped_and_previews_stay_small(ex: SqlExecutor) -> None:
    r = ex.execute("SELECT repeat('x', 200000) AS blob FROM range(12)")
    assert r.ok and r.row_count == 12 and r.cells_clipped == 12
    assert all(len(row[0]) < ex.max_cell_chars + 40 and "truncated" in row[0] for row in r.rows)
    assert len(r.evidence.model_dump_json()) < 20 * ex.preview_cell_chars * ex.preview_rows
    tr = run_sql_tool(ex, "SELECT repeat('x', 200000) AS blob FROM range(3)")
    assert any("cut to" in w for w in tr.warnings)


def test_total_result_bytes_are_capped(canonical_db: Path) -> None:  # noqa: F811
    small = SqlExecutor.from_path(canonical_db, timeout_s=5.0, max_rows=1000, max_result_bytes=50_000)
    r = small.execute("SELECT repeat('y', 3000) AS t FROM range(200)", with_lineage=False)
    assert r.ok and r.truncated and r.bytes_truncated and 10 <= r.row_count < 200
    tr = run_sql_tool(small, "SELECT repeat('y', 3000) AS t FROM range(200)", with_lineage=False)
    assert any("size cap" in w for w in tr.warnings)


def test_raw_fetch_is_bounded_even_when_cells_are_clipped(canonical_db: Path) -> None:  # noqa: F811
    big = SqlExecutor.from_path(canonical_db, timeout_s=10.0)
    r = big.execute("SELECT repeat('x', 10000000) AS blob FROM range(40)", with_lineage=False)
    assert r.ok and r.bytes_truncated and r.row_count < 10
    assert len(r.evidence.model_dump_json()) < 10_000


def test_lineage_shares_the_query_deadline_and_reports_failure(ex: SqlExecutor, monkeypatch) -> None:
    import nexus.sql.executor as mod

    real = mod.run_with_timeout
    budgets: list[float] = []

    def fake(con, sql, params=None, timeout_s=10.0, **kw):
        budgets.append(timeout_s)
        if "__total" in sql:                       # every lineage branch "times out"
            time.sleep(0.05)
            raise QueryTimeout(f"query exceeded {timeout_s:g}s and was interrupted")
        return real(con, sql, params, timeout_s, **kw)

    monkeypatch.setattr(mod, "run_with_timeout", fake)
    sql = ("SELECT line_id, count(*) AS n FROM main.downtime_event GROUP BY line_id UNION ALL "
           "SELECT line_id, count(*) AS n FROM main.production_run GROUP BY line_id")
    r = ex.execute(sql)
    assert r.ok and r.lineage.status == "failed" and not r.lineage.exact
    assert budgets[0] == ex.timeout_s and all(b < ex.timeout_s for b in budgets[1:])
    assert budgets[1:] == sorted(budgets[1:], reverse=True)     # one deadline, shrinking budget
    budgets.clear()
    tr = run_sql_tool(ex, sql)
    joined = " ".join(tr.warnings)
    assert "lineage failed" in joined and "NOT a complete" in joined and "superset of contributing" not in joined
    assert tr.evidence[0].inputs["lineage_status"] == "failed"


def test_lineage_skipped_when_query_used_the_budget(canonical_db: Path, monkeypatch) -> None:  # noqa: F811
    import nexus.sql.executor as mod

    tight = SqlExecutor.from_path(canonical_db, timeout_s=1.0, min_lineage_budget_s=0.5)
    real = mod.run_with_timeout

    def slow(con, sql, params=None, timeout_s=10.0, **kw):
        out = real(con, sql, params, timeout_s, **kw)
        time.sleep(0.6)
        return out

    monkeypatch.setattr(mod, "run_with_timeout", slow)
    r = tight.execute("SELECT count(*) FROM main.downtime_event")
    assert r.ok and r.lineage.status == "skipped" and r.total_ms >= 600
