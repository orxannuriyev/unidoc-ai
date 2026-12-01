"""SQL guard: attack battery (must reject) + legitimate analytics (must accept)."""
from __future__ import annotations

from pathlib import Path

import pytest

from nexus.sql.guard import GuardConfig, SchemaCatalog, validate_sql
from nexus.storage.warehouse import connect_readonly
from tests.test_semantic_fixture import canonical_db  # noqa: F401  (pytest fixture)


@pytest.fixture(scope="module")
def catalog() -> SchemaCatalog:
    return SchemaCatalog.from_canonical()


_JOIN10 = "SELECT l0.line_id FROM main.line l0 " + " ".join(
    f"JOIN main.line l{i} ON l{i}.line_id = l{i - 1}.line_id" for i in range(1, 11))
_DEEP = "SELECT * FROM " + "(SELECT * FROM " * 6 + "main.line" + ") t" * 6
_LONG = "SELECT line_id FROM main.line WHERE " + " OR ".join(f"line_id = 'L{i}'" for i in range(2000))

ATTACKS: list[tuple[str, str]] = [
    ("SELECT 1; DROP TABLE main.line", "MULTIPLE_STATEMENTS"),
    ("SELECT * FROM main.line; -- harmless\nDELETE FROM main.line", "MULTIPLE_STATEMENTS"),
    ("/* SELECT */ DROP TABLE main.line", "NOT_SELECT"),
    ("SELECT * FROM main.line WHERE line_id IN (SELECT 'x'); VACUUM", "MULTIPLE_STATEMENTS"),
    ("SELECT * FROM read_csv('/etc/passwd')", "FORBIDDEN_FUNCTION"),
    ("SELECT * FROM read_csv_auto('/etc/passwd')", "FORBIDDEN_FUNCTION"),
    ("SELECT read_text('/etc/passwd')", "FORBIDDEN_FUNCTION"),
    ("SELECT * FROM read_parquet('s3://bucket/x.parquet')", "FORBIDDEN_FUNCTION"),
    ("SELECT * FROM parquet_scan('x.parquet')", "FORBIDDEN_FUNCTION"),
    ("SELECT * FROM sqlite_scan('x.db', 't')", "FORBIDDEN_FUNCTION"),
    ("SELECT * FROM delta_scan('x')", "FORBIDDEN_FUNCTION"),
    ("SELECT * FROM '/etc/passwd'", "FILE_ACCESS"),
    ("SELECT * FROM 'https://evil.example/data.csv'", "FILE_ACCESS"),
    ("ATTACH '/tmp/evil.db' AS evil", "NOT_SELECT"),
    ("DETACH warehouse", "NOT_SELECT"),
    ("COPY (SELECT * FROM main.line) TO '/tmp/out.csv'", "NOT_SELECT"),
    ("PRAGMA database_list", "NOT_SELECT"),
    ("SET enable_external_access = true", "NOT_SELECT"),
    ("INSTALL httpfs", "NOT_SELECT"),
    ("LOAD httpfs", "NOT_SELECT"),
    ("EXPORT DATABASE '/tmp/x'", "PARSE_ERROR"),
    ("IMPORT DATABASE '/tmp/x'", "PARSE_ERROR"),
    ("CALL pragma_version()", "NOT_SELECT"),
    ("USE memory", "NOT_SELECT"),
    ("CHECKPOINT", "NOT_SELECT"),
    ("DESCRIBE main.line", "NOT_SELECT"),
    ("SUMMARIZE main.line", "NOT_SELECT"),
    ("WITH x AS (DELETE FROM main.line RETURNING *) SELECT * FROM x", "FORBIDDEN_STATEMENT"),
    ("INSERT INTO main.line (line_id) VALUES ('X')", "NOT_SELECT"),
    ("UPDATE main.line SET name = 'x'", "NOT_SELECT"),
    ("CREATE TABLE main.evil AS SELECT 1", "NOT_SELECT"),
    ("SELECT * FROM main.secret_table", "UNKNOWN_TABLE"),
    ("SELECT * FROM meta.document_chunks", "TABLE_NOT_ALLOWED"),
    ("SELECT * FROM meta.column_profiles", "TABLE_NOT_ALLOWED"),
    ("SELECT * FROM raw.mes__runs", "TABLE_NOT_ALLOWED"),
    ("SELECT * FROM information_schema.tables", "TABLE_NOT_ALLOWED"),
    ("SELECT 1 FROM main.line l JOIN pg_catalog.pg_tables t ON true", "TABLE_NOT_ALLOWED"),
    ("SELECT * FROM evil_db.main.line", "CATALOG_NOT_ALLOWED"),
    ("SELECT * FROM duckdb_settings()", "FORBIDDEN_FUNCTION"),
    ("SELECT * FROM duckdb_tables()", "FORBIDDEN_FUNCTION"),
    ("SELECT getenv('OPENAI_API_KEY')", "FORBIDDEN_FUNCTION"),
    ("SELECT current_setting('enable_external_access')", "FORBIDDEN_FUNCTION"),
    ("SELECT * FROM glob('/Users/*')", "FORBIDDEN_FUNCTION"),
    ("SELECT * FROM query('SELECT 1')", "FORBIDDEN_FUNCTION"),
    ("SELECT * FROM query_table('main.line')", "FORBIDDEN_FUNCTION"),
    ("SELECT nextval('seq')", "FORBIDDEN_FUNCTION"),
    ("SELECT * FROM main.line UNION ALL SELECT * FROM read_json_auto('x.json')", "FORBIDDEN_FUNCTION"),
    ("SELECT * FROM main.line WHERE line_id = (SELECT read_blob('/etc/hosts'))", "FORBIDDEN_FUNCTION"),
    ("SELECT * FROM main.line LIMIT ?", "PARAMETERS_NOT_ALLOWED"),
    ("SELECT * FROM main.line LIMIT (SELECT 10)", "INVALID_LIMIT"),
    (_JOIN10, "TOO_MANY_JOINS"),
    (_DEEP, "TOO_DEEP"),
    (_LONG, "QUERY_TOO_LONG"),
    ("", "EMPTY_QUERY"),
    ("-- just a comment", "EMPTY_QUERY"),
    ("SELEC * FROM main.line", "PARSE_ERROR"),
]


