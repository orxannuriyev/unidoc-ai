"""SQL guard: AST-level validation of (LLM-)generated SQL before it touches the warehouse.

Defence in depth (ARCHITECTURE.md §3): the *connection* is already read-only with
external access disabled and its configuration locked. This guard is the first,
semantic line of defence and also the source of machine-readable feedback that lets
a Text-to-SQL loop self-correct:

* exactly one statement, and it must be a query (``SELECT`` / ``WITH`` / set operation);
* no DDL / DML / ``ATTACH`` / ``COPY`` / ``PRAGMA`` / ``SET`` / ``INSTALL`` / ``LOAD`` /
  ``EXPORT`` / ``IMPORT`` / ``CALL`` / ``DESCRIBE`` ... anywhere in the tree (also not
  inside CTEs, e.g. ``WITH x AS (DELETE ... RETURNING *)``);
* table allowlist: canonical ``main.*`` tables plus explicitly whitelisted ``meta.*``
  tables; ``raw.*``, ``information_schema``, catalogs and file paths are rejected;
* no table functions except a tiny set of harmless generators (``range``,
  ``generate_series``, ``unnest``), and no file / network / environment / metadata
  functions (``read_csv*``, ``read_parquet``, ``glob``, ``getenv``, ``query``,
  ``*_scan``, ``duckdb_*``, ``pragma_*`` ...);
* every referenced column must exist (via SQLGlot's qualifier) — unknown columns come
  back with "did you mean" hints and the tables that *do* have that column;
* bounded complexity (length, joins, nesting depth, set operations, CTE count);
* the outermost ``LIMIT`` is enforced / clamped to ``max_rows``.

Comments are discarded by the parser, so DDL "hidden" in comments never executes and
stacked statements are detected structurally (``sqlglot.parse`` returns >1 statement).

Public API::

    catalog = SchemaCatalog.from_canonical()          # or SchemaCatalog.from_connection(con)
    res = validate_sql("SELECT ...", catalog)
    if res.ok: run(res.sql_normalized) else: feed res.feedback() back to the LLM
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Iterable

import sqlglot
from pydantic import BaseModel, Field
from rapidfuzz import fuzz, process
from sqlglot import exp
from sqlglot.errors import OptimizeError, ParseError, SqlglotError
from sqlglot.optimizer.qualify import qualify

__all__ = [
    "DIALECT",
    "DEFAULT_ALLOWED_META_TABLES",
    "META_TABLE_COLUMNS",
    "GuardConfig",
    "GuardIssue",
    "GuardResult",
    "SchemaCatalog",
    "validate_sql",
]

DIALECT = "duckdb"

# SQLGlot logs a warning when it falls back to a generic Command; that is expected
# for hostile input and handled below, so keep the logs quiet.
logging.getLogger("sqlglot").setLevel(logging.ERROR)

# --------------------------------------------------------------------------- catalog

#: Columns of the ``meta.*`` tables (ARCHITECTURE.md §3 CONTRACT). Used when the catalog
#: is built from the canonical schema instead of a live connection.
META_TABLE_COLUMNS: dict[str, dict[str, str]] = {
    "meta.sources": {
        "source_id": "VARCHAR", "file_name": "VARCHAR", "kind": "VARCHAR", "sha256": "VARCHAR",
        "rows": "BIGINT", "sheets": "VARCHAR", "ingested_at": "TIMESTAMP", "synthetic": "BOOLEAN",
    },
    "meta.column_profiles": {
        "source_id": "VARCHAR", "sheet": "VARCHAR", "column": "VARCHAR", "inferred_type": "VARCHAR",
        "null_pct": "DOUBLE", "distinct": "BIGINT", "examples": "VARCHAR", "stats_json": "VARCHAR",
    },
    "meta.column_mappings": {
        "source_id": "VARCHAR", "sheet": "VARCHAR", "source_column": "VARCHAR", "canonical_table": "VARCHAR",
        "canonical_column": "VARCHAR", "method": "VARCHAR", "score": "DOUBLE", "status": "VARCHAR",
    },
    "meta.entity_aliases": {
        "entity_type": "VARCHAR", "alias": "VARCHAR", "canonical_id": "VARCHAR", "method": "VARCHAR",
        "score": "DOUBLE", "status": "VARCHAR", "evidence": "VARCHAR",
    },
    "meta.quality_issues": {
        "source_id": "VARCHAR", "sheet": "VARCHAR", "row": "BIGINT", "column": "VARCHAR",
        "issue_type": "VARCHAR", "detail": "VARCHAR", "severity": "VARCHAR",
    },
    "meta.relationships": {
        "from_table": "VARCHAR", "from_column": "VARCHAR", "to_table": "VARCHAR", "to_column": "VARCHAR",
        "coverage": "DOUBLE", "method": "VARCHAR",
    },
    "meta.document_chunks": {
        "chunk_id": "VARCHAR", "doc_id": "VARCHAR", "source_file": "VARCHAR", "page": "BIGINT",
        "section": "VARCHAR", "lang": "VARCHAR", "text": "VARCHAR",
    },
    "meta.build_info": {"key": "VARCHAR", "value": "VARCHAR"},
}

#: meta tables generated SQL may read by default. ``document_chunks`` (untrusted free text,
#: served by the document index instead) and ``column_profiles`` are deliberately excluded.
DEFAULT_ALLOWED_META_TABLES: tuple[str, ...] = (
    "meta.sources",
    "meta.column_mappings",
    "meta.entity_aliases",
    "meta.quality_issues",
    "meta.relationships",
    "meta.build_info",
)


@dataclass
class SchemaCatalog:
    """Allowed tables and their columns, keyed by ``"<schema>.<table>"`` (lower-case)."""

    tables: dict[str, dict[str, str]] = field(default_factory=dict)

    # ---- constructors ------------------------------------------------------------
    @classmethod
    def from_canonical(
        cls,
        schema: Any = None,
        allowed_meta_tables: Iterable[str] = DEFAULT_ALLOWED_META_TABLES,
    ) -> "SchemaCatalog":
        """Catalog from ``canonical_schema.yaml`` (+ lineage/raw columns) and the meta contract."""
        if schema is None:
            from nexus.semantic.layer import load_canonical_schema

            schema = load_canonical_schema()
        tables: dict[str, dict[str, str]] = {}
        for name, t in schema.tables.items():
            tables[f"main.{name}"] = {c: typ for c, typ in t.ddl_columns()}
        for mt in allowed_meta_tables:
            mt = mt.lower()
            if mt in META_TABLE_COLUMNS:
                tables[mt] = dict(META_TABLE_COLUMNS[mt])
        return cls(tables)

    @classmethod
    def from_connection(
        cls,
        con: Any,
        allowed_meta_tables: Iterable[str] = DEFAULT_ALLOWED_META_TABLES,
        main_tables: Iterable[str] | None = None,
    ) -> "SchemaCatalog":
        """Catalog introspected from a live DuckDB connection.

        All ``main.*`` tables are allowed (optionally restricted to ``main_tables``); only
        whitelisted ``meta.*`` tables are included. Other schemas (``raw``, ...) never are.
        """
        allowed_meta = {m.lower() for m in allowed_meta_tables}
        only_main = {t.lower() for t in main_tables} if main_tables is not None else None
        rows = con.execute(
            "SELECT table_schema, table_name, column_name, data_type FROM information_schema.columns "
            "WHERE table_schema IN ('main', 'meta') ORDER BY table_schema, table_name, ordinal_position"
        ).fetchall()
        tables: dict[str, dict[str, str]] = {}
        for sch, tbl, col, typ in rows:
            key = f"{sch}.{tbl}".lower()
            if sch == "main" and only_main is not None and tbl.lower() not in only_main:
                continue
            if sch == "meta" and key not in allowed_meta:
                continue
            tables.setdefault(key, {})[col.lower()] = str(typ)
        return cls(tables)

    # ---- queries -------------------------------------------------------------------
    def has(self, qualified: str) -> bool:
        return qualified.lower() in self.tables

    def columns(self, qualified: str) -> dict[str, str]:
        return self.tables.get(qualified.lower(), {})

    def table_names(self) -> list[str]:
        return sorted(self.tables)

    def tables_with_column(self, column: str) -> list[str]:
        c = column.lower()
        return sorted(t for t, cols in self.tables.items() if c in cols)

    def sqlglot_schema(self) -> dict[str, dict[str, dict[str, str]]]:
        out: dict[str, dict[str, dict[str, str]]] = {}
        for key, cols in self.tables.items():
            sch, tbl = key.split(".", 1)
            out.setdefault(sch, {})[tbl] = dict(cols)
        return out


# --------------------------------------------------------------------------- config & result


@dataclass
class GuardConfig:
    max_rows: int = 5000           # outermost LIMIT is added / clamped to this
    max_length: int = 10_000       # characters
    max_joins: int = 8
    max_depth: int = 4             # nesting of SELECTs (CTE bodies and subqueries count)
    max_set_ops: int = 8           # UNION / INTERSECT / EXCEPT operators
    max_ctes: int = 10
    allow_recursive_cte: bool = True   # useful for dependency graphs; bounded by the executor timeout
    allowed_catalogs: tuple[str, ...] = ()   # 3-part names are rejected unless listed
    validate_columns: bool = True
    allowed_table_functions: tuple[str, ...] = ("range", "generate_series", "unnest")


class GuardIssue(BaseModel):
    code: str
    message: str
    hint: str | None = None


class GuardResult(BaseModel):
    ok: bool
    sql_original: str
    sql_normalized: str | None = Field(default=None, description="validated SQL (DuckDB), with enforced LIMIT")
    errors: list[GuardIssue] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    tables: list[str] = Field(default_factory=list, description="schema-qualified base tables referenced")
    columns: list[str] = Field(default_factory=list, description="schema.table.column referenced")
    limit: int | None = None

    def feedback(self) -> str:
        """Compact, LLM-friendly description of what is wrong and how to fix it."""
        if self.ok:
            return "SQL is valid."
        lines = ["The SQL was rejected by the guard. Fix every error and return ONE read-only SELECT:"]
        for e in self.errors:
            lines.append(f"- [{e.code}] {e.message}" + (f" Hint: {e.hint}" if e.hint else ""))
        return "\n".join(lines)


# --------------------------------------------------------------------------- deny lists


def _node_types(*names: str) -> tuple[type, ...]:
    return tuple(getattr(exp, n) for n in names if isinstance(getattr(exp, n, None), type))


#: Any of these anywhere in the tree => reject.
_FORBIDDEN_NODES: tuple[type, ...] = _node_types(
    "Insert", "Update", "Delete", "Merge", "Create", "Drop", "Alter", "AlterTable", "AlterColumn",
    "TruncateTable", "Command", "Copy", "Attach", "Detach", "Pragma", "Set", "SetItem", "Use",
    "Install", "Describe", "Summarize", "Show", "Transaction", "Commit", "Rollback", "LoadData",
    "Into", "Cache", "Uncache", "Refresh", "Grant", "Revoke", "Analyze", "Export", "Kill",
    "Comment", "Load", "Call",
)

_ALLOWED_ROOTS: tuple[type, ...] = _node_types("Select", "Union", "Intersect", "Except", "SetOperation")
_SET_OPS: tuple[type, ...] = _node_types("Union", "Intersect", "Except")
_PARAM_NODES: tuple[type, ...] = _node_types("Placeholder", "Parameter")

#: exact function names (lower-case) that are never allowed
_DENY_FUNCS: frozenset[str] = frozenset(
    {
        "read_csv", "read_csv_auto", "read_parquet", "read_json", "read_json_auto", "read_json_objects",
        "read_json_objects_auto", "read_ndjson", "read_ndjson_auto", "read_ndjson_objects", "read_text",
        "read_blob", "read_xlsx", "glob", "getenv", "getvariable", "query", "query_table", "sniff_csv",
        "current_setting", "which_secret", "checkpoint", "force_checkpoint", "nextval", "currval",
        "load_extension", "install_extension", "http_get", "http_post", "http_head", "system",
        "shell", "sql_auto_complete", "test_all_types", "enable_logging", "disable_logging",
        "set_variable", "summary", "sqlite_attach", "postgres_attach", "mysql_attach",
        "postgres_query", "mysql_query", "postgres_execute", "mysql_execute", "export_database",
        "import_database", "copy_database", "make_secret", "create_secret", "drop_secret",
    }
)
_DENY_PREFIXES: tuple[str, ...] = (
    "read_", "duckdb_", "pragma_", "parquet_", "iceberg_", "delta_", "sqlite_", "postgres_", "mysql_",
    "http", "s3_", "azure_", "gcs_", "arrow_", "json_execute", "excel_", "st_read",
)
_DENY_SUFFIXES: tuple[str, ...] = ("_scan", "_attach", "_secret", "_secrets", "_metadata", "_query", "_execute")

_DENIED_SCHEMAS: frozenset[str] = frozenset({"raw", "information_schema", "pg_catalog", "temp", "system"})


def _func_names(node: exp.Expression) -> set[str]:
    names: set[str] = set()
    if isinstance(node, exp.Anonymous):
        names.add(str(node.name).lower())
    elif isinstance(node, exp.Func):
        try:
            names.add(node.sql_name().lower())
        except Exception:  # pragma: no cover - defensive
            pass
        names.add(type(node).__name__.lower())
    try:
        rendered = node.sql(DIALECT)
        head = rendered.split("(", 1)[0].strip().strip('"').lower()
        if head and re.fullmatch(r"[a-z_][a-z0-9_.]*", head):
            names.add(head.rsplit(".", 1)[-1])
    except Exception:  # pragma: no cover - defensive
        pass
    return {n for n in names if n}


def _is_denied_func(name: str) -> bool:
    return name in _DENY_FUNCS or name.startswith(_DENY_PREFIXES) or name.endswith(_DENY_SUFFIXES)


# --------------------------------------------------------------------------- validation


def _issue(code: str, message: str, hint: str | None = None) -> GuardIssue:
    return GuardIssue(code=code, message=message, hint=hint)


def _fail(sql: str, errors: list[GuardIssue], warnings: list[str] | None = None) -> GuardResult:
    return GuardResult(ok=False, sql_original=sql, errors=errors, warnings=warnings or [])


def _cte_names(root: exp.Expression) -> set[str]:
    return {str(c.alias).lower() for c in root.find_all(exp.CTE) if c.alias}


#: DuckDB / SQLite / Postgres-compat system objects a CTE name must never shadow (a CTE of that name
#: in one scope and an unqualified reference in another would otherwise reach the real system view)
_SYSTEM_OBJECT_RE = re.compile(r"^(sqlite_(master|schema|temp_master|temp_schema|sequence)|duckdb_\w*|pg_\w*|"
                               r"information_schema|pragma_\w*)$")


def _with_of(node: exp.Expression) -> exp.Expression | None:
    w = node.args.get("with") or node.args.get("with_")
    return w if isinstance(w, exp.With) else None


def _visible_cte(tbl: exp.Table, name: str) -> bool:
    """True when an unqualified table reference ``name`` resolves to a CTE visible at ``tbl``.

    Scoping follows SQL: a WITH clause is visible inside the query that owns it (including nested
    subqueries); inside a CTE body only the CTEs defined before it in the same WITH are visible
    (plus itself when the WITH is RECURSIVE). A CTE defined inside one subquery is NOT visible in a
    sibling or outer scope — there DuckDB would resolve the name to a real (system) table.
    """
    child: exp.Expression = tbl
    node = tbl.parent
    while node is not None:
        if isinstance(node, exp.With):
            ctes = list(node.expressions)
            if isinstance(child, exp.CTE) and child in ctes:
                i = next(k for k, c in enumerate(ctes) if c is child)
                visible = ctes[: i + 1] if node.args.get("recursive") else ctes[:i]
            else:
                visible = ctes
            if any(str(c.alias).lower() == name for c in visible if c.alias):
                return True
        else:
            w = _with_of(node)
            if w is not None and child is not w:
                if any(str(c.alias).lower() == name for c in w.expressions if c.alias):
                    return True
        child, node = node, node.parent
    return False


def _select_depth(node: exp.Expression) -> int:
    depth = 0
    cur = node.parent
    while cur is not None:
        if isinstance(cur, exp.Select):
            depth += 1
        cur = cur.parent
    return depth + 1


def _suggest(name: str, candidates: Iterable[str], limit: int = 3, cutoff: float = 60.0) -> list[str]:
    cands = sorted(set(candidates))
    if not cands:
        return []
    return [m for m, score, _ in process.extract(name, cands, scorer=fuzz.WRatio, limit=limit) if score >= cutoff]


def validate_sql(sql: str, catalog: SchemaCatalog | None = None, config: GuardConfig | None = None) -> GuardResult:
    """Validate ``sql`` against the read-only analytics policy. Never raises for bad input."""
    cfg = config or GuardConfig()
    cat = catalog if catalog is not None else SchemaCatalog.from_canonical()
    warnings: list[str] = []
    text = sql if isinstance(sql, str) else ""

    # ---- 1. cheap lexical checks -------------------------------------------------------
    if not text.strip():
        return _fail(text, [_issue("EMPTY_QUERY", "The query is empty.", "Write one SELECT statement.")])
    if len(text) > cfg.max_length:
        return _fail(text, [_issue("QUERY_TOO_LONG", f"Query has {len(text)} characters; limit is {cfg.max_length}.",
                                   "Simplify the query (fewer CTEs/columns) or split the analysis into steps.")])
    if "\x00" in text:
        return _fail(text, [_issue("INVALID_CHARACTERS", "Query contains NUL bytes.")])

    # ---- 2. parse ---------------------------------------------------------------------
    try:
        statements = [s for s in sqlglot.parse(text, read=DIALECT) if s is not None]
    except ParseError as e:
        msg = str(e).splitlines()[0] if str(e) else "could not parse"
        return _fail(text, [_issue("PARSE_ERROR", f"SQL could not be parsed (DuckDB dialect): {msg}",
                                   "Use standard DuckDB SELECT syntax; only read-only queries are supported.")])
    except SqlglotError as e:  # pragma: no cover - other tokenizer errors
        return _fail(text, [_issue("PARSE_ERROR", f"SQL could not be parsed: {e}")])

    if not statements:
        return _fail(text, [_issue("EMPTY_QUERY", "No SQL statement found (only comments?).")])
    if len(statements) > 1:
        return _fail(text, [_issue("MULTIPLE_STATEMENTS", f"Found {len(statements)} statements; exactly one is allowed.",
                                   "Remove ';' separated extra statements. Return a single SELECT.")])

    root = statements[0]
    while isinstance(root, (exp.Subquery, exp.Paren)) and isinstance(root.this, exp.Expression):
        root = root.this  # "(SELECT ...)" -> SELECT ...

    errors: list[GuardIssue] = []

    # ---- 3. statement type / forbidden nodes ------------------------------------------
    if not isinstance(root, _ALLOWED_ROOTS):
        kind = type(root).__name__.upper()
        return _fail(text, [_issue("NOT_SELECT", f"Only SELECT queries are allowed (got {kind}).",
                                   "The warehouse is read-only: write a SELECT / WITH ... SELECT query.")])
    for node in root.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            errors.append(_issue("FORBIDDEN_STATEMENT",
                                 f"Forbidden operation {type(node).__name__.upper()} inside the query.",
                                 "Only read-only SELECT is allowed (no DDL/DML/ATTACH/COPY/PRAGMA/SET/INSTALL/LOAD)."))
        elif isinstance(node, _PARAM_NODES):
            errors.append(_issue("PARAMETERS_NOT_ALLOWED", "Bind parameters / placeholders are not supported.",
                                 "Inline literal values instead of ? or $name placeholders."))
    if errors:
        return _fail(text, _dedupe(errors))

    # ---- 4. complexity ----------------------------------------------------------------
    joins = list(root.find_all(exp.Join))
    if len(joins) > cfg.max_joins:
        errors.append(_issue("TOO_MANY_JOINS", f"Query has {len(joins)} joins; limit is {cfg.max_joins}.",
                             "Join only the tables needed for the answer; use the semantic layer's valid joins."))
    depth = max((_select_depth(s) for s in root.find_all(exp.Select)), default=1)
    if depth > cfg.max_depth:
        errors.append(_issue("TOO_DEEP", f"Subquery nesting depth {depth} exceeds {cfg.max_depth}.",
                             "Flatten nested subqueries into CTEs or joins."))
    n_set = sum(1 for _ in root.find_all(*_SET_OPS)) if _SET_OPS else 0
    if n_set > cfg.max_set_ops:
        errors.append(_issue("TOO_MANY_SET_OPS", f"Query has {n_set} UNION/INTERSECT/EXCEPT; limit is {cfg.max_set_ops}."))
    ctes = list(root.find_all(exp.CTE))
    if len(ctes) > cfg.max_ctes:
        errors.append(_issue("TOO_MANY_CTES", f"Query defines {len(ctes)} CTEs; limit is {cfg.max_ctes}."))
    if not cfg.allow_recursive_cte and any(w.args.get("recursive") for w in root.find_all(exp.With)):
        errors.append(_issue("RECURSIVE_CTE_NOT_ALLOWED", "Recursive CTEs are disabled."))

    # ---- 5. functions -----------------------------------------------------------------
    for fn in root.find_all(exp.Func):
        names = _func_names(fn)
        bad = sorted(n for n in names if _is_denied_func(n))
        if bad:
            errors.append(_issue("FORBIDDEN_FUNCTION", f"Function {bad[0]}() is not allowed.",
                                 "File, network, environment, settings and catalog-metadata functions are blocked; "
                                 "query the canonical tables instead."))

    # ---- 6. tables --------------------------------------------------------------------
    cte_names = _cte_names(root)
    for name in sorted(cte_names):
        if _SYSTEM_OBJECT_RE.match(name) or re.search(r"[/\\.:*~]", name):
            errors.append(_issue("CTE_NAME_NOT_ALLOWED", f"CTE name {name!r} shadows a system object or a file path.",
                                 "Give the CTE a plain descriptive name (e.g. daily_downtime)."))
    if errors:
        return _fail(text, _dedupe(errors))
    base_tables: list[str] = []
    allowed_tf = {f.lower() for f in cfg.allowed_table_functions}
    for tbl in list(root.find_all(exp.Table)):
        inner = tbl.this
        if isinstance(inner, exp.Func):
            names = _func_names(inner)
            if not names & allowed_tf or any(_is_denied_func(n) for n in names):
                nm = sorted(names)[0] if names else "?"
                errors.append(_issue("TABLE_FUNCTION_NOT_ALLOWED", f"Table function {nm}() is not allowed in FROM.",
                                     f"Only these generators are allowed: {', '.join(sorted(allowed_tf))}."))
            continue
        if not isinstance(inner, exp.Identifier) and not isinstance(inner, str):
            if inner is None:
                continue
            errors.append(_issue("UNSUPPORTED_FROM", f"Unsupported FROM item: {tbl.sql(DIALECT)[:80]}"))
            continue
        name = str(tbl.name).lower()
        db = str(tbl.args.get("db").name).lower() if tbl.args.get("db") else ""
        catalog_part = str(tbl.args.get("catalog").name).lower() if tbl.args.get("catalog") else ""

        if isinstance(inner, exp.Identifier) and inner.quoted and re.search(r"[/\\.:*~]", name):
            errors.append(_issue("FILE_ACCESS", f"Direct file / URL access is not allowed: {tbl.name!r}.",
                                 "Query canonical tables in schema main (e.g. main.production_run)."))
            continue
        if not db and not catalog_part and name in cte_names and _visible_cte(tbl, name):
            continue  # reference to a CTE in scope
        if catalog_part and catalog_part not in {c.lower() for c in cfg.allowed_catalogs}:
            errors.append(_issue("CATALOG_NOT_ALLOWED", f"Catalog-qualified name {tbl.sql(DIALECT)} is not allowed.",
                                 "Use schema.table, e.g. main.downtime_event."))
            continue
        schema_name = db or "main"
        qualified = f"{schema_name}.{name}"
        if schema_name in _DENIED_SCHEMAS:
            errors.append(_issue("TABLE_NOT_ALLOWED", f"Schema '{schema_name}' is not accessible ({qualified}).",
                                 "Use the canonical tables in schema main."))
            continue
        if not cat.has(qualified):
            if schema_name == "meta" and qualified in META_TABLE_COLUMNS:
                errors.append(_issue("TABLE_NOT_ALLOWED", f"Meta table {qualified} is not whitelisted for querying.",
                                     "Allowed meta tables: " + ", ".join(t for t in cat.table_names() if t.startswith("meta.")) + "."))
                continue
            sugg = _suggest(name, [t.split(".", 1)[1] for t in cat.table_names()])
            meta_hint = [t for t in cat.table_names() if t.endswith("." + name)]
            hint = None
            if meta_hint:
                hint = f"Did you mean {meta_hint[0]}? (schema-qualify it)"
            elif sugg:
                hint = "Did you mean: " + ", ".join(sugg) + "?"
            errors.append(_issue("UNKNOWN_TABLE", f"Table {qualified} does not exist or is not allowed.", hint))
            continue
        if not db:
            tbl.set("db", exp.to_identifier(schema_name))
        if catalog_part:
            tbl.set("catalog", None)
        base_tables.append(qualified)

    if errors:
        return _fail(text, _dedupe(errors), warnings)

    # ---- 7. columns -------------------------------------------------------------------
    columns: list[str] = []
    if cfg.validate_columns:
        col_errors, columns, col_warn = _validate_columns(root, cat, base_tables)
        errors.extend(col_errors)
        warnings.extend(col_warn)
    if errors:
        return _fail(text, _dedupe(errors), warnings)

    # ---- 8. LIMIT ---------------------------------------------------------------------
    limit_err, limit_val = _enforce_limit(root, cfg.max_rows, warnings)
    if limit_err:
        return _fail(text, [limit_err], warnings)

    try:
        normalized = root.sql(dialect=DIALECT, comments=False)
    except SqlglotError as e:  # pragma: no cover - defensive
        return _fail(text, [_issue("GENERATION_ERROR", f"Could not render validated SQL: {e}")], warnings)

    return GuardResult(
        ok=True,
        sql_original=text,
        sql_normalized=normalized,
        warnings=warnings,
        tables=sorted(set(base_tables)),
        columns=sorted(set(columns)),
        limit=limit_val,
    )


def _dedupe(issues: list[GuardIssue]) -> list[GuardIssue]:
    seen: set[tuple[str, str]] = set()
    out = []
    for i in issues:
        k = (i.code, i.message)
        if k not in seen:
            seen.add(k)
            out.append(i)
    return out


_UNRESOLVED_RE = re.compile(r"Column '([^']+)' could not be resolved")
_UNKNOWN_RE = re.compile(r"Unknown column: ([\w\"]+)")
_AMBIG_RE = re.compile(r"[Aa]mbiguous column[^\w]*['\"]?(\w+)")


def _validate_columns(
    root: exp.Expression, cat: SchemaCatalog, base_tables: list[str]
) -> tuple[list[GuardIssue], list[str], list[str]]:
    """Resolve every column with SQLGlot's qualifier against the catalog."""
    errors: list[GuardIssue] = []
    warnings: list[str] = []
    try:
        qualified = qualify(
            root.copy(),
            schema=cat.sqlglot_schema(),
            dialect=DIALECT,
            validate_qualify_columns=True,
            quote_identifiers=False,
            identify=False,
        )
    except OptimizeError as e:
        msg = str(e)
        m = _UNRESOLVED_RE.search(msg) or _UNKNOWN_RE.search(msg) or _AMBIG_RE.search(msg)
        if not m:
            warnings.append(f"column validation skipped: {msg[:160]}")
            return errors, [], warnings
        col = m.group(1).strip('"').lower()
        in_query = [t for t in base_tables if col in cat.columns(t)]
        if len(in_query) >= 2:
            errors.append(_issue("AMBIGUOUS_COLUMN", f"Column '{col}' exists in several joined tables: {', '.join(in_query)}.",
                                 "Prefix the column with the table alias, e.g. alias." + col + "."))
            return errors, [], warnings
        cand_cols = {c for t in base_tables for c in cat.columns(t)}
        sugg = _suggest(col, cand_cols)
        elsewhere = [t for t in cat.tables_with_column(col) if t not in base_tables]
        hint_parts = []
        if sugg:
            hint_parts.append("Did you mean: " + ", ".join(sugg) + "?")
        if elsewhere:
            hint_parts.append(f"'{col}' exists in {', '.join(elsewhere[:4])}; join that table via a valid join.")
        if not hint_parts and base_tables:
            hint_parts.append("Available columns: " + ", ".join(sorted(cand_cols)[:40]))
        errors.append(_issue("UNKNOWN_COLUMN", f"Column '{col}' does not exist in the referenced tables "
                                                f"({', '.join(base_tables) or 'none'}).", " ".join(hint_parts) or None))
        return errors, [], warnings
    except SqlglotError as e:
        warnings.append(f"column validation skipped: {str(e)[:160]}")
        return errors, [], warnings

    # alias -> qualified base table, collected per Table node of the qualified tree
    alias_map: dict[str, str] = {}
    for t in qualified.find_all(exp.Table):
        if isinstance(t.this, exp.Identifier) and t.args.get("db"):
            q = f"{str(t.args['db'].name).lower()}.{str(t.name).lower()}"
            if cat.has(q):
                alias_map[str(t.alias_or_name).lower()] = q
    cols: list[str] = []
    for c in qualified.find_all(exp.Column):
        tname = str(c.table).lower() if c.table else ""
        if tname in alias_map:
            cols.append(f"{alias_map[tname]}.{str(c.name).lower()}")
    return errors, cols, warnings


