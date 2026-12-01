"""Read-only, time- and row-bounded SQL execution with evidence and row-level lineage.

Layers of protection (ARCHITECTURE.md §3, PROJECT_SPEC §15):

1. :mod:`nexus.sql.guard` validates the AST (single read-only SELECT, allowlisted tables,
   no file/network functions, bounded complexity, enforced LIMIT).
2. The DuckDB connection is opened ``read_only`` with ``enable_external_access=false``
   and ``lock_configuration=true`` (see :func:`nexus.storage.warehouse.connect_readonly`).
3. Every statement runs on its own cursor with a wall-clock timeout implemented by a
   timer thread calling ``cursor.interrupt()``, and results are fetched with a row cap.

For answers built from aggregates, :mod:`nexus.sql.lineage` rewrites the query into a
"contributing records" query so the answer can cite the original file/sheet/row.
"""
from __future__ import annotations

import datetime as _dt
import decimal
import math
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Literal, Sequence

import duckdb
from pydantic import BaseModel, Field

from nexus.core.evidence import EvidenceKind, EvidenceRef, SourceLocator, ToolResult

from .guard import GuardConfig, GuardIssue, GuardResult, SchemaCatalog, validate_sql
from .lineage import LineagePlan, build_lineage_sql

__all__ = [
    "SqlExecutor",
    "SqlExecution",
    "LineageResult",
    "TableLineage",
    "QueryTimeout",
    "run_with_timeout",
    "run_sql_tool",
    "to_jsonable",
]

ConnectionLike = duckdb.DuckDBPyConnection
ConnectionFactory = Callable[[], duckdb.DuckDBPyConnection]


class QueryTimeout(RuntimeError):
    pass


# --------------------------------------------------------------------------- helpers