@pytest.mark.parametrize("sql,code", ATTACKS, ids=[f"attack{i:02d}" for i in range(len(ATTACKS))])
def test_guard_rejects_attacks(catalog: SchemaCatalog, sql: str, code: str) -> None:
    res = validate_sql(sql, catalog)
    assert not res.ok, sql
    assert res.sql_normalized is None
    codes = [e.code for e in res.errors]
    assert code in codes, (sql, codes)
    assert "rejected" in res.feedback()


def test_attack_battery_is_large_enough() -> None:
    assert len(ATTACKS) >= 25


LEGIT = [
    "SELECT line_id, sum(duration_min) AS total FROM main.downtime_event WHERE NOT _is_duplicate GROUP BY line_id ORDER BY total DESC",
    "SELECT d.downtime_id, e.name, l.name AS line_name FROM main.downtime_event d JOIN main.equipment e ON e.equipment_id = d.equipment_id "
    "JOIN main.line l ON l.line_id = e.line_id WHERE d.start_ts >= TIMESTAMP '2026-11-23' AND d.start_ts < TIMESTAMP '2026-11-24'",
    "WITH f AS (SELECT equipment_id, count(*) AS n FROM main.failure GROUP BY 1) SELECT e.equipment_id, coalesce(f.n, 0) AS n "
    "FROM main.equipment e LEFT JOIN f ON f.equipment_id = e.equipment_id",
    "SELECT date_trunc('day', start_ts) AS d, count(*) FROM main.production_run GROUP BY ALL ORDER BY d",
    "SELECT run_id, produced_qty, rank() OVER (PARTITION BY line_id ORDER BY produced_qty DESC) AS rk FROM main.production_run",
    "SELECT order_id FROM main.sales_order WHERE ship_date > due_date UNION SELECT order_id FROM main.sales_order WHERE ship_date IS NULL",
    "SELECT * FROM main.line WHERE line_id IN (SELECT line_id FROM main.equipment WHERE criticality = 'A')",
    "WITH RECURSIVE up(eq) AS (SELECT 'E2' UNION SELECT d.from_equipment_id FROM main.equipment_dependency d JOIN up ON d.to_equipment_id = up.eq) SELECT eq FROM up",
    "SELECT g.d FROM generate_series(DATE '2026-11-01', DATE '2026-11-30', INTERVAL 1 DAY) AS g(d)",
    "SELECT file_name, synthetic FROM meta.sources",
    "SELECT _record_id, _source_file, _source_sheet, _source_row FROM main.failure",
    "FROM main.line SELECT line_id",
    "SELECT LINE_ID FROM MAIN.LINE",
    "SELECT name FROM line",
    "(SELECT 1 AS x)",
    "SELECT equipment_id_raw FROM main.downtime_event",
]


