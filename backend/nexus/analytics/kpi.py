"""Deterministic KPI engine over the canonical warehouse.

Every metric defined in ``semantic/semantic_layer.yaml`` is computed here from canonical
tables — never by an LLM. A result is produced ONLY when the required inputs exist;
otherwise ``status="insufficient"`` with the list of missing inputs. Each result exposes
its formula, assumptions, data coverage (rows used, nulls excluded, duplicates excluded,
prorated rows, data extent) and evidence: a ``computation`` EvidenceRef (formula, inputs,
output) plus ``record`` EvidenceRefs with the contributing ``_record_id`` values and their
original file/sheet/row locators.

Documented calculation rules (also surfaced as assumptions):

* **Duplicates**: rows flagged ``_is_duplicate`` by ingestion are excluded and counted.
* **Interval facts** (production runs, downtime events) are **prorated by wall-clock
  overlap** with the time window and with each time bucket (a run 22:00-06:00 contributes
  25% to the first day and 75% to the next). Missing ``end_ts``: runs use
  ``start_ts + planned_time_min``; downtime uses ``start_ts + duration``; otherwise the
  row is treated as a point event at ``start_ts``.
* **Ratios** are ratios of sums (Σnum / Σden) over rows having all inputs, never averages
  of per-row ratios. A zero denominator yields ``value=None`` with a warning.
* **MTBF** with zero failures is *undefined* (``value=None``), not infinite; the
  failure-free operating time is reported instead.
* Dimension filters are exact canonical ids (entity resolution happens upstream).
* **Time zone**: timestamps are stored as UTC. Time windows (explicit ``start``/``end`` and
  relative expressions) and day/week/month buckets are interpreted in the *reporting time
  zone*: ``params.timezone``, else the engine's ``timezone``, else the single time zone
  declared in ``main.site`` for the sites in scope (site / line / equipment filters pin the
  sites), else UTC — with an explicit warning and assumption when the sites in scope declare
  several time zones. Calendar ``DATE`` columns (order due dates, snapshot dates) carry no
  time zone and are never shifted.
* **MTTR** counts each failure's time to restore once: when one failure stops several lines
  (one downtime row per line) the overlapping intervals are merged (union), never summed.
  ``params.basis`` selects ``time_to_restore`` (default), ``wo_created_to_completed`` or
  ``wo_started_to_completed``.
* **MTBF** of a group without operating time (no production runs, e.g. utility areas) is
  undefined (``value=None`` with a reason), never 0.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone as dt_timezone, tzinfo
from typing import Any, Callable, Literal, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import duckdb
import pandas as pd
from pydantic import BaseModel, Field, field_validator

from nexus.core.evidence import (
    ChartSpec,
    EvidenceKind,
    EvidenceRef,
    Finding,
    FindingStatus,
    SourceLocator,
    ToolResult,
)
from nexus.documents.textnorm import fold
from nexus.semantic.layer import DIMENSIONS, MetricDef, SemanticLayer, load_semantic_layer
from nexus.semantic.timeparse import TimeRange, normalize_as_of, resolve_time

__all__ = [
    "KpiParams",
    "KpiResult",
    "KpiEngine",
    "compute_kpi",
    "kpi_tool",
    "resolve_as_of",
    "IMPLEMENTED_METRICS",
]

Grain = Literal["day", "week", "month"]
DIM_COL = {"site": "site_id", "line": "line_id", "equipment": "equipment_id", "product": "product_id"}
LINEAGE = ["_record_id", "_source_id", "_source_file", "_source_sheet", "_source_row"]
RECORD_CAP = 200


# --------------------------------------------------------------------------- params / result


def _as_list(v: Any) -> list[str] | None:
    if v is None or v == "" or v == []:
        return None
    if isinstance(v, (list, tuple, set)):
        return [str(x) for x in v if x is not None and str(x) != ""] or None
    return [str(v)]


class KpiParams(BaseModel):
    """Parameters of the ``kpi_calculate`` tool."""

    metric: str = Field(description="metric key or EN/AZ alias, e.g. 'oee', 'mtbf', 'dayanma müddəti'")
    site: list[str] | None = Field(default=None, description="canonical site_id(s)")
    line: list[str] | None = Field(default=None, description="canonical line_id(s)")
    equipment: list[str] | None = Field(default=None, description="canonical equipment_id(s)")
    product: list[str] | None = Field(default=None, description="canonical product_id(s)")
    start: datetime | None = Field(default=None, description="window start (inclusive)")
    end: datetime | None = Field(default=None, description="window end (exclusive)")
    time_expression: str | None = Field(default=None, description="EN/AZ expression, e.g. 'last week', 'ötən ay'")
    as_of: datetime | None = Field(default=None, description="anchor for relative expressions; default: data as_of")
    time_grain: Grain | None = Field(default=None, description="bucket the result by day/week/month")
    group_by: list[Literal["site", "line", "equipment", "product"]] = Field(default_factory=list)
    category: Literal["planned", "unplanned", "all"] | None = Field(
        default=None, description="downtime category for lost_units / downtime_cost (default unplanned)")
    timezone: str | None = Field(
        default=None, description="IANA time zone for windows and buckets (default: the sites' time zone, else UTC)")
    basis: str | None = Field(
        default=None,
        description="calculation basis for metrics with alternatives; mttr: time_to_restore (default: linked "
                    "downtime, else WO started->completed) | wo_created_to_completed | wo_started_to_completed")

    @field_validator("site", "line", "equipment", "product", mode="before")
    @classmethod
    def _lists(cls, v: Any) -> list[str] | None:
        return _as_list(v)


class KpiResult(BaseModel):
    metric: str
    label: str
    status: Literal["ok", "insufficient", "error"]
    value: float | None = None
    unit: str
    formula: str
    assumptions: list[str] = Field(default_factory=list)
    components: dict[str, Any] = Field(default_factory=dict)
    breakdown: list[dict[str, Any]] = Field(default_factory=list, description="per group / period rows")
    filters: dict[str, Any] = Field(default_factory=dict)
    time_range: dict[str, Any] | None = None
    time_grain: str | None = None
    group_by: list[str] = Field(default_factory=list)
    coverage: dict[str, Any] = Field(default_factory=dict)
    missing_inputs: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    undefined_reason: str | None = None
    sql: list[str] = Field(default_factory=list)
    records: dict[str, list[dict[str, Any]]] = Field(default_factory=dict, description="table -> lineage rows used")
    record_totals: dict[str, int] = Field(default_factory=dict)


# --------------------------------------------------------------------------- time helpers


def _floor(ts: datetime, grain: str) -> datetime:
    d = datetime(ts.year, ts.month, ts.day)
    if grain == "week":
        return d - timedelta(days=d.weekday())
    if grain == "month":
        return datetime(ts.year, ts.month, 1)
    return d


def _next(b: datetime, grain: str) -> datetime:
    if grain == "week":
        return b + timedelta(days=7)
    if grain == "month":
        return datetime(b.year + 1, 1, 1) if b.month == 12 else datetime(b.year, b.month + 1, 1)
    return b + timedelta(days=1)


def _pieces(start: datetime | None, end: datetime | None, window: tuple[datetime, datetime] | None,
            grain: str | None) -> list[tuple[datetime | None, float]]:
    """Split [start, end) over buckets inside ``window``; returns (bucket_start, fraction)."""
    if start is None:
        return []
    if end is None or end <= start:  # point event
        if window and not (window[0] <= start < window[1]):
            return []
        return [(_floor(start, grain) if grain else None, 1.0)]
    lo, hi = (max(start, window[0]), min(end, window[1])) if window else (start, end)
    if hi <= lo:
        return []
    total = (end - start).total_seconds()
    if not grain:
        return [(None, (hi - lo).total_seconds() / total)]
    out: list[tuple[datetime | None, float]] = []
    b = _floor(lo, grain)
    while b < hi:
        nb = _next(b, grain)
        a, z = max(lo, b), min(hi, nb)
        if z > a:
            out.append((b, (z - a).total_seconds() / total))
        b = nb
    return out


def _to_dt(v: Any) -> datetime | None:
    if v is None or v is pd.NaT or (isinstance(v, float) and math.isnan(v)):
        return None
    if isinstance(v, pd.Timestamp):
        return None if pd.isna(v) else v.to_pydatetime()
    if isinstance(v, datetime):
        return v
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day)
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    return pd.Timestamp(v).to_pydatetime()


def _num(v: Any) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f


def resolve_as_of(con: duckdb.DuckDBPyConnection, layer: SemanticLayer | None = None,
                  configured: Any = None) -> tuple[datetime | None, str]:
    """as_of resolution order: explicit/configured -> meta.build_info('as_of') -> max event time."""
    if configured:
        return normalize_as_of(configured), "configured"
    try:
        row = con.execute("SELECT value FROM meta.build_info WHERE key = 'as_of' LIMIT 1").fetchone()
        if row and row[0]:
            return normalize_as_of(str(row[0])), "meta.build_info"
    except duckdb.Error:
        pass
    layer = layer or load_semantic_layer()
    best: datetime | None = None
    for table, t in layer.temporal.items():
        for col in (t.start, t.end, t.done):
            if not col:
                continue
            try:
                v = con.execute(f'SELECT max("{col}") FROM main.{table} WHERE NOT coalesce(_is_duplicate, false)').fetchone()
            except duckdb.Error:
                continue
            dt = _to_dt(v[0]) if v else None
            if dt and (best is None or dt > best):
                best = dt
    if best is not None and best.time() == datetime.min.time():
        best = best.replace(hour=23, minute=59, second=59)  # DATE-typed maxima cover the whole day
    return best, "max_event_time"


# --------------------------------------------------------------------------- engine


@dataclass
class _Ctx:
    params: KpiParams
    mdef: MetricDef
    window: tuple[datetime, datetime] | None
    window_label: str | None
    grain: str | None
    group_by: list[str]
    as_of: datetime | None
    result: KpiResult
    evidence_records: dict[str, pd.DataFrame] = field(default_factory=dict)
    tz: tzinfo | None = None          # reporting time zone (None = UTC)

    @property
    def keys(self) -> list[str]:
        return [DIM_COL[d] for d in self.group_by] + (["period"] if self.grain else [])


def _parse_tz(name: Any) -> tzinfo | None:
    if not name or str(name).strip().upper() in ("UTC", "Z", "GMT"):
        return None
    try:
        return ZoneInfo(str(name).strip())
    except (ZoneInfoNotFoundError, ValueError):
        m = re.fullmatch(r"(?:UTC|GMT)?\s*([+-])(\d{1,2})(?::?(\d{2}))?", str(name).strip(), re.I)
        if m:
            off = timedelta(hours=int(m.group(2)), minutes=int(m.group(3) or 0))
            return dt_timezone(off if m.group(1) == "+" else -off)
    return None


def _utc_to_local(v: datetime | None, tz: tzinfo | None) -> datetime | None:
    if v is None or tz is None:
        return v
    return v.replace(tzinfo=dt_timezone.utc).astimezone(tz).replace(tzinfo=None)


def _local_to_utc(v: datetime | None, tz: tzinfo | None) -> datetime | None:
    if v is None or tz is None:
        return v
    return v.replace(tzinfo=tz).astimezone(dt_timezone.utc).replace(tzinfo=None)


def data_timezone(con: duckdb.DuckDBPyConnection) -> str | None:
    """The single time zone declared in site master data (None when absent or ambiguous)."""
    try:
        rows = con.execute("SELECT DISTINCT timezone FROM main.site WHERE timezone IS NOT NULL "
                           "AND NOT coalesce(_is_duplicate, false)").fetchall()
    except duckdb.Error:
        return None
    tzs = {str(r[0]).strip() for r in rows if r[0] and _parse_tz(r[0]) is not None}
    return tzs.pop() if len(tzs) == 1 else None


def _in_list(vals: Sequence[str]) -> str:
    return ", ".join("'" + str(v).replace("'", "''") + "'" for v in vals)


def scope_timezones(con: duckdb.DuckDBPyConnection, site: Sequence[str] | None = None,
                    line: Sequence[str] | None = None, equipment: Sequence[str] | None = None) -> list[str] | None:
    """Distinct valid time zones declared for the sites in scope (all sites when unscoped).

    Filters intersect: a line filter pins the line's site, an equipment filter its line's site.
    Returns None when site master data (or its time zone column) is unavailable.
    """
    conds = ["timezone IS NOT NULL", "NOT coalesce(_is_duplicate, false)"]
    if site:
        conds.append(f"site_id IN ({_in_list(site)})")
    if line:
        conds.append(f"site_id IN (SELECT site_id FROM main.line WHERE line_id IN ({_in_list(line)}))")
    if equipment:
        conds.append("site_id IN (SELECT l.site_id FROM main.equipment e JOIN main.line l ON l.line_id = e.line_id "
                     f"WHERE e.equipment_id IN ({_in_list(equipment)}))")
    try:
        rows = con.execute("SELECT DISTINCT timezone FROM main.site WHERE " + " AND ".join(conds)).fetchall()
    except duckdb.Error:
        return None
    return sorted({str(r[0]).strip() for r in rows if r[0] and _parse_tz(r[0]) is not None})


def _ts_columns() -> dict[str, set[str]]:
    """Canonical columns of logical type ``ts`` per table (only these are shifted to local time)."""
    try:
        from nexus.ingest.canonical import load_schema

        sch = load_schema()
        return {t.name: {c.name for c in t.columns.values() if c.type == "ts"} for t in sch.tables.values()}
    except Exception:  # noqa: BLE001 - defensive: fall back to treating all as ts
        return {}



def _dim_sql(table: str, key: str) -> str:
    """De-duplicated dimension subquery (one row per key, duplicates excluded)."""
    return (f"(SELECT * FROM main.{table} WHERE NOT coalesce(_is_duplicate, false) "
            f"QUALIFY row_number() OVER (PARTITION BY {key} ORDER BY _record_id) = 1)")


_LIN_SELECT = ", ".join(f"f.{c}" for c in LINEAGE) + ", coalesce(f._is_duplicate, false) AS _dup"

SQL_RUNS = f"""
SELECT f.run_id, f.line_id, l.site_id, f.product_id, f.start_ts, f.end_ts, f.planned_time_min, f.run_time_min,
       f.produced_qty, f.good_qty, f.scrap_qty, f.rework_qty, l.nominal_rate_per_hour, l.shifts_per_day,
       l._record_id AS _line_record_id, {_LIN_SELECT}