def to_jsonable(v: Any) -> Any:
    """Convert DuckDB result values to JSON-friendly python values."""
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return None if (math.isnan(v) or math.isinf(v)) else v
    if isinstance(v, decimal.Decimal):
        f = float(v)
        return None if (math.isnan(f) or math.isinf(f)) else f
    if isinstance(v, (_dt.datetime, _dt.date, _dt.time)):
        return v.isoformat()
    if isinstance(v, _dt.timedelta):
        return v.total_seconds()
    if isinstance(v, uuid.UUID):
        return str(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        return f"<{len(bytes(v))} bytes>"
    if isinstance(v, dict):
        return {str(k): to_jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [to_jsonable(x) for x in v]
    try:  # numpy scalars
        import numpy as np

        if isinstance(v, np.generic):
            return to_jsonable(v.item())
    except Exception:  # pragma: no cover
        pass
    return str(v)


#: default bounds on what one query may hand back (to the LLM context / API response)
MAX_CELL_CHARS = 4000
MAX_RESULT_BYTES = 8_000_000
PREVIEW_CELL_CHARS = 500


#: raw (pre-clipping) bytes fetched from DuckDB per query, a memory bound independent of the payload cap
MAX_FETCH_BYTES = 64_000_000


def _value_size(v: Any, clip: int | None = None) -> int:
    if isinstance(v, str):
        return min(len(v), clip + 40) if clip else len(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        return 16
    if isinstance(v, (list, tuple, set)):
        return sum(_value_size(x, clip) for x in v) + 2
    if isinstance(v, dict):
        return sum(_value_size(k, clip) + _value_size(x, clip) for k, x in v.items()) + 2
    return 16


def clip_value(v: Any, max_chars: int) -> tuple[Any, bool]:
    """``v`` with every string longer than ``max_chars`` cut and marked; (value, was_clipped)."""
    if isinstance(v, str):
        if len(v) > max_chars:
            return v[:max_chars] + f"…[truncated {len(v) - max_chars} chars]", True
        return v, False
    if isinstance(v, list):
        out, hit = [], False
        for x in v:
            y, h = clip_value(x, max_chars)
            out.append(y)
            hit = hit or h
        return out, hit
    if isinstance(v, dict):
        d, hit = {}, False
        for k, x in v.items():
            y, h = clip_value(x, max_chars)
            d[k] = y
            hit = hit or h
        return d, hit
    return v, False


def run_with_timeout(
    con: duckdb.DuckDBPyConnection,
    sql: str,
    params: Sequence[Any] | None = None,
    timeout_s: float = 10.0,
    max_rows: int | None = None,
    max_bytes: int | None = None,
    stats: dict[str, Any] | None = None,
    clip_chars: int | None = None,
    max_fetch_bytes: int | None = None,
) -> tuple[list[str], list[tuple], bool, float]:
    """Execute on a fresh cursor of ``con``; returns (columns, rows, truncated, elapsed_ms).

    ``max_bytes`` bounds the approximate payload size of the rows (strings counted as clipped to
    ``clip_chars``, as the caller will deliver them); ``max_fetch_bytes`` bounds the raw bytes
    fetched (memory). Fetching stops once either is exceeded and the result is marked truncated
    (``stats["bytes_truncated"] = True``).
    Raises :class:`QueryTimeout` when the wall-clock timeout fires (the query is interrupted).
    """
    if timeout_s <= 0:
        raise QueryTimeout("no time budget left")
    cur = con.cursor()
    fired = threading.Event()

    def _interrupt() -> None:
        fired.set()
        try:
            cur.interrupt()
        except Exception:  # pragma: no cover - cursor already closed
            pass

    timer = threading.Timer(timeout_s, _interrupt)
    timer.daemon = True
    t0 = time.perf_counter()
    timer.start()
    try:
        try:
            if params:
                cur.execute(sql, list(params))
            else:
                cur.execute(sql)
            columns = [d[0] for d in (cur.description or [])]
            if max_fetch_bytes is None and max_bytes is not None:
                max_fetch_bytes = max(MAX_FETCH_BYTES, max_bytes)
            if max_rows is None and max_bytes is None:
                rows = cur.fetchall()
                truncated = False
            else:
                limit = max_rows if max_rows is not None else float("inf")
                rows, size, raw, chunk, truncated = [], 0, 0, 8, False
                while True:
                    want = chunk if limit == float("inf") else int(min(chunk, limit + 1 - len(rows)))
                    batch = cur.fetchmany(want) if want > 0 else []
                    if not batch:
                        break
                    for r in batch:
                        if len(rows) >= limit:
                            truncated = True
                            break
                        if max_bytes is not None:
                            size += sum(_value_size(v, clip_chars) for v in r)
                            raw += sum(_value_size(v) for v in r) if clip_chars else 0
                            over = size > max_bytes or (max_fetch_bytes is not None and raw > max_fetch_bytes)
                            if over and rows:
                                truncated = True
                                if stats is not None:
                                    stats["bytes_truncated"] = True
                                break
                        rows.append(r)
                    if truncated:
                        break
                    chunk = min(chunk * 2, 1024)   # small first batches keep huge cells from piling up
                if stats is not None:
                    stats["approx_bytes"] = size
        except duckdb.InterruptException as e:
            raise QueryTimeout(f"query exceeded {timeout_s:g}s and was interrupted") from e
        except duckdb.Error:
            if fired.is_set():
                raise QueryTimeout(f"query exceeded {timeout_s:g}s and was interrupted")
            raise
    finally:
        timer.cancel()
        try:
            cur.close()
        except Exception:  # pragma: no cover
            pass
    return columns, rows, truncated, round((time.perf_counter() - t0) * 1000, 2)


# --------------------------------------------------------------------------- results


class TableLineage(BaseModel):
    table: str
    total_records: int
    record_ids: list[str] = Field(default_factory=list)
    locators: list[SourceLocator] = Field(default_factory=list)
    truncated: bool = False


class LineageResult(BaseModel):
    supported: bool
    exact: bool = False
    status: Literal["complete", "incomplete", "failed", "skipped", "unsupported"] = Field(
        default="complete", description="incomplete/failed: some/all lineage queries did not finish; the record "
                                        "list is then NOT a superset of the contributing rows")
    tables: list[TableLineage] = Field(default_factory=list)
    sql: list[str] = Field(default_factory=list)
    untraced: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    error: str | None = None

    @property
    def record_ids(self) -> list[str]:
        return [r for t in self.tables for r in t.record_ids]

    @property
    def locators(self) -> list[SourceLocator]:
        return [loc for t in self.tables for loc in t.locators]


class SqlExecution(BaseModel):
    ok: bool
    sql: str | None = Field(default=None, description="the SQL actually executed (guard-normalized)")
    purpose: str | None = None
    columns: list[str] = Field(default_factory=list)
    rows: list[list[Any]] = Field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    elapsed_ms: float | None = None
    guard: GuardResult | None = None
    error: GuardIssue | None = None
    lineage: LineageResult | None = None
    evidence: EvidenceRef | None = None
    total_ms: float | None = Field(default=None, description="wall time of query + lineage")
    cells_clipped: int = 0
    bytes_truncated: bool = False

    def records(self) -> list[dict[str, Any]]:
        """Rows as dicts (duplicate column names get a numeric suffix)."""
        names: list[str] = []
        seen: dict[str, int] = {}
        for c in self.columns:
            k = c
            if c in seen:
                seen[c] += 1
                k = f"{c}_{seen[c]}"
            else:
                seen[c] = 0
            names.append(k)
        return [dict(zip(names, r)) for r in self.rows]


# --------------------------------------------------------------------------- executor


@dataclass
class SqlExecutor:
    """Executes guarded SQL on a read-only DuckDB connection.

    ``connection`` is either an open (read-only) DuckDB connection, which is reused and
    never closed here, or a zero-argument factory returning a fresh connection, which is
    opened and closed per call. Use :meth:`from_path` for a warehouse file.
    """

    connection: ConnectionLike | ConnectionFactory
    catalog: SchemaCatalog | None = None
    guard_config: GuardConfig | None = None
    timeout_s: float = 10.0
    max_rows: int = 5000
    lineage_cap: int = 200
    preview_rows: int = 10
    warehouse_version: str | None = None
    #: strings longer than this are cut (with a marker) in results; previews use preview_cell_chars
    max_cell_chars: int = MAX_CELL_CHARS
    preview_cell_chars: int = PREVIEW_CELL_CHARS
    #: approximate cap on fetched result size; fetching stops (truncated) beyond it
    max_result_bytes: int = MAX_RESULT_BYTES
    #: lineage needs at least this much of the shared time budget left, else it is skipped
    min_lineage_budget_s: float = 0.5

    @classmethod
    def from_path(cls, db_path: str | Path, **kw: Any) -> "SqlExecutor":
        from nexus.storage.warehouse import connect_readonly

        return cls(connection=lambda: connect_readonly(db_path), **kw)

    @classmethod
    def from_settings(cls, connection: ConnectionLike | ConnectionFactory, **kw: Any) -> "SqlExecutor":
        from nexus.core.config import get_settings

        s = get_settings()
        kw.setdefault("timeout_s", s.sql_timeout_s)
        kw.setdefault("max_rows", s.sql_max_rows)
        return cls(connection=connection, **kw)

    # ---- connection handling -----------------------------------------------------
    def _acquire(self) -> tuple[duckdb.DuckDBPyConnection, bool]:
        if isinstance(self.connection, duckdb.DuckDBPyConnection):
            return self.connection, False
        return self.connection(), True

    def get_catalog(self, con: duckdb.DuckDBPyConnection | None = None) -> SchemaCatalog:
        if self.catalog is None:
            if con is None:
                c, owned = self._acquire()
                try:
                    self.catalog = SchemaCatalog.from_connection(c)
                finally:
                    if owned:
                        c.close()
            else:
                self.catalog = SchemaCatalog.from_connection(con)
        return self.catalog

    def _guard_cfg(self) -> GuardConfig:
        cfg = self.guard_config or GuardConfig()
        if cfg.max_rows > self.max_rows:
            cfg = GuardConfig(**{**cfg.__dict__, "max_rows": self.max_rows})
        return cfg

    # ---- public API ---------------------------------------------------------------
    def validate(self, sql: str) -> GuardResult:
        con, owned = self._acquire()
        try:
            return validate_sql(sql, self.get_catalog(con), self._guard_cfg())
        finally:
            if owned:
                con.close()

    def execute(self, sql: str, purpose: str | None = None, with_lineage: bool = True,
                evidence_id: str = "E1") -> SqlExecution:
        """Guard, execute and (optionally) trace lineage. Never raises for query problems."""
        con, owned = self._acquire()
        try:
            catalog = self.get_catalog(con)
            guard = validate_sql(sql, catalog, self._guard_cfg())
            if not guard.ok:
                return SqlExecution(ok=False, sql=None, purpose=purpose, guard=guard,
                                    error=guard.errors[0] if guard.errors else None)
            assert guard.sql_normalized is not None
            t0 = time.perf_counter()
            fetch_stats: dict[str, Any] = {}
            try:
                cols, rows, truncated, elapsed = run_with_timeout(
                    con, guard.sql_normalized, timeout_s=self.timeout_s, max_rows=self.max_rows,
                    max_bytes=self.max_result_bytes, stats=fetch_stats, clip_chars=self.max_cell_chars,
                )
            except QueryTimeout as e:
                return SqlExecution(ok=False, sql=guard.sql_normalized, purpose=purpose, guard=guard,
                                    error=GuardIssue(code="TIMEOUT", message=str(e),
                                                     hint="Add filters (time range, line, equipment) or aggregate earlier."))
            except duckdb.Error as e:
                return SqlExecution(ok=False, sql=guard.sql_normalized, purpose=purpose, guard=guard,
                                    error=GuardIssue(code="EXECUTION_ERROR", message=_short_db_error(e),
                                                     hint="Check column types, casts and function names (DuckDB dialect)."))
            out_rows, clipped = [], 0
            for r in rows:
                row = []
                for v in r:
                    cv, hit = clip_value(to_jsonable(v), self.max_cell_chars)
                    clipped += hit
                    row.append(cv)
                out_rows.append(row)
            res = SqlExecution(
                ok=True,
                sql=guard.sql_normalized,
                purpose=purpose,
                columns=cols,
                rows=out_rows,
                row_count=len(rows),
                truncated=truncated or (guard.limit is not None and len(rows) >= guard.limit and
                                        any("LIMIT" in w for w in guard.warnings)),
                elapsed_ms=elapsed,
                guard=guard,
                cells_clipped=clipped,
                bytes_truncated=bool(fetch_stats.get("bytes_truncated")),
            )
            if with_lineage:
                remaining = self.timeout_s - (time.perf_counter() - t0)
                if remaining < self.min_lineage_budget_s:
                    res.lineage = LineageResult(supported=True, exact=False, status="skipped",
                                                error=f"lineage skipped: the main query used {self.timeout_s - remaining:.1f}s "
                                                      f"of the {self.timeout_s:g}s budget")
                else:
                    res.lineage = self.trace_lineage(guard.sql_normalized, con=con, catalog=catalog,
                                                     budget_s=remaining)
            res.total_ms = round((time.perf_counter() - t0) * 1000, 2)
            res.evidence = self._evidence(res, evidence_id)
            return res
        finally:
            if owned:
                con.close()

    def trace_lineage(self, validated_sql: str, con: duckdb.DuckDBPyConnection | None = None,
                      catalog: SchemaCatalog | None = None, cap: int | None = None,
                      budget_s: float | None = None) -> LineageResult:
        """Run the contributing-records rewrite of an already validated query.

        All branch queries share ONE deadline (``budget_s``, default ``timeout_s``). A branch that
        fails or times out makes the result ``incomplete`` (some branches traced) or ``failed``
        (none): the record list is then NOT a superset of the contributing rows.
        """
        cap = cap or self.lineage_cap
        deadline = time.perf_counter() + (budget_s if budget_s is not None else self.timeout_s)
        owned = False
        if con is None:
            con, owned = self._acquire()
        try:
            catalog = catalog or self.get_catalog(con)
            plan: LineagePlan = build_lineage_sql(validated_sql, catalog)
            out = LineageResult(supported=plan.supported, exact=plan.exact, untraced=plan.untraced,
                                notes=list(plan.notes), sql=list(plan.queries))
            if not plan.supported:
                out.error = plan.reason
                out.status = "unsupported"
                return out
            merged: dict[str, TableLineage] = {}
            failed = 0
            for b in range(len(plan.queries)):
                try:
                    cols, rows, _, _ = run_with_timeout(con, plan.collect_sql(b, cap),
                                                        timeout_s=deadline - time.perf_counter())
                except (QueryTimeout, duckdb.Error) as e:
                    failed += 1
                    out.error = f"lineage query failed ({failed} of {len(plan.queries)} branches): {_short_db_error(e)}"
                    out.exact = False
                    continue
                idx = {c: i for i, c in enumerate(cols)}
                per_slot_total: dict[int, int] = {}
                for r in rows:
                    tbl = r[idx["tbl"]]
                    t = merged.setdefault(tbl, TableLineage(table=tbl, total_records=0))
                    per_slot_total[r[idx["__t"]]] = int(r[idx["__total"]])
                    rid = r[idx["rid"]]
                    if rid in t.record_ids:
                        continue
                    t.record_ids.append(rid)
                    t.locators.append(SourceLocator(
                        source_id=r[idx["sid"]], source_file=r[idx["file"]], sheet=r[idx["sheet"]],
                        row=int(r[idx["row"]]) if r[idx["row"]] is not None else None, record_id=rid,
                    ))
                for slot, total in per_slot_total.items():
                    tbl = next(s.table for s in plan.sources[b] if s.n == slot)
                    merged[tbl].total_records = max(merged[tbl].total_records, total)
            for t in merged.values():
                t.total_records = max(t.total_records, len(t.record_ids))
                t.truncated = t.total_records > len(t.record_ids)
            out.tables = list(merged.values())
            if failed:
                out.status = "failed" if failed == len(plan.queries) else "incomplete"
            return out
        finally:
            if owned:
                con.close()

    # ---- evidence -----------------------------------------------------------------
    def _evidence(self, res: SqlExecution, evidence_id: str) -> EvidenceRef:
        lin = res.lineage
        tables = res.guard.tables if res.guard else []
        return EvidenceRef(
            id=evidence_id,
            kind=EvidenceKind.sql,
            title=res.purpose or "SQL query",
            table=tables[0] if len(tables) == 1 else None,
            sql=res.sql,
            row_count=res.row_count,
            preview=[clip_value(r, self.preview_cell_chars)[0] for r in res.records()[: self.preview_rows]],
            record_ids=lin.record_ids if lin and lin.supported else [],
            locators=lin.locators if lin and lin.supported else [],
            inputs={
                "tables": tables,
                "truncated": res.truncated,
                "lineage_exact": bool(lin and lin.exact),
                "lineage_status": lin.status if lin else None,
                "cells_clipped": res.cells_clipped,
                "lineage_totals": {t.table: t.total_records for t in lin.tables} if lin else {},
            },
            warehouse_version=self.warehouse_version,
            tool="sql_query",
        )


def _short_db_error(e: Exception) -> str:
    msg = str(e).strip().splitlines()
    return msg[0][:300] if msg else type(e).__name__


# --------------------------------------------------------------------------- tool helper


def _executor_from_ctx(ctx: Any) -> SqlExecutor:
    """Accepts a SqlExecutor, a DuckDB connection / factory, or an app context exposing one of
    ``sql_executor``, ``executor``, ``connect()``, ``con`` / ``connection``."""
    if isinstance(ctx, SqlExecutor):
        return ctx
    if isinstance(ctx, duckdb.DuckDBPyConnection):
        return SqlExecutor.from_settings(ctx)
    for attr in ("sql_executor", "executor"):
        ex = getattr(ctx, attr, None)
        if isinstance(ex, SqlExecutor):
            return ex
    version = getattr(ctx, "warehouse_version", None)
    if callable(getattr(ctx, "connect", None)):
        return SqlExecutor.from_settings(ctx.connect, warehouse_version=version)
    for attr in ("con", "connection"):
        c = getattr(ctx, attr, None)
        if isinstance(c, duckdb.DuckDBPyConnection):
            return SqlExecutor.from_settings(c, warehouse_version=version)
    if callable(ctx):
        return SqlExecutor.from_settings(ctx)
    raise TypeError("context does not provide a SQL executor or DuckDB connection")


def run_sql_tool(ctx: Any, sql: str, purpose: str = "", with_lineage: bool = True) -> ToolResult:
    """Run guarded SQL and package it as a :class:`ToolResult` (sql evidence + record evidence)."""
    ex = _executor_from_ctx(ctx)
    res = ex.execute(sql, purpose=purpose or None, with_lineage=with_lineage, evidence_id="E1")
    if not res.ok:
        status = "rejected" if res.guard is not None and not res.guard.ok else "error"
        errs = res.guard.errors if (res.guard is not None and not res.guard.ok) else ([res.error] if res.error else [])
        feedback = res.guard.feedback() if status == "rejected" and res.guard else (
            f"[{res.error.code}] {res.error.message}" + (f" Hint: {res.error.hint}" if res.error and res.error.hint else "")
            if res.error else "query failed")
        return ToolResult(
            tool="sql_query",
            status=status,
            summary=feedback,
            data={"errors": [e.model_dump() for e in errs], "sql": res.sql or sql},
            warnings=res.guard.warnings if res.guard else [],
        )
    evidence = [res.evidence] if res.evidence else []
    lin = res.lineage
    if lin and lin.supported:
        for i, t in enumerate(lin.tables, start=2):
            evidence.append(EvidenceRef(
                id=f"E{i}",
                kind=EvidenceKind.record,
                title=f"Contributing records from {t.table}" + (f" (first {len(t.record_ids)} of {t.total_records})" if t.truncated else ""),
                table=t.table,
                record_ids=t.record_ids,
                locators=t.locators,
                row_count=t.total_records,
                sql=res.sql,
                tool="sql_query",
                warehouse_version=ex.warehouse_version,
                inputs={"lineage_exact": lin.exact, "lineage_status": lin.status},
            ))
    warnings = list(res.guard.warnings if res.guard else [])
    if res.bytes_truncated:
        warnings.append(f"result truncated to {res.row_count} rows: result size cap reached "
                        f"({ex.max_result_bytes:,} bytes delivered / {MAX_FETCH_BYTES:,} bytes fetched)")
    elif res.truncated:
        warnings.append(f"result truncated to {res.row_count} rows")
    if res.cells_clipped:
        warnings.append(f"{res.cells_clipped} long text value(s) cut to {ex.max_cell_chars} characters")
    if lin and not lin.supported:
        warnings.append(f"record-level lineage unavailable: {lin.error}")
    elif lin and lin.status in ("incomplete", "failed", "skipped"):
        warnings.append(f"record lineage {lin.status}: {lin.error} — the cited records are NOT a complete "
                        "(superset) list of the contributing rows")
    elif lin and not lin.exact:
        warnings.append("record lineage is approximate (superset of contributing rows): " + "; ".join(lin.notes or lin.untraced))
    total = res.total_ms if res.total_ms is not None else res.elapsed_ms
    summary = (f"{res.row_count} row(s); query {res.elapsed_ms} ms, total {total} ms incl. lineage"
               + (f" for: {purpose}" if purpose else ""))
    return ToolResult(
        tool="sql_query",
        status="ok",
        summary=summary,
        data={"columns": res.columns, "rows": res.rows, "row_count": res.row_count, "truncated": res.truncated,
              "sql": res.sql},
        evidence=evidence,
        warnings=warnings,
        coverage={"tables": res.guard.tables if res.guard else [],
                  "lineage": {t.table: t.total_records for t in lin.tables} if lin else {}},
    )