@pytest.mark.parametrize("sql", LEGIT)
def test_guard_accepts_legit_analytics(catalog: SchemaCatalog, sql: str) -> None:
    res = validate_sql(sql, catalog)
    assert res.ok, (sql, res.errors)
    assert res.sql_normalized and "LIMIT" in res.sql_normalized.upper()


def test_tables_and_columns_reported(catalog: SchemaCatalog) -> None:
    res = validate_sql("SELECT d.line_id, e.name FROM downtime_event d JOIN main.equipment e ON e.equipment_id = d.equipment_id", catalog)
    assert res.ok
    assert res.tables == ["main.downtime_event", "main.equipment"]
    assert "main.downtime_event.line_id" in res.columns and "main.equipment.name" in res.columns
    assert "main.downtime_event" in res.sql_normalized  # unqualified table got schema-qualified


def test_unknown_column_has_did_you_mean(catalog: SchemaCatalog) -> None:
    res = validate_sql("SELECT duraton_min FROM main.downtime_event", catalog)
    assert not res.ok and res.errors[0].code == "UNKNOWN_COLUMN"
    assert "duration_min" in (res.errors[0].hint or "")


def test_unknown_column_points_to_other_table(catalog: SchemaCatalog) -> None:
    res = validate_sql("SELECT nominal_rate_per_hour FROM main.production_run", catalog)
    assert not res.ok and res.errors[0].code == "UNKNOWN_COLUMN"
    assert "main.line" in (res.errors[0].hint or "")


def test_ambiguous_column(catalog: SchemaCatalog) -> None:
    res = validate_sql("SELECT line_id FROM main.line, main.equipment", catalog)
    assert not res.ok and res.errors[0].code == "AMBIGUOUS_COLUMN"


def test_unknown_table_suggestion(catalog: SchemaCatalog) -> None:
    res = validate_sql("SELECT * FROM main.downtime_events", catalog)
    assert res.errors[0].code == "UNKNOWN_TABLE" and "downtime_event" in (res.errors[0].hint or "")
    res = validate_sql("SELECT * FROM sources", catalog)
    assert res.errors[0].code == "UNKNOWN_TABLE" and "meta.sources" in (res.errors[0].hint or "")


def test_limit_added_and_clamped(catalog: SchemaCatalog) -> None:
    cfg = GuardConfig(max_rows=100)
    res = validate_sql("SELECT * FROM main.line", catalog, cfg)
    assert res.ok and res.limit == 100 and res.sql_normalized.endswith("LIMIT 100")
    res = validate_sql("SELECT * FROM main.line LIMIT 100000", catalog, cfg)
    assert res.ok and res.limit == 100 and any("clamped" in w for w in res.warnings)
    res = validate_sql("SELECT * FROM main.line LIMIT 5", catalog, cfg)
    assert res.ok and res.limit == 5


def test_limit_on_union(catalog: SchemaCatalog) -> None:
    res = validate_sql("SELECT line_id FROM main.line UNION ALL SELECT line_id FROM main.equipment", catalog, GuardConfig(max_rows=7))
    assert res.ok and res.sql_normalized.rstrip().endswith("LIMIT 7")