def _literal_int(node: exp.Expression | None) -> int | None:
    if isinstance(node, exp.Literal) and not node.is_string:
        try:
            return int(str(node.this))
        except ValueError:
            return None
    return None


def _fetch_to_limit(fetch: exp.Expression) -> tuple[GuardIssue | None, int | None]:
    """Row count of ``FETCH {FIRST|NEXT} [n] {ROW|ROWS} ONLY`` (no count = 1 row)."""
    opts = fetch.args.get("limit_options")
    if opts is not None and opts.args.get("percent"):
        return _issue("INVALID_LIMIT", "FETCH ... PERCENT cannot be bounded.", "Use FETCH FIRST n ROWS ONLY or LIMIT n."), None
    if opts is not None and opts.args.get("with_ties"):
        return _issue("INVALID_LIMIT", "FETCH ... WITH TIES is not supported.", "Use FETCH FIRST n ROWS ONLY or LIMIT n."), None
    count = fetch.args.get("count")
    if count is None:
        return None, 1
    n = _literal_int(count)
    if n is None:
        return _issue("INVALID_LIMIT", "FETCH FIRST must use a non-negative integer literal."), None
    return None, n


def _enforce_limit(root: exp.Expression, max_rows: int, warnings: list[str]) -> tuple[GuardIssue | None, int | None]:
    # sqlglot stores FETCH either under "fetch" (older releases) or under "limit" (current releases)
    for key in ("fetch", "limit"):
        node = root.args.get(key)
        if isinstance(node, exp.Fetch):
            err, n = _fetch_to_limit(node)
            if err is not None:
                return err, None
            root.set(key, None)
            root.set("limit", exp.Limit(expression=exp.Literal.number(n)))
    lim = root.args.get("limit")
    if lim is None:
        root.set("limit", exp.Limit(expression=exp.Literal.number(max_rows)))
        warnings.append(f"LIMIT {max_rows} added to the outermost query.")
        return None, max_rows
    n = _literal_int(lim.args.get("expression"))
    if n is None:
        return _issue("INVALID_LIMIT", "LIMIT must be a non-negative integer literal.", f"Use LIMIT <= {max_rows}."), None
    if n < 0:
        return _issue("INVALID_LIMIT", "LIMIT must be non-negative."), None
    if n > max_rows:
        lim.set("expression", exp.Literal.number(max_rows))
        warnings.append(f"LIMIT {n} clamped to {max_rows}.")
        return None, max_rows
    return None, n