FROM main.production_run f LEFT JOIN {_dim_sql('line', 'line_id')} l ON l.line_id = f.line_id
"""
SQL_DOWNTIME = f"""
SELECT f.downtime_id, f.equipment_id, coalesce(f.line_id, e.line_id) AS line_id, l.site_id, f.start_ts, f.end_ts,
       f.duration_min, f.category, f.failure_id, l.nominal_rate_per_hour, l._record_id AS _line_record_id, {_LIN_SELECT}
FROM main.downtime_event f
LEFT JOIN {_dim_sql('equipment', 'equipment_id')} e ON e.equipment_id = f.equipment_id
LEFT JOIN {_dim_sql('line', 'line_id')} l ON l.line_id = coalesce(f.line_id, e.line_id)
"""
SQL_FAILURES = f"""
SELECT f.failure_id, f.equipment_id, e.line_id, l.site_id, f.detected_ts, {_LIN_SELECT}
FROM main.failure f
LEFT JOIN {_dim_sql('equipment', 'equipment_id')} e ON e.equipment_id = f.equipment_id
LEFT JOIN {_dim_sql('line', 'line_id')} l ON l.line_id = e.line_id
"""
SQL_WO = f"""
SELECT f.wo_id, f.failure_id, f.wo_type, f.created_ts, f.started_ts, f.completed_ts, {_LIN_SELECT}
FROM main.maintenance_work_order f WHERE f.failure_id IS NOT NULL
"""
SQL_INSPECTIONS = f"""
SELECT f.inspection_id, f.inspected_ts, f.inspected_qty, f.defect_qty, b.product_id, b.line_id, l.site_id, {_LIN_SELECT}
FROM main.quality_inspection f
LEFT JOIN {_dim_sql('product_batch', 'batch_id')} b ON b.batch_id = f.batch_id
LEFT JOIN {_dim_sql('line', 'line_id')} l ON l.line_id = b.line_id
"""
SQL_ORDERS = f"""
SELECT f.order_id, f.product_id, f.qty, f.due_date, f.ship_date, f.status, {_LIN_SELECT}
FROM main.sales_order f
"""
SQL_LINES = f"""
SELECT f.line_id, f.site_id, f.nominal_rate_per_hour, f.shifts_per_day, {_LIN_SELECT} FROM main.line f
"""
SQL_EQUIPMENT = f"""
SELECT f.equipment_id, f.line_id, l.site_id, {_LIN_SELECT}
FROM main.equipment f LEFT JOIN {_dim_sql('line', 'line_id')} l ON l.line_id = f.line_id
"""
SQL_FIN = f"""
SELECT f.parameter, f.scope, f.value, f.unit, {_LIN_SELECT} FROM main.financial_parameter f
"""

_CANCELLED_RE = re.compile(r"cancel|void|annul|legv|imtina edil")


class KpiEngine:
    """Computes KPIs on a (read-only) DuckDB connection or connection factory."""

    def __init__(self, connection: duckdb.DuckDBPyConnection | Callable[[], duckdb.DuckDBPyConnection],
                 layer: SemanticLayer | None = None, as_of: Any = None, warehouse_version: str | None = None,
                 default_shift_hours: float | None = None, timezone: str | None = None):
        self._conn = connection
        self.timezone = timezone
        self._ts_cols = _ts_columns()
        self.layer = layer or load_semantic_layer()
        self.configured_as_of = as_of
        self.warehouse_version = warehouse_version
        shifts = (self.layer.temporal_meta.get("shifts") or {})
        self.shift_hours = float(default_shift_hours or shifts.get("default_shift_hours") or 8)

    # ---- connection ------------------------------------------------------------------
    def _with_con(self, fn: Callable[[duckdb.DuckDBPyConnection], Any]) -> Any:
        if isinstance(self._conn, duckdb.DuckDBPyConnection):
            return fn(self._conn)
        con = self._conn()
        try:
            return fn(con)
        finally:
            con.close()

    def _query(self, con: duckdb.DuckDBPyConnection, sql: str, ctx: _Ctx) -> pd.DataFrame:
        ctx.result.sql.append(" ".join(sql.split()))
        cur = con.cursor()
        try:
            return cur.execute(sql).df()
        finally:
            cur.close()

    # ---- public --------------------------------------------------------------------
    def compute(self, params: KpiParams | dict[str, Any]) -> KpiResult:
        p = params if isinstance(params, KpiParams) else KpiParams.model_validate(params)
        try:
            mdef = self.layer.metric(p.metric)
        except KeyError as e:
            return KpiResult(metric=p.metric, label=p.metric, status="error", unit="", formula="",
                             warnings=[str(e).strip('"')],
                             missing_inputs=[f"known metrics: {', '.join(self.layer.metric_names())}"])
        return self._with_con(lambda con: self._compute(con, p, mdef))

    def _compute(self, con: duckdb.DuckDBPyConnection, p: KpiParams, mdef: MetricDef) -> KpiResult:
        res = KpiResult(metric=mdef.name, label=mdef.label.get("en", mdef.name), status="ok", unit=mdef.unit,
                        formula=mdef.formula, assumptions=list(mdef.assumptions), time_grain=p.time_grain,
                        group_by=list(p.group_by),
                        filters={d: getattr(p, d) for d in DIMENSIONS if getattr(p, d)})
        # dimension support
        used_dims = [d for d in DIMENSIONS if getattr(p, d)] + list(p.group_by)
        bad = sorted({d for d in used_dims if d not in mdef.dimensions})
        if bad:
            res.status = "insufficient"
            res.missing_inputs.append(
                f"{mdef.name} is not defined at the {', '.join(bad)} level (supported: {', '.join(mdef.dimensions) or 'none'})")
            return res
        if p.time_grain and p.time_grain not in mdef.time_grains:
            res.warnings.append(f"time grain '{p.time_grain}' is unusual for {mdef.name} "
                                f"(recommended: {', '.join(mdef.time_grains)})")
        # reporting time zone
        tz_name = p.timezone or self.timezone
        if not tz_name:
            tz_name = self._scope_tz(con, p, res)
        tz = _parse_tz(tz_name)
        if (p.timezone or self.timezone) and tz is None and str(p.timezone or self.timezone).upper() not in ("UTC", "Z", "GMT"):
            res.warnings.append(f"unknown time zone {p.timezone or self.timezone!r}; using UTC")
        res.coverage["timezone"] = tz_name if tz is not None else "UTC"
        if tz is not None:
            res.assumptions.append(f"Time windows and day/week/month buckets are in local time ({tz_name}); "
                                   "stored timestamps are UTC.")
        # as_of + window
        as_of: datetime | None = None
        need_as_of = bool(p.time_expression) or mdef.fact_table == "sales_order"
        if need_as_of or p.as_of or self.configured_as_of:
            as_of, src = resolve_as_of(con, self.layer, p.as_of or self.configured_as_of)
            if src != "configured":     # data-derived as_of is UTC; relative expressions use local time
                as_of = _utc_to_local(as_of, tz)
            res.coverage["as_of"] = as_of.isoformat() if as_of else None
            res.coverage["as_of_source"] = src
        window: tuple[datetime, datetime] | None = None
        wlabel: str | None = None
        if p.time_expression:
            if as_of is None:
                res.status = "insufficient"
                res.missing_inputs.append("as_of could not be determined (no timestamps in data)")
                return res
            tr: TimeRange | None = resolve_time(p.time_expression, as_of)
            if tr is None:
                res.status = "error"
                res.warnings.append(f"could not understand time expression {p.time_expression!r}")
                return res
            window, wlabel = (tr.start, tr.end), tr.label
        if p.start or p.end:
            def _local(b: datetime | None, default: datetime) -> datetime:
                # tz-aware bounds (e.g. ISO "...Z" from the UI) are instants: express them in the scope's
                # local reporting time, like every other window bound; naive bounds are already local
                if b is None:
                    return default
                if b.tzinfo is None:
                    return b
                naive_utc = b.astimezone(dt_timezone.utc).replace(tzinfo=None)
                return _utc_to_local(naive_utc, tz) if tz is not None else naive_utc
            ws = _local(p.start, datetime(1900, 1, 1))
            we = _local(p.end, datetime(2999, 1, 1))
            if window:  # intersect explicit bounds with the expression
                ws, we = max(ws, window[0]), min(we, window[1])
            window = (ws, we)
            wlabel = wlabel or f"{ws:%Y-%m-%d %H:%M}..{we:%Y-%m-%d %H:%M}"
        if window and window[1] <= window[0]:
            res.status = "error"
            res.warnings.append("empty time window (end <= start)")
            return res
        if window:
            res.time_range = {"start": window[0].isoformat(), "end": window[1].isoformat(), "label": wlabel}
        if window and tz is not None:
            res.time_range["start_utc"] = _local_to_utc(window[0], tz).isoformat()  # type: ignore[index,union-attr]
            res.time_range["end_utc"] = _local_to_utc(window[1], tz).isoformat()  # type: ignore[index,union-attr]
            res.time_range["timezone"] = tz_name  # type: ignore[index]
        ctx = _Ctx(params=p, mdef=mdef, window=window, window_label=wlabel, grain=p.time_grain,
                   group_by=list(p.group_by), as_of=as_of, result=res, tz=tz)
        handler = _HANDLERS[mdef.name]
        try:
            handler(self, con, ctx)
        except duckdb.Error as e:
            res.status = "error"
            res.warnings.append(f"query failed: {str(e).splitlines()[0][:200]}")
        if res.value is not None:
            res.value = round(float(res.value), 10)
        self._attach_records(ctx)
        return res

    # ---- shared helpers ------------------------------------------------------------
    @staticmethod
    def _scope_tz(con: duckdb.DuckDBPyConnection, p: KpiParams, res: KpiResult) -> str | None:
        """Reporting time zone from site master data for the scope; explicit about any UTC fallback."""
        all_tz = scope_timezones(con)
        if not all_tz:
            return None
        scoped = scope_timezones(con, p.site, p.line, p.equipment) if (p.site or p.line or p.equipment) else all_tz
        if scoped and len(scoped) == 1:
            if len(all_tz) > 1:
                res.assumptions.append(f"Sites declare several time zones ({', '.join(all_tz)}); the filters pin "
                                       f"one site, so its time zone {scoped[0]} is used.")
            return scoped[0]
        if scoped and len(scoped) > 1:
            msg = (f"the sites in scope declare several time zones ({', '.join(scoped)}); time windows and "
                   "day/week/month buckets are in UTC. Filter to one site or pass timezone= to choose one.")
            res.warnings.append(msg)
            res.assumptions.append("Reporting time zone: UTC, because " + msg)
        return None

    def _filter_dims(self, df: pd.DataFrame, ctx: _Ctx, table: str) -> pd.DataFrame:
        cov = ctx.result.coverage.setdefault(table, {})
        cov["rows_total"] = int(len(df))
        dup = df["_dup"].fillna(False).astype(bool) if "_dup" in df else pd.Series(False, index=df.index)
        cov["duplicates_excluded"] = int(dup.sum())
        df = df[~dup]
        for dim in DIMENSIONS:
            vals = getattr(ctx.params, dim)
            col = DIM_COL[dim]
            if vals and col in df.columns:
                df = df[df[col].astype("string").isin(vals)]
        cov["rows_matching_filters"] = int(len(df))
        return df

    def _extent(self, df: pd.DataFrame, cols: Sequence[str], ctx: _Ctx, table: str) -> None:
        vals = [_to_dt(v) for c in cols if c in df.columns for v in df[c].tolist()]
        vals = [v for v in vals if v is not None]
        if vals:
            ctx.result.coverage[table]["data_extent"] = [min(vals).isoformat(), max(vals).isoformat()]

    def _explode(self, df: pd.DataFrame, ctx: _Ctx, table: str, start_col: str,
                 end_fn: Callable[[pd.Series], datetime | None] | None) -> pd.DataFrame:
        """Rows × buckets with ``wfrac`` (overlap fraction) and ``period`` columns."""
        cov = ctx.result.coverage[table]
        rows, prorated, no_time = [], 0, 0
        ts_cols = self._ts_cols.get(table)
        shift = ctx.tz is not None and (ts_cols is None or start_col in ts_cols)
        for _, r in df.iterrows():
            s = _to_dt(r[start_col])
            if shift:
                s = _utc_to_local(s, ctx.tz)
            if s is None:
                if ctx.window or ctx.grain:
                    no_time += 1
                    continue
                rows.append({**r.to_dict(), "wfrac": 1.0, "period": None})
                continue
            e = end_fn(r) if end_fn else None
            if shift:
                e = _utc_to_local(e, ctx.tz)
            pcs = _pieces(s, e, ctx.window, ctx.grain)
            if pcs and (len(pcs) > 1 or pcs[0][1] < 0.999999):
                prorated += 1
            for b, frac in pcs:
                rows.append({**r.to_dict(), "wfrac": frac, "period": b.date().isoformat() if b else None})
        if no_time:
            cov["excluded_missing_time"] = no_time
        cov["prorated_rows"] = prorated
        out = pd.DataFrame(rows, columns=list(df.columns) + ["wfrac", "period"])
        cov["rows_in_window"] = int(out["_record_id"].nunique()) if len(out) else 0
        return out

    @staticmethod
    def _null_mask(df: pd.DataFrame, cols: Sequence[str], ctx: _Ctx, table: str) -> pd.Series:
        """Mask of rows having every column; null exclusions counted per column (distinct records)."""
        cov = ctx.result.coverage[table]
        nulls = cov.setdefault("nulls_excluded", {})
        ok = pd.Series(True, index=df.index)
        for c in cols:
            m = df[c].isna()
            if m.any():
                nulls[c] = int(df.loc[m, "_record_id"].nunique())
            ok &= ~m
        return ok

    def _missing_all_null(self, df: pd.DataFrame, cols: Sequence[str], table_of: dict[str, str], ctx: _Ctx) -> bool:
        miss = []
        for c in cols:
            if c in df.columns and len(df) and df[c].isna().all():
                miss.append(f"{table_of.get(c, '?')}.{c} (all {df['_record_id'].nunique()} rows in scope are null)")
        if miss:
            ctx.result.status = "insufficient"
            ctx.result.missing_inputs += miss
            return True
        return False

    def _ratio_groups(self, df: pd.DataFrame, ctx: _Ctx, sums: dict[str, pd.Series],
                      value_fn: Callable[[dict[str, float]], float | None]) -> None:
        """Overall value + per-group/period breakdown for sum-based metrics."""
        res = ctx.result
        work = df.assign(**{k: v for k, v in sums.items()})
        totals = {k: float(work[k].sum()) for k in sums}
        res.components.update({k: round(v, 10) for k, v in totals.items()})
        res.value = value_fn(totals)
        if ctx.keys:
            g = work.groupby(ctx.keys, dropna=False)[list(sums)].sum().reset_index()
            for _, r in g.iterrows():
                comp = {k: float(r[k]) for k in sums}
                row = {k: (None if pd.isna(r[k]) else r[k]) for k in ctx.keys}
                v = value_fn(comp)
                row.update({"value": None if v is None else round(v, 10), **{k: round(x, 10) for k, x in comp.items()}})
                res.breakdown.append(row)
            res.breakdown.sort(key=lambda x: tuple(str(x.get(k)) for k in ctx.keys))

    def _keep_records(self, ctx: _Ctx, table: str, df: pd.DataFrame) -> None:
        if df is None or not len(df):
            return
        cols = [c for c in LINEAGE if c in df.columns]
        rec = df[cols].drop_duplicates("_record_id")
        prev = ctx.evidence_records.get(table)
        ctx.evidence_records[table] = rec if prev is None else pd.concat([prev, rec]).drop_duplicates("_record_id")

    def _keep_line_records(self, con: duckdb.DuckDBPyConnection, ctx: _Ctx, line_rids: Sequence[Any]) -> None:
        rids = sorted({str(x) for x in line_rids if x is not None and not (isinstance(x, float) and math.isnan(x))})
        if not rids:
            return
        cur = con.cursor()
        try:
            df = cur.execute(f"SELECT {', '.join(LINEAGE)} FROM main.line WHERE _record_id IN (SELECT unnest(?))",
                             [rids]).df()
        finally:
            cur.close()
        self._keep_records(ctx, "line", df)

    def _attach_records(self, ctx: _Ctx) -> None:
        for table, df in ctx.evidence_records.items():
            df = df.sort_values(["_source_file", "_source_sheet", "_source_row"], na_position="last")
            ctx.result.record_totals[table] = int(len(df))
            ctx.result.records[table] = [
                {k: (None if pd.isna(v) else (int(v) if k == "_source_row" else str(v))) for k, v in r.items()}
                for r in df.head(RECORD_CAP).to_dict("records")
            ]
        rows_used = {t: n for t, n in ctx.result.record_totals.items()}
        if rows_used:
            ctx.result.coverage["records_used"] = rows_used

    @staticmethod
    def _safe_div(a: float, b: float) -> float | None:
        return None if b == 0 else a / b

    # ---- production-run metrics ------------------------------------------------------
    def _runs(self, con: duckdb.DuckDBPyConnection, ctx: _Ctx) -> pd.DataFrame | None:
        df = self._query(con, SQL_RUNS, ctx)
        if not len(df):
            ctx.result.status = "insufficient"
            ctx.result.missing_inputs.append("production_run has no rows")
            return None
        df = self._filter_dims(df, ctx, "production_run")
        self._extent(df, ["start_ts", "end_ts"], ctx, "production_run")

        def end_fn(r: pd.Series) -> datetime | None:
            e = _to_dt(r["end_ts"])
            if e is None:
                s, pt = _to_dt(r["start_ts"]), _num(r["planned_time_min"])
                if s is not None and pt:
                    return s + timedelta(minutes=pt)
            return e

        ex = self._explode(df, ctx, "production_run", "start_ts", end_fn)
        if not len(ex):
            ctx.result.status = "insufficient"
            ctx.result.missing_inputs.append("no production_run rows match the filters / time window")
            return None
        return ex

    def _run_ratio(self, con: duckdb.DuckDBPyConnection, ctx: _Ctx, cols: list[str],
                   sums: Callable[[pd.DataFrame], dict[str, pd.Series]],
                   value_fn: Callable[[dict[str, float]], float | None],
                   need_line: bool = False) -> None:
        ex = self._runs(con, ctx)
        if ex is None:
            return
        table_of = {c: "production_run" for c in cols}
        table_of["nominal_rate_per_hour"] = "line"
        if self._missing_all_null(ex, cols, table_of, ctx):
            return
        mask = self._null_mask(ex, cols, ctx, "production_run")
        used = ex[mask]
        ctx.result.coverage["production_run"]["rows_used"] = int(used["_record_id"].nunique())
        if not len(used):
            ctx.result.status = "insufficient"
            ctx.result.missing_inputs.append("no production_run row has all of: " + ", ".join(cols))
            return
        self._ratio_groups(used, ctx, sums(used), value_fn)
        self._keep_records(ctx, "production_run", used)
        if need_line:
            self._keep_line_records(con, ctx, used["_line_record_id"].tolist())
        if ctx.result.value is None:
            ctx.result.undefined_reason = "denominator is zero in the selected scope"
            ctx.result.warnings.append(ctx.result.undefined_reason)

    def m_availability(self, con: duckdb.DuckDBPyConnection, ctx: _Ctx) -> None:
        self._run_ratio(con, ctx, ["planned_time_min", "run_time_min"],
                        lambda d: {"run_time_min": d.run_time_min * d.wfrac, "planned_time_min": d.planned_time_min * d.wfrac},
                        lambda s: self._safe_div(s["run_time_min"], s["planned_time_min"]))

    def m_performance(self, con: duckdb.DuckDBPyConnection, ctx: _Ctx) -> None:
        self._run_ratio(con, ctx, ["run_time_min", "produced_qty", "nominal_rate_per_hour"],
                        lambda d: {"produced_qty": d.produced_qty * d.wfrac,
                                   "ideal_qty": d.run_time_min / 60.0 * d.nominal_rate_per_hour * d.wfrac},
                        lambda s: self._safe_div(s["produced_qty"], s["ideal_qty"]), need_line=True)
        if ctx.result.value is not None and ctx.result.value > 1.0:
            ctx.result.warnings.append("performance above 100%: the nominal rate is likely understated")

    def m_quality_rate(self, con: duckdb.DuckDBPyConnection, ctx: _Ctx) -> None:
        self._run_ratio(con, ctx, ["produced_qty", "good_qty"],
                        lambda d: {"good_qty": d.good_qty * d.wfrac, "produced_qty": d.produced_qty * d.wfrac},
                        lambda s: self._safe_div(s["good_qty"], s["produced_qty"]))

    def m_oee(self, con: duckdb.DuckDBPyConnection, ctx: _Ctx) -> None:
        def value(s: dict[str, float]) -> float | None:
            a = self._safe_div(s["run_time_min"], s["planned_time_min"])
            p = self._safe_div(s["produced_qty"], s["ideal_qty"])
            q = self._safe_div(s["good_qty"], s["produced_qty"])
            return None if None in (a, p, q) else a * p * q  # type: ignore[operator]

        self._run_ratio(con, ctx, ["planned_time_min", "run_time_min", "produced_qty", "good_qty", "nominal_rate_per_hour"],
                        lambda d: {"planned_time_min": d.planned_time_min * d.wfrac, "run_time_min": d.run_time_min * d.wfrac,
                                   "produced_qty": d.produced_qty * d.wfrac, "good_qty": d.good_qty * d.wfrac,
                                   "ideal_qty": d.run_time_min / 60.0 * d.nominal_rate_per_hour * d.wfrac},
                        value, need_line=True)
        c = ctx.result.components
        if c:
            c["availability"] = _r(self._safe_div(c["run_time_min"], c["planned_time_min"]))
            c["performance"] = _r(self._safe_div(c["produced_qty"], c["ideal_qty"]))
            c["quality_rate"] = _r(self._safe_div(c["good_qty"], c["produced_qty"]))
        for row in ctx.result.breakdown:
            row["availability"] = _r(self._safe_div(row["run_time_min"], row["planned_time_min"]))
            row["performance"] = _r(self._safe_div(row["produced_qty"], row["ideal_qty"]))
            row["quality_rate"] = _r(self._safe_div(row["good_qty"], row["produced_qty"]))

    def m_output(self, con: duckdb.DuckDBPyConnection, ctx: _Ctx) -> None:
        self._run_ratio(con, ctx, ["produced_qty"],
                        lambda d: {"produced_qty": d.produced_qty * d.wfrac,
                                   "good_qty_reported": d.good_qty.fillna(0.0) * d.wfrac},
                        lambda s: s["produced_qty"])

    def m_throughput(self, con: duckdb.DuckDBPyConnection, ctx: _Ctx) -> None:
        self._run_ratio(con, ctx, ["produced_qty", "run_time_min"],
                        lambda d: {"produced_qty": d.produced_qty * d.wfrac, "run_time_h": d.run_time_min / 60.0 * d.wfrac},
                        lambda s: self._safe_div(s["produced_qty"], s["run_time_h"]))

    def m_scrap_rate(self, con: duckdb.DuckDBPyConnection, ctx: _Ctx) -> None:
        self._run_ratio(con, ctx, ["scrap_qty", "produced_qty"],
                        lambda d: {"scrap_qty": d.scrap_qty * d.wfrac, "produced_qty": d.produced_qty * d.wfrac},
                        lambda s: self._safe_div(s["scrap_qty"], s["produced_qty"]))

    def m_rework_rate(self, con: duckdb.DuckDBPyConnection, ctx: _Ctx) -> None:
        self._run_ratio(con, ctx, ["rework_qty", "produced_qty"],
                        lambda d: {"rework_qty": d.rework_qty * d.wfrac, "produced_qty": d.produced_qty * d.wfrac},
                        lambda s: self._safe_div(s["rework_qty"], s["produced_qty"]))

    def m_capacity_utilization(self, con: duckdb.DuckDBPyConnection, ctx: _Ctx) -> None:
        res = ctx.result
        lines = self._query(con, SQL_LINES, ctx)
        lines = self._filter_dims(lines, ctx, "line")
        if not len(lines):
            res.status = "insufficient"
            res.missing_inputs.append("no line rows match the filters")
            return
        if self._missing_all_null(lines, ["nominal_rate_per_hour"], {"nominal_rate_per_hour": "line"}, ctx):
            return
        rated = lines[lines["nominal_rate_per_hour"].notna()]
        if len(rated) < len(lines):
            res.coverage["line"]["nulls_excluded"] = {"nominal_rate_per_hour": int(len(lines) - len(rated))}
        ex = self._runs(con, ctx)
        if ex is None:
            return
        ex = ex[ex["line_id"].isin(rated["line_id"])]
        mask = self._null_mask(ex, ["produced_qty"], ctx, "production_run")
        ex = ex[mask]
        window = ctx.window
        if window is None:
            starts = [_to_dt(v) for v in ex["start_ts"]] if len(ex) else []
            starts = [s for s in starts if s]
            if not starts:
                res.status = "insufficient"
                res.missing_inputs.append("no time window and no dated production runs to infer it")
                return
            ends = []
            for _, r in ex.iterrows():
                e = _to_dt(r["end_ts"]) or _to_dt(r["start_ts"])
                if e:
                    ends.append(e)
            ws = _floor(min(starts), "day")
            we = _floor(max(ends), "day") + timedelta(days=1)
            window = (ws, we)
            res.time_range = {"start": ws.isoformat(), "end": we.isoformat(), "label": "data span (whole days)"}
            res.assumptions.append("No time window given: calendar window = span of the production data in scope.")
            # buckets of exploded runs were computed without a window: still valid since the span covers them
        cap_rows = []
        for _, ln in rated.iterrows():
            share = 1.0
            spd = _num(ln["shifts_per_day"])
            if spd is not None:
                share = min(1.0, spd * self.shift_hours / 24.0)
            for b, frac in _pieces(window[0], window[1], None, ctx.grain) if ctx.grain else [(None, 1.0)]:
                if b is None:
                    hours = (window[1] - window[0]).total_seconds() / 3600
                else:
                    hours = ((window[1] - window[0]).total_seconds() / 3600) * frac
                cap_rows.append({"line_id": ln["line_id"], "site_id": ln["site_id"],
                                 "period": b.date().isoformat() if b else None,
                                 "capacity_qty": float(ln["nominal_rate_per_hour"]) * hours * share, "produced_qty": 0.0})
        prod = ex.assign(produced_w=ex.produced_qty * ex.wfrac)
        prod_rows = [{"line_id": r["line_id"], "site_id": r["site_id"], "period": r["period"], "capacity_qty": 0.0,
                      "produced_qty": float(r["produced_w"])} for _, r in prod.iterrows()]
        allrows = pd.DataFrame(cap_rows + prod_rows)
        allrows["_record_id"] = None
        self._ratio_groups(allrows, ctx, {"produced_qty": allrows["produced_qty"], "capacity_qty": allrows["capacity_qty"]},
                           lambda s: self._safe_div(s["produced_qty"], s["capacity_qty"]))
        res.components["shift_hours_assumed"] = self.shift_hours
        res.coverage["production_run"]["rows_used"] = int(ex["_record_id"].nunique()) if len(ex) else 0
        self._keep_records(ctx, "production_run", ex)
        self._keep_records(ctx, "line", rated)

    # ---- downtime metrics ------------------------------------------------------------
    def _downtime(self, con: duckdb.DuckDBPyConnection, ctx: _Ctx) -> pd.DataFrame | None:
        df = self._query(con, SQL_DOWNTIME, ctx)
        if not len(df):
            ctx.result.status = "insufficient"
            ctx.result.missing_inputs.append("downtime_event has no rows")
            return None
        df = self._filter_dims(df, ctx, "downtime_event")
        self._extent(df, ["start_ts", "end_ts"], ctx, "downtime_event")
        # effective duration (minutes) and end
        durs, ends, derived, missing = [], [], 0, 0
        for _, r in df.iterrows():
            s, e, d = _to_dt(r["start_ts"]), _to_dt(r["end_ts"]), _num(r["duration_min"])
            if d is None and s is not None and e is not None and e >= s:
                d = (e - s).total_seconds() / 60.0
                derived += 1
            if d is None:
                missing += 1
            if e is None and s is not None and d is not None:
                e = s + timedelta(minutes=d)
            durs.append(d)
            ends.append(e)
        df = df.assign(_dur=durs, _end=ends)
        cov = ctx.result.coverage["downtime_event"]
        cov["duration_derived_from_timestamps"] = derived
        if missing:
            cov.setdefault("nulls_excluded", {})["duration_min"] = missing
        df = df[df["_dur"].notna()]
        ex = self._explode(df, ctx, "downtime_event", "start_ts", lambda r: _to_dt(r["_end"]))
        if len(ex):
            ex = ex.assign(dur_w=ex["_dur"] * ex["wfrac"])
        else:
            ex = ex.assign(dur_w=pd.Series(dtype=float))
        return ex

    def _category(self, ex: pd.DataFrame, ctx: _Ctx, cat: str | None) -> pd.DataFrame:
        if cat in (None, "all"):
            return ex
        cats = ex["category"].astype("string").str.lower()
        n_null = int(ex.loc[cats.isna(), "_record_id"].nunique()) if len(ex) else 0
        if n_null:
            ctx.result.coverage["downtime_event"].setdefault("nulls_excluded", {})["category"] = n_null
        return ex[cats == cat]

    def _downtime_sum(self, con: duckdb.DuckDBPyConnection, ctx: _Ctx, cat: str | None) -> None:
        ex = self._downtime(con, ctx)
        if ex is None:
            return
        sel = self._category(ex, ctx, cat)
        res = ctx.result
        res.coverage["downtime_event"]["rows_used"] = int(sel["_record_id"].nunique()) if len(sel) else 0
        self._ratio_groups(sel, ctx, {"downtime_min": sel["dur_w"].astype(float)}, lambda s: s["downtime_min"])
        cats = ex["category"].astype("string").str.lower()
        res.components.update({
            "events": int(sel["_record_id"].nunique()) if len(sel) else 0,
            "planned_min": round(float(ex.loc[cats == "planned", "dur_w"].sum()), 6),
            "unplanned_min": round(float(ex.loc[cats == "unplanned", "dur_w"].sum()), 6),
            "uncategorized_min": round(float(ex.loc[cats.isna(), "dur_w"].sum()), 6),
        })
        res.components["downtime_h"] = round(res.components["downtime_min"] / 60.0, 10)
        if not len(sel):
            res.warnings.append("no downtime events in the selected scope/window (value 0)")
        self._keep_records(ctx, "downtime_event", sel)

    def m_downtime(self, con: duckdb.DuckDBPyConnection, ctx: _Ctx) -> None:
        self._downtime_sum(con, ctx, None)

    def m_planned_downtime(self, con: duckdb.DuckDBPyConnection, ctx: _Ctx) -> None:
        self._downtime_sum(con, ctx, "planned")

    def m_unplanned_downtime(self, con: duckdb.DuckDBPyConnection, ctx: _Ctx) -> None:
        self._downtime_sum(con, ctx, "unplanned")

    def m_lost_units(self, con: duckdb.DuckDBPyConnection, ctx: _Ctx) -> None:
        cat = ctx.params.category or "unplanned"
        ex = self._downtime(con, ctx)
        if ex is None:
            return
        sel = self._category(ex, ctx, cat)
        if self._missing_all_null(sel, ["nominal_rate_per_hour"], {"nominal_rate_per_hour": "line"}, ctx):
            return
        mask = self._null_mask(sel, ["nominal_rate_per_hour"], ctx, "downtime_event")
        used = sel[mask]
        ctx.result.coverage["downtime_event"]["rows_used"] = int(used["_record_id"].nunique()) if len(used) else 0
        ctx.result.components["category"] = cat
        self._ratio_groups(used, ctx, {"lost_units": used["dur_w"] / 60.0 * used["nominal_rate_per_hour"],
                                       "downtime_min": used["dur_w"].astype(float)}, lambda s: s["lost_units"])
        if not len(used):
            ctx.result.warnings.append("no downtime events with a known line rate in scope (value 0)")
        self._keep_records(ctx, "downtime_event", used)
        self._keep_line_records(con, ctx, used["_line_record_id"].tolist() if len(used) else [])

    def m_downtime_cost(self, con: duckdb.DuckDBPyConnection, ctx: _Ctx) -> None:
        res = ctx.result
        cat = ctx.params.category or "unplanned"
        canon = [str(n) for n in (ctx.mdef.parameters.get("cost_rate_names") or [])]
        names = {_pname(a): c for c in canon for a in self.layer.financial_parameter_names(c)}
        fin = self._query(con, SQL_FIN, ctx)
        fin = fin[~fin["_dup"].fillna(False).astype(bool)] if len(fin) else fin
        fin = fin[fin["parameter"].map(lambda x: _pname(str(x)) in names) & fin["value"].notna()] if len(fin) else fin
        if not len(fin):
            res.status = "insufficient"
            res.missing_inputs.append("financial_parameter with a downtime cost rate (one of: " + ", ".join(canon) + ")")
            return
        per_h: dict[str, tuple[float, str, Any]] = {}
        for _, r in fin.iterrows():
            per_min = names.get(_pname(str(r["parameter"])), "").endswith(("_min", "_minute")) \
                or _pname(str(r["unit"] or "")).endswith(("_min", "_minute"))
            mult = 60.0 if per_min else 1.0
            per_h[str(r["scope"]).strip()] = (float(r["value"]) * mult, str(r["unit"] or ""), r["_record_id"])
        ex = self._downtime(con, ctx)
        if ex is None:
            return
        sel = self._category(ex, ctx, cat)
        rates, units, prids = [], [], []
        for _, r in sel.iterrows():
            hit = None
            for scope in (r.get("equipment_id"), r.get("line_id"), r.get("site_id"), "*"):
                if scope is not None and not (isinstance(scope, float) and math.isnan(scope)) and str(scope) in per_h:
                    hit = per_h[str(scope)]
                    break
            rates.append(hit[0] if hit else None)
            units.append(hit[1] if hit else None)
            prids.append(hit[2] if hit else None)
        sel = sel.assign(_rate=rates, _unit=units, _prid=prids)
        no_rate = sel[sel["_rate"].isna()]
        if len(no_rate):
            res.coverage["downtime_event"].setdefault("nulls_excluded", {})["cost_rate"] = int(no_rate["_record_id"].nunique())
        used = sel[sel["_rate"].notna()]
        res.coverage["downtime_event"]["rows_used"] = int(used["_record_id"].nunique()) if len(used) else 0
        res.components["category"] = cat
        self._ratio_groups(used, ctx, {"downtime_cost": used["dur_w"] / 60.0 * used["_rate"].astype(float),
                                       "downtime_min": used["dur_w"].astype(float)}, lambda s: s["downtime_cost"])
        unit_set = sorted({u for u in used["_unit"].tolist() if u})
        if len(unit_set) > 1:
            res.warnings.append(f"cost rates use different units {unit_set}; totals mix currencies")
        res.components["rate_units"] = unit_set
        res.unit = unit_set[0].split("/")[0] if len(unit_set) == 1 else "currency"
        self._keep_records(ctx, "downtime_event", used)
        self._keep_records(ctx, "financial_parameter", fin[fin["_record_id"].isin(set(used["_prid"].tolist()))])

    # ---- reliability ----------------------------------------------------------------
    def _failures(self, con: duckdb.DuckDBPyConnection, ctx: _Ctx) -> pd.DataFrame | None:
        df = self._query(con, SQL_FAILURES, ctx)
        if not len(df):
            ctx.result.status = "insufficient"
            ctx.result.missing_inputs.append("failure has no rows")
            return None
        df = self._filter_dims(df, ctx, "failure")
        self._extent(df, ["detected_ts"], ctx, "failure")
        return self._explode(df, ctx, "failure", "detected_ts", None)

    def m_mtbf(self, con: duckdb.DuckDBPyConnection, ctx: _Ctx) -> None:
        res = ctx.result
        fails = self._failures(con, ctx)
        if fails is None:
            return
        # scope entities -> lines (equipment -> its line; line -> itself; site -> its lines)
        if "equipment" in ctx.group_by or ctx.params.equipment:
            ent = self._query(con, SQL_EQUIPMENT, ctx)
            ent = self._filter_dims(ent, ctx, "equipment")
        else:
            ent = self._query(con, SQL_LINES, ctx)
            ent = self._filter_dims(ent, ctx, "line")
        scope_lines = sorted({str(x) for x in ent["line_id"].dropna().tolist()})
        if not scope_lines:
            res.status = "insufficient"
            res.missing_inputs.append("no lines in scope to measure operating time")
            return
        runs = self._runs_for_lines(con, ctx, scope_lines)
        if runs is None:
            return
        if runs["run_time_min"].notna().sum() == 0:
            res.status = "insufficient"
            res.missing_inputs.append("production_run.run_time_min (no operating time for the lines in scope)")
            return
        mask = self._null_mask(runs, ["run_time_min"], ctx, "production_run")
        runs = runs[mask].assign(op_min=lambda d: d.run_time_min * d.wfrac)
        op_by = runs.groupby(["line_id", "period"], dropna=False)["op_min"].sum()
        periods = sorted({p for p in runs["period"].dropna().tolist()} | {p for p in fails["period"].dropna().tolist()}) \
            if ctx.grain else [None]
        dims = [DIM_COL[d] for d in ctx.group_by]
        groups: dict[tuple, set[str]] = {}
        for _, r in ent.iterrows():
            if pd.isna(r["line_id"]):
                continue
            key = tuple(None if pd.isna(r[c]) else str(r[c]) for c in dims)
            groups.setdefault(key, set()).add(str(r["line_id"]))
        fails_in = fails[fails["line_id"].astype("string").isin(scope_lines)] if len(fails) else fails
        n_unscoped = int(len(fails) - len(fails_in))
        if n_unscoped:
            res.coverage["failure"]["excluded_unknown_line"] = n_unscoped

        def op_time(lines: set[str], period: Any) -> float:
            tot = 0.0
            for ln in lines:
                if ctx.grain:
                    tot += float(op_by.get((ln, period), 0.0))
                else:
                    tot += float(sum(v for (l2, _), v in op_by.items() if l2 == ln))
            return tot

        def n_fail(key: tuple, period: Any) -> int:
            f = fails_in
            for c, v in zip(dims, key):
                f = f[f[c].astype("string") == v]
            if ctx.grain:
                f = f[f["period"] == period]
            return int(f["_record_id"].nunique())

        all_lines = set(scope_lines)
        tot_op = op_time(all_lines, None) if not ctx.grain else sum(op_time(all_lines, p) for p in periods)
        tot_n = int(fails_in["_record_id"].nunique()) if len(fails_in) else 0
        res.components.update({"operating_time_min": round(tot_op, 10), "failures": tot_n,
                               "operating_basis": "Σ run_time_min of production runs on the lines in scope"})
        # lines in scope that never run (e.g. utility areas): their failures have no operating time of their own
        idle = sorted(ln for ln in all_lines if op_time({ln}, None) <= 0) if not ctx.grain else \
            sorted(ln for ln in all_lines if sum(op_time({ln}, p) for p in periods) <= 0)
        if idle:
            idle_fails = int(fails_in[fails_in["line_id"].astype("string").isin(idle)]["_record_id"].nunique()) \
                if len(fails_in) else 0
            res.coverage["failure"]["lines_without_operating_time"] = idle
            res.coverage["failure"]["failures_on_lines_without_operating_time"] = idle_fails
            if idle_fails and len(idle) < len(all_lines):
                res.assumptions.append(
                    f"{idle_fails} failure(s) on lines without production runs ({', '.join(idle)}, e.g. utility areas) "
                    "are counted against the operating time of the producing lines in scope.")
        if tot_n and tot_op <= 0:
            res.value = None
            res.status = "insufficient"
            res.undefined_reason = ("no operating time (no production runs) for the lines in scope "
                                    f"({', '.join(sorted(all_lines))}); MTBF undefined")
            res.missing_inputs.append("production_run.run_time_min for " + ", ".join(sorted(all_lines)))
        else:
            res.value = (tot_op / tot_n) if tot_n else None
        if not tot_n:
            res.undefined_reason = f"no failures in scope/window; MTBF undefined (failure-free operating time {tot_op:.1f} min)"
            res.warnings.append(res.undefined_reason)
        if ctx.keys:
            for key, lines in sorted(groups.items(), key=lambda kv: tuple(str(x) for x in kv[0])):
                for per in periods:
                    op, n = op_time(lines, per), n_fail(key, per)
                    row = {c: v for c, v in zip(dims, key)}
                    if ctx.grain:
                        row["period"] = per
                    row.update({"value": _r(op / n) if (n and op > 0) else None, "operating_time_min": _r(op),
                                "failures": n})
                    if op <= 0:
                        row["undefined_reason"] = ("no operating time (no production runs) for lines "
                                                   + ", ".join(sorted(lines)))
                    elif not n:
                        row["undefined_reason"] = "no failures (failure-free operating time reported)"
                    res.breakdown.append(row)
        res.coverage["production_run"]["rows_used"] = int(runs["_record_id"].nunique())
        self._keep_records(ctx, "failure", fails_in)
        self._keep_records(ctx, "production_run", runs)

    def _runs_for_lines(self, con: duckdb.DuckDBPyConnection, ctx: _Ctx, lines: list[str]) -> pd.DataFrame | None:
        df = self._query(con, SQL_RUNS, ctx)
        cov = ctx.result.coverage.setdefault("production_run", {})
        dup = df["_dup"].fillna(False).astype(bool)
        cov["duplicates_excluded"] = int(dup.sum())
        df = df[~dup & df["line_id"].astype("string").isin(lines)]
        cov["rows_matching_filters"] = int(len(df))
        if not len(df):
            ctx.result.status = "insufficient"
            ctx.result.missing_inputs.append("production_run has no rows for the lines in scope (operating time unknown)")
            return None

        def end_fn(r: pd.Series) -> datetime | None:
            e = _to_dt(r["end_ts"])
            if e is None and _to_dt(r["start_ts"]) and _num(r["planned_time_min"]):
                return _to_dt(r["start_ts"]) + timedelta(minutes=_num(r["planned_time_min"]))  # type: ignore[operator]
            return e

        return self._explode(df, ctx, "production_run", "start_ts", end_fn)

    MTTR_BASES = ("time_to_restore", "wo_created_to_completed", "wo_started_to_completed")

    def m_mttr(self, con: duckdb.DuckDBPyConnection, ctx: _Ctx) -> None:
        res = ctx.result
        basis_p = (ctx.params.basis or "time_to_restore").strip().lower()
        if basis_p not in self.MTTR_BASES:
            res.status = "error"
            res.warnings.append(f"unknown mttr basis {ctx.params.basis!r} (supported: {', '.join(self.MTTR_BASES)})")
            return
        res.components["mttr_basis"] = basis_p
        if basis_p != "time_to_restore":
            res.assumptions = [a for a in res.assumptions if not a.startswith("Repair time of a failure")]
            start_col = "created_ts" if basis_p == "wo_created_to_completed" else "started_ts"
            res.assumptions.append(f"Repair time of a failure = {start_col} → completed_ts of its work order(s) "
                                   "(overlapping work orders of one failure are merged, not summed).")
        fails = self._failures(con, ctx)
        if fails is None:
            return
        dt = self._query(con, SQL_DOWNTIME, ctx)
        dt = dt[~dt["_dup"].fillna(False).astype(bool) & dt["failure_id"].notna()]
        wo = self._query(con, SQL_WO, ctx)
        wo = wo[~wo["_dup"].fillna(False).astype(bool)]
        # per failure: (start, end, minutes, record_id); start/end None when the row has no usable interval
        dt_by: dict[str, list[tuple[datetime | None, datetime | None, float, str]]] = {}
        if basis_p == "time_to_restore":
            for _, r in dt.iterrows():
                d = _num(r["duration_min"])
                s, e = _to_dt(r["start_ts"]), _to_dt(r["end_ts"])
                if s is not None and e is not None and e < s:
                    e = None
                if d is None and s and e:
                    d = (e - s).total_seconds() / 60.0
                if d is None:
                    continue
                if s is not None:
                    e = s + timedelta(minutes=d)   # the recorded duration is authoritative for the row
                dt_by.setdefault(str(r["failure_id"]), []).append((s, e, d, r["_record_id"]))
        wo_by: dict[str, list[tuple[datetime | None, datetime | None, float, str]]] = {}
        wo_start = "created_ts" if basis_p == "wo_created_to_completed" else "started_ts"
        for _, r in wo.iterrows():
            s, e = _to_dt(r[wo_start]), _to_dt(r["completed_ts"])
            if s and e and e >= s:
                wo_by.setdefault(str(r["failure_id"]), []).append((s, e, (e - s).total_seconds() / 60.0, r["_record_id"]))
        fails = fails.drop_duplicates("_record_id")
        reps, basis, used_dt, used_wo = [], [], [], []
        merged_failures, dedup_min = 0, 0.0
        for _, r in fails.iterrows():
            fid = str(r["failure_id"])
            src = dt_by.get(fid) if basis_p == "time_to_restore" else None
            kind = "downtime"
            if not src:
                src, kind = wo_by.get(fid), "work_order"
            if src:
                minutes, raw = _restore_minutes(src)
                if len(src) > 1:
                    merged_failures += 1
                    dedup_min += raw - minutes
                reps.append(minutes)
                basis.append(kind)
                (used_dt if kind == "downtime" else used_wo).extend(rid for *_, rid in src)
            else:
                reps.append(None)
                basis.append(None)
        if merged_failures:
            res.coverage["failure"]["failures_with_several_repair_rows"] = merged_failures
            res.coverage["failure"]["overlap_minutes_not_double_counted"] = round(dedup_min, 4)
        fails = fails.assign(_repair=reps, _basis=basis)
        used = fails[fails["_repair"].notna()]
        n_excl = int(len(fails) - len(used))
        res.coverage["failure"]["rows_used"] = int(len(used))
        if n_excl:
            res.coverage["failure"]["excluded_no_repair_time"] = n_excl
        if not len(fails):
            res.status = "insufficient"
            res.missing_inputs.append("no failures in the selected scope/window")
            return
        if not len(used):
            res.status = "insufficient"
            res.missing_inputs.append("repair time: no downtime_event linked by failure_id and no work order with "
                                      f"{wo_start}/completed_ts for these failures" if basis_p == "time_to_restore"
                                      else f"repair time: no work order with {wo_start}/completed_ts for these failures")
            return
        self._ratio_groups(used, ctx, {"repair_time_min": used["_repair"].astype(float),
                                       "repaired_failures": pd.Series(1.0, index=used.index)},
                           lambda s: self._safe_div(s["repair_time_min"], s["repaired_failures"]))
        res.components["basis_downtime"] = int((used["_basis"] == "downtime").sum())  # rows by evidence kind
        res.components["basis_work_order"] = int((used["_basis"] == "work_order").sum())
        self._keep_records(ctx, "failure", used)
        self._keep_records(ctx, "downtime_event", dt[dt["_record_id"].isin(used_dt)])
        self._keep_records(ctx, "maintenance_work_order", wo[wo["_record_id"].isin(used_wo)])

    # ---- quality ----------------------------------------------------------------------
    def m_defect_rate(self, con: duckdb.DuckDBPyConnection, ctx: _Ctx) -> None:
        df = self._query(con, SQL_INSPECTIONS, ctx)
        if not len(df):
            ctx.result.status = "insufficient"
            ctx.result.missing_inputs.append("quality_inspection has no rows")
            return
        df = self._filter_dims(df, ctx, "quality_inspection")
        self._extent(df, ["inspected_ts"], ctx, "quality_inspection")
        ex = self._explode(df, ctx, "quality_inspection", "inspected_ts", None)
        cols = ["inspected_qty", "defect_qty"]
        if not len(ex):
            ctx.result.status = "insufficient"
            ctx.result.missing_inputs.append("no quality_inspection rows match the filters / time window")
            return
        if self._missing_all_null(ex, cols, {c: "quality_inspection" for c in cols}, ctx):
            return
        used = ex[self._null_mask(ex, cols, ctx, "quality_inspection")]
        ctx.result.coverage["quality_inspection"]["rows_used"] = int(used["_record_id"].nunique())
        self._ratio_groups(used, ctx, {"defect_qty": used["defect_qty"].astype(float),
                                       "inspected_qty": used["inspected_qty"].astype(float)},
                           lambda s: self._safe_div(s["defect_qty"], s["inspected_qty"]))
        if ctx.result.value is not None and ctx.result.value > 1:
            ctx.result.warnings.append("defects exceed inspected units (several defects per unit)")
        self._keep_records(ctx, "quality_inspection", used)

    # ---- orders -------------------------------------------------------------------
    def _orders(self, con: duckdb.DuckDBPyConnection, ctx: _Ctx) -> pd.DataFrame | None:
        res = ctx.result
        if ctx.as_of is None:
            res.status = "insufficient"
            res.missing_inputs.append("as_of could not be determined (needed to know which orders are due)")
            return None
        df = self._query(con, SQL_ORDERS, ctx)
        if not len(df):
            res.status = "insufficient"
            res.missing_inputs.append("sales_order has no rows")
            return None
        df = self._filter_dims(df, ctx, "sales_order")
        self._extent(df, ["due_date", "ship_date"], ctx, "sales_order")
        cov = res.coverage["sales_order"]
        cancelled = df["status"].map(lambda s: bool(s) and isinstance(s, str) and bool(_CANCELLED_RE.search(fold(s))))
        cov["cancelled_excluded"] = int(cancelled.sum())
        df = df[~cancelled]
        if self._missing_all_null(df, ["due_date"], {"due_date": "sales_order"}, ctx):
            return None
        nodue = df["due_date"].isna()
        if nodue.any():
            cov.setdefault("nulls_excluded", {})["due_date"] = int(nodue.sum())
        df = df[~nodue]
        # as-of is an exclusive end: at local midnight the last covered day is the day before
        a = ctx.as_of
        as_of_d = (a - timedelta(microseconds=1)).date() if a.time() == datetime.min.time() else a.date()
        due = df["due_date"].map(lambda v: _to_dt(v).date())  # type: ignore[union-attr]
        not_due = due > as_of_d
        cov["not_yet_due_excluded"] = int(not_due.sum())
        df = df[~not_due]
        ex = self._explode(df, ctx, "sales_order", "due_date", None)
        if not len(ex):
            return ex
        on_time, days_late = [], []
        for _, r in ex.iterrows():
            d = _to_dt(r["due_date"]).date()  # type: ignore[union-attr]
            s = _to_dt(r["ship_date"])
            if s is not None and s.date() <= d:
                on_time.append(1.0)
                days_late.append(0.0)
            else:
                on_time.append(0.0)
                days_late.append(float(((s.date() if s else as_of_d) - d).days))
        return ex.assign(_on_time=on_time, _late=[1.0 - x for x in on_time], _days_late=days_late,
                         _orders=1.0)

    def m_order_fulfillment(self, con: duckdb.DuckDBPyConnection, ctx: _Ctx) -> None:
        ex = self._orders(con, ctx)
        if ex is None:
            return
        if not len(ex):
            ctx.result.status = "insufficient"
            ctx.result.missing_inputs.append("no sales orders due in the selected scope/window")
            return
        ctx.result.coverage["sales_order"]["rows_used"] = int(ex["_record_id"].nunique())
        self._ratio_groups(ex, ctx, {"on_time_orders": ex["_on_time"], "due_orders": ex["_orders"],
                                     "late_orders": ex["_late"]},
                           lambda s: self._safe_div(s["on_time_orders"], s["due_orders"]))
        self._keep_records(ctx, "sales_order", ex)

    def m_late_orders(self, con: duckdb.DuckDBPyConnection, ctx: _Ctx) -> None:
        ex = self._orders(con, ctx)
        if ex is None:
            return
        late = ex[ex["_late"] > 0] if len(ex) else ex
        ctx.result.coverage["sales_order"]["rows_used"] = int(ex["_record_id"].nunique()) if len(ex) else 0
        self._ratio_groups(ex if len(ex) else pd.DataFrame({"_late": [], "_days_late": [], "_orders": []}), ctx,
                           {"late_orders": ex["_late"] if len(ex) else pd.Series(dtype=float),
                            "days_late_total": ex["_days_late"] if len(ex) else pd.Series(dtype=float),
                            "due_orders": ex["_orders"] if len(ex) else pd.Series(dtype=float)},
                           lambda s: s["late_orders"])
        n = ctx.result.components.get("late_orders", 0)
        ctx.result.components["avg_days_late"] = _r(ctx.result.components.get("days_late_total", 0) / n) if n else None
        if len(late):
            ctx.result.components["late_order_ids"] = sorted(str(x) for x in late["order_id"].unique())[:50]
        self._keep_records(ctx, "sales_order", late)


def _restore_minutes(items: Sequence[tuple[datetime | None, datetime | None, float, Any]]) -> tuple[float, float]:
    """(time to restore, naive sum) of one failure's repair rows.

    Rows with an interval are merged (union of half-open intervals), so one stoppage recorded
    once per affected line counts once. Rows without a start time cannot be placed in time; they
    are assumed to describe the same stoppage and contribute at most their maximum (never a sum).
    """
    raw = float(sum(m for _, _, m, _ in items))
    timed = sorted((s, e) for s, e, _, _ in items if s is not None and e is not None)
    total, cur_s, cur_e = 0.0, None, None
    for s, e in timed:
        if cur_e is None or s > cur_e:
            if cur_e is not None:
                total += (cur_e - cur_s).total_seconds() / 60.0  # type: ignore[operator]
            cur_s, cur_e = s, e
        elif e > cur_e:
            cur_e = e
    if cur_e is not None:
        total += (cur_e - cur_s).total_seconds() / 60.0  # type: ignore[operator]
    untimed = [m for s, e, m, _ in items if s is None or e is None]
    if untimed:
        total = max(total, max(untimed))
    return total, raw


def _r(v: float | None, nd: int = 10) -> float | None:
    return None if v is None else round(float(v), nd)


def _pname(s: str) -> str:
    from nexus.ingest.text import norm_key  # noqa: PLC0415 - transliterates non-Latin scripts too

    return norm_key(s) or re.sub(r"[^a-z0-9]+", "_", fold(s)).strip("_")


_HANDLERS: dict[str, Callable[[KpiEngine, duckdb.DuckDBPyConnection, _Ctx], None]] = {
    "availability": KpiEngine.m_availability,
    "performance": KpiEngine.m_performance,
    "quality_rate": KpiEngine.m_quality_rate,
    "oee": KpiEngine.m_oee,
    "downtime": KpiEngine.m_downtime,
    "planned_downtime": KpiEngine.m_planned_downtime,
    "unplanned_downtime": KpiEngine.m_unplanned_downtime,
    "mtbf": KpiEngine.m_mtbf,
    "mttr": KpiEngine.m_mttr,
    "defect_rate": KpiEngine.m_defect_rate,
    "output": KpiEngine.m_output,
    "throughput": KpiEngine.m_throughput,
    "capacity_utilization": KpiEngine.m_capacity_utilization,
    "order_fulfillment": KpiEngine.m_order_fulfillment,
    "late_orders": KpiEngine.m_late_orders,
    "scrap_rate": KpiEngine.m_scrap_rate,
    "rework_rate": KpiEngine.m_rework_rate,
    "lost_units": KpiEngine.m_lost_units,
    "downtime_cost": KpiEngine.m_downtime_cost,
}
IMPLEMENTED_METRICS: frozenset[str] = frozenset(_HANDLERS)


# --------------------------------------------------------------------------- tool packaging


def _fmt_value(v: float | None, unit: str) -> str:
    if v is None:
        return "undefined"
    if unit == "ratio":
        return f"{v * 100:.1f}%"
    if unit == "min":
        return f"{v:,.1f} min ({v / 60:,.2f} h)"
    return f"{v:,.2f} {unit}"


def _scope_text(res: KpiResult) -> str:
    parts = [f"{k}={','.join(v)}" for k, v in res.filters.items()]
    if res.time_range:
        parts.append(res.time_range.get("label") or f"{res.time_range['start']}..{res.time_range['end']}")
    return "; ".join(parts) or "all data"


def to_tool_result(res: KpiResult, warehouse_version: str | None = None) -> ToolResult:
    """Package a :class:`KpiResult` with computation + record evidence, findings and charts."""
    scope = _scope_text(res)
    status_map = {"ok": "ok", "insufficient": "insufficient", "error": "error"}
    if res.status != "ok":
        msg = f"{res.label}: cannot compute ({scope}) — " + "; ".join(res.missing_inputs + res.warnings)
        return ToolResult(tool="kpi_calculate", status=status_map[res.status], summary=msg,  # type: ignore[arg-type]
                          data=res.model_dump(mode="json"), warnings=res.warnings, coverage=res.coverage,
                          findings=[Finding(claim=msg, status=FindingStatus.insufficient)])
    evidence: list[EvidenceRef] = [EvidenceRef(
        id="E1", kind=EvidenceKind.computation, title=f"{res.label} ({scope})", formula=res.formula,
        inputs={"components": res.components, "filters": res.filters, "time_range": res.time_range,
                "time_grain": res.time_grain, "group_by": res.group_by, "assumptions": res.assumptions,
                "coverage": res.coverage},
        output=res.value, sql="; ".join(res.sql) or None, tool="kpi_calculate",
        preview=res.breakdown[:20], warehouse_version=warehouse_version,
    )]
    for i, (table, rows) in enumerate(res.records.items(), start=2):
        total = res.record_totals.get(table, len(rows))
        evidence.append(EvidenceRef(
            id=f"E{i}", kind=EvidenceKind.record, table=table, tool="kpi_calculate",
            title=f"{table} records used for {res.label}" + (f" (first {len(rows)} of {total})" if total > len(rows) else ""),
            record_ids=[r["_record_id"] for r in rows],
            locators=[SourceLocator(source_id=r.get("_source_id"), source_file=r.get("_source_file"),
                                    sheet=r.get("_source_sheet"), row=r.get("_source_row"), record_id=r["_record_id"])
                      for r in rows],
            row_count=total, warehouse_version=warehouse_version,
        ))
    ev_ids = [e.id for e in evidence]
    claim = f"{res.label} = {_fmt_value(res.value, res.unit)} ({scope})"
    if res.value is None and res.undefined_reason:
        claim = f"{res.label} is undefined ({scope}): {res.undefined_reason}"
    charts: list[dict[str, Any]] = []
    if res.breakdown:
        series_keys = [DIM_COL[d] for d in res.group_by]
        if res.time_grain:
            spec = ChartSpec(type="line", title=f"{res.label} by {res.time_grain}", x="period", y=["value"],
                             data=res.breakdown, unit=res.unit, evidence_ids=["E1"])
        else:
            spec = ChartSpec(type="bar", title=f"{res.label} by {', '.join(res.group_by)}",
                             x=series_keys[0] if series_keys else None, y=["value"], data=res.breakdown,
                             unit=res.unit, evidence_ids=["E1"])
        d = spec.model_dump()
        d["series"] = series_keys if res.time_grain else []
        charts.append(d)
    return ToolResult(
        tool="kpi_calculate", status="ok", summary=claim, data=res.model_dump(mode="json"), evidence=evidence,
        findings=[Finding(claim=claim, status=FindingStatus.verified if res.value is not None else FindingStatus.insufficient,
                          evidence_ids=ev_ids, notes="; ".join(res.assumptions) or None)],
        warnings=res.warnings, coverage=res.coverage, charts=charts,
    )


def compute_kpi(connection: Any, metric: str, layer: SemanticLayer | None = None, **kwargs: Any) -> KpiResult:
    """Convenience: ``compute_kpi(con, "oee", line="L1", time_expression="last week")``."""
    return KpiEngine(connection, layer=layer).compute(KpiParams(metric=metric, **kwargs))


def kpi_tool(ctx: Any, params: KpiParams) -> ToolResult:
    """Tool entry point (register with ``@tool("kpi_calculate", ..., KpiParams, category="analytics")``).

    ``ctx`` may be an ``AppContext`` (uses ``ctx.connect()``, ``ctx.settings.as_of``,
    ``ctx.version``), a DuckDB connection or a connection factory.
    """
    if isinstance(ctx, duckdb.DuckDBPyConnection) or (callable(ctx) and not hasattr(ctx, "connect")):
        conn, version, as_of, layer = ctx, None, None, None
    else:
        conn = ctx.connect
        version = getattr(ctx, "version", None)
        settings = getattr(ctx, "settings", None)
        as_of = getattr(settings, "as_of", None) if settings is not None else None
        sem = getattr(ctx, "semantic", None)
        layer = sem if isinstance(sem, SemanticLayer) else None
    engine = KpiEngine(conn, layer=layer, as_of=as_of or None, warehouse_version=version)
    return to_tool_result(engine.compute(params), warehouse_version=version)