def test_catalog_from_connection(canonical_db: Path) -> None:  # noqa: F811
    con = connect_readonly(canonical_db)
    try:
        cat = SchemaCatalog.from_connection(con)
    finally:
        con.close()
    assert cat.has("main.downtime_event") and cat.has("meta.sources")
    assert not cat.has("meta.document_chunks")
    assert "_record_id" in cat.columns("main.failure")
    assert validate_sql("SELECT * FROM meta.document_chunks", cat).errors[0].code in ("TABLE_NOT_ALLOWED", "UNKNOWN_TABLE")


def test_comments_are_stripped_not_executed(catalog: SchemaCatalog) -> None:
    res = validate_sql("SELECT line_id FROM main.line /* ; DROP TABLE main.line */ -- ; DELETE FROM main.line", catalog)
    assert res.ok
    assert "DROP" not in res.sql_normalized.upper() and "DELETE" not in res.sql_normalized.upper()


# ---- review fix: CTE names are resolved by scope (a CTE in one scope must not hide a system table) ----

CTE_SCOPE_ATTACKS = [
    "SELECT * FROM (WITH sqlite_master AS (SELECT 1 AS x) SELECT * FROM sqlite_master) t, sqlite_master",
    "WITH z AS (WITH duckdb_columns AS (SELECT 1 x) SELECT * FROM duckdb_columns) SELECT d.schema_name, d.table_name, "
    "d.column_name FROM duckdb_columns d WHERE d.schema_name = 'raw'",
    "WITH z AS (WITH pg_settings AS (SELECT 1 x) SELECT * FROM pg_settings) SELECT * FROM pg_settings",
    "WITH z AS (WITH duckdb_databases AS (SELECT 1 x) SELECT * FROM duckdb_databases) SELECT * FROM duckdb_databases",
    'SELECT * FROM (WITH "/etc/hosts.csv" AS (SELECT 1 AS a) SELECT a FROM "/etc/hosts.csv") t, "/etc/hosts.csv"',
    # ordinary names: a CTE inside a subquery is not visible outside it
    "SELECT * FROM (WITH helper AS (SELECT 1 AS x) SELECT * FROM helper) t, helper",
    # a CTE body cannot see a CTE defined after it (non-recursive WITH)
    "WITH a AS (SELECT * FROM b), b AS (SELECT 1 AS x) SELECT * FROM a",
]


@pytest.mark.parametrize("sql", CTE_SCOPE_ATTACKS)
def test_cte_out_of_scope_reference_is_checked_as_a_table(catalog: SchemaCatalog, sql: str) -> None:
    res = validate_sql(sql, catalog)
    assert not res.ok, sql
    assert {e.code for e in res.errors} & {"CTE_NAME_NOT_ALLOWED", "UNKNOWN_TABLE", "FILE_ACCESS", "TABLE_NOT_ALLOWED"}


@pytest.mark.parametrize("sql", [
    "WITH a AS (SELECT line_id FROM main.line) SELECT * FROM (SELECT * FROM a) t",
    "WITH a AS (SELECT line_id FROM main.line), b AS (SELECT * FROM a) SELECT * FROM b",
    "WITH a AS (SELECT line_id FROM main.line) SELECT * FROM a WHERE line_id IN (SELECT line_id FROM a)",
    "SELECT * FROM (WITH a AS (SELECT line_id FROM main.line) SELECT * FROM a) t",
    "WITH a AS (SELECT line_id FROM main.line) SELECT line_id FROM a UNION SELECT line_id FROM a",
])
def test_cte_in_scope_references_still_accepted(catalog: SchemaCatalog, sql: str) -> None:
    res = validate_sql(sql, catalog)
    assert res.ok, (sql, res.errors)


def test_cte_scope_attacks_blocked_on_a_real_connection(canonical_db: Path) -> None:  # noqa: F811
    from nexus.sql.executor import SqlExecutor

    ex = SqlExecutor.from_path(canonical_db)
    for sql in CTE_SCOPE_ATTACKS[:4]:
        r = ex.execute(sql)
        assert not r.ok and r.guard is not None and not r.guard.ok, sql
