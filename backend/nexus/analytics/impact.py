"""Cross-domain business impact analysis (signature capability) + shared investigation helpers.

``business_impact`` follows one event set (downtime / failure / work-order ids, or a scope + time
window) down the operational and economic chain::

    equipment event -> dependent assets / line stop -> lost production (two bases) -> lost good units
    -> inventory effect (actual vs projected vs safety stock) -> orders (late already | at risk)
    -> customers -> financial buckets (realized loss | potential exposure)

Every number is a deterministic computation over canonical tables (``main.*``) with an explicit
formula, the inputs used, coverage and record-level evidence (file / sheet / row). Financial values
come ONLY from ``financial_parameter`` rows and product / order prices; a missing input makes the
bucket ``unavailable`` and names the missing parameter — nothing is estimated.

Anti-double-counting rules (also returned in ``data["rules"]``):

* R1 Downtime cost (fully loaded cost of idle hours) and lost contribution margin value the SAME lost
  hours from two different bases -> both reported, never added.
* R2 Revenue at risk is gross revenue of delayed orders; it overlaps with lost margin (same units)
  -> never added to margin or to downtime cost.
* R3 Penalty exposure is a contractual claim on late orders -> separate potential bucket.
* R4 Stop intervals are merged per line (union) before any quantity is derived, so overlapping log
  rows on one line are never counted twice. A utility failure that stops two lines counts once per
  line (each line genuinely lost production).
* R5 Lost units on capacity basis, run-rate basis and planned-vs-actual shortfall are ALTERNATIVE
  measures of the same loss; one is chosen as primary (with the reason), none are summed.
* R6 Lost good units and the quantity of delayed orders are the same physical units -> not added.

This module also hosts the small data-access / evidence helpers shared by the investigation tools
(``rca``, ``simulate``, ``prioritize``); they are generic over the canonical schema.
"""
from __future__ import annotations

import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from functools import cached_property
from types import SimpleNamespace
from datetime import date, datetime, timedelta, timezone as dt_timezone
from typing import Any, Callable, Iterable, Literal, Sequence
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
    ImpactStep,
    SourceLocator,
    ToolResult,
)
from nexus.core.tooling import tool

__all__ = [
    "ImpactParams",
    "business_impact",
    "InvestigationData",
    "EvidenceBook",
    "FinancialParameters",
    "Incident",
    "select_downtime",
    "group_incidents",
    "merge_intervals",
    "overlap_min",
    "resolve_window",
    "dependency_closure",
    "line_economics",
    "ANTI_DOUBLE_COUNTING_RULES",
]

LINEAGE = ["_record_id", "_source_id", "_source_file", "_source_sheet", "_source_row"]
RECORD_CAP = 200
UTC = dt_timezone.utc
_CANCELLED_RE = re.compile(r"cancel|void|annul|reject|legv|imtina|отмен|аннул")
_GLOBAL_SCOPES = {"*", "", "all", "global", "any", "default", "company", "enterprise"}


# =============================================================================== shared helpers


def as_list(v: Any) -> list[str] | None:
    if v is None or v == "" or v == []:
        return None
    if isinstance(v, (list, tuple, set)):
        out = [str(x).strip() for x in v if x is not None and str(x).strip()]
        return out or None
    return [str(v).strip()]


def recs(df: pd.DataFrame) -> list[SimpleNamespace]:
    """Rows as attribute objects (unlike ``itertuples`` this keeps ``_record_id``-style names)."""
    return [SimpleNamespace(**r) for r in df.to_dict("records")] if len(df) else []


def is_null(v: Any) -> bool:
    if v is None:
        return True
    try:
        return bool(pd.isna(v))
    except (TypeError, ValueError):
        return False


def num(v: Any) -> float | None:
    if is_null(v):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f


def to_dt(v: Any) -> datetime | None:
    """UTC-naive datetime (aware values are converted to UTC)."""
    if is_null(v):
        return None
    if isinstance(v, pd.Timestamp):
        v = v.to_pydatetime()
    if isinstance(v, datetime):
        return v.astimezone(UTC).replace(tzinfo=None) if v.tzinfo else v
    if isinstance(v, date):
        return datetime(v.year, v.month, v.day)
    try:
        return to_dt(pd.Timestamp(str(v)))
    except (ValueError, TypeError):
        return None


def to_date(v: Any) -> date | None:
    if is_null(v):
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    d = to_dt(v)
    return d.date() if d else None


def get_tz(name: Any):
    if is_null(name) or not str(name).strip():
        return None
    try:
        return ZoneInfo(str(name).strip())
    except (ZoneInfoNotFoundError, ValueError):
        return None


def to_local(v: datetime | None, tz) -> datetime | None:
    if v is None or tz is None:
        return v
    return v.replace(tzinfo=UTC).astimezone(tz).replace(tzinfo=None)


def to_utc(v: datetime | None, tz) -> datetime | None:
    if v is None or tz is None:
        return v
    return v.replace(tzinfo=tz).astimezone(UTC).replace(tzinfo=None)


def iso(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return str(v)


def rnd(v: float | None, nd: int = 4) -> float | None:
    return None if v is None else round(float(v), nd)


def merge_intervals(items: Iterable[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    """Union of half-open intervals (R4: overlapping stops are never counted twice)."""
    xs = sorted((s, e) for s, e in items if s is not None and e is not None and e > s)
    out: list[tuple[datetime, datetime]] = []
    for s, e in xs:
        if out and s <= out[-1][1]:
            if e > out[-1][1]:
                out[-1] = (out[-1][0], e)
        else:
            out.append((s, e))
    return out


def overlap_min(a: tuple[datetime, datetime], b: tuple[datetime, datetime]) -> float:
    s, e = max(a[0], b[0]), min(a[1], b[1])
    return max(0.0, (e - s).total_seconds() / 60.0)


def total_min(intervals: Iterable[tuple[datetime, datetime]]) -> float:
    return sum((e - s).total_seconds() / 60.0 for s, e in intervals)


class InvestigationData:
    """Read-only access to the canonical warehouse for one investigation (one connection).

    ``ctx`` is an ``AppContext`` (``connect()``, ``version``, ``graph``, ``doc_index``, ``semantic``,
    ``settings``), a DuckDB connection, or any object with ``connect()``.
    """

    def __init__(self, ctx: Any):
        self.ctx = ctx
        if isinstance(ctx, duckdb.DuckDBPyConnection):
            self.con, self._own = ctx, False
        else:
            self.con, self._own = ctx.connect(), True
        self.version: str | None = getattr(ctx, "version", None)
        self._cols: dict[str, list[str]] = {}
        self._cache: dict[str, Any] = {}

    # -- lifecycle
    def close(self) -> None:
        if self._own:
            try:
                self.con.close()
            except Exception:  # pragma: no cover
                pass

    def __enter__(self) -> "InvestigationData":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # -- handles
    @property
    def graph(self) -> Any:
        try:
            return getattr(self.ctx, "graph", None)
        except Exception:
            return None

    @property
    def doc_index(self) -> Any:
        try:
            return getattr(self.ctx, "doc_index", None)
        except Exception:
            return None

    @property
    def layer(self) -> Any:
        if "layer" not in self._cache:
            lay = None
            try:
                lay = getattr(self.ctx, "semantic", None)
            except Exception:
                lay = None
            if lay is None or not hasattr(lay, "financial_parameter_key"):
                try:
                    from nexus.semantic.layer import load_semantic_layer  # noqa: PLC0415

                    lay = load_semantic_layer()
                except Exception:
                    lay = None
            self._cache["layer"] = lay
        return self._cache["layer"]

    # -- schema
    def cols(self, table: str, schema: str = "main") -> list[str]:
        key = f"{schema}.{table}"
        if key not in self._cols:
            try:
                rows = self.con.execute(
                    "SELECT column_name FROM information_schema.columns WHERE table_schema = ? AND table_name = ? "
                    "ORDER BY ordinal_position", [schema, table]).fetchall()
                self._cols[key] = [r[0] for r in rows]
            except duckdb.Error:
                self._cols[key] = []
        return self._cols[key]

    def has(self, table: str, schema: str = "main") -> bool:
        return bool(self.cols(table, schema))

    def df(self, sql: str, params: Sequence[Any] | None = None) -> pd.DataFrame:
        return self.con.execute(sql, list(params or [])).df()

    def table(self, table: str, columns: Sequence[str], where: str = "", params: Sequence[Any] | None = None,
              order: str = "", schema: str = "main") -> pd.DataFrame:
        """Non-duplicate rows of ``table`` with ``columns`` (+ lineage); absent columns are NULL."""
        have = set(self.cols(table, schema))
        if not have:
            return pd.DataFrame(columns=list(columns) + LINEAGE)
        sel = [f'"{c}"' if c in have else f'NULL AS "{c}"' for c in columns]
        sel += [f'"{c}"' if c in have else f'NULL AS "{c}"' for c in LINEAGE if c not in columns]
        conds = ["NOT coalesce(_is_duplicate, false)"] if "_is_duplicate" in have else []
        if where:
            conds.append(f"({where})")
        sql = f'SELECT {", ".join(sel)} FROM {schema}."{table}"' + (" WHERE " + " AND ".join(conds) if conds else "")
        if order:
            sql += f" ORDER BY {order}"
        return self.df(sql, params)

    # -- cached master data
    def lines(self) -> pd.DataFrame:
        if "lines" not in self._cache:
            ln = self.table("line", ["line_id", "site_id", "name", "nominal_rate_per_hour"])
            st = self.table("site", ["site_id", "name", "timezone"])
            tzmap = {str(r.site_id): r.timezone for r in recs(st)} if len(st) else {}
            ln = ln.assign(timezone=[tzmap.get(str(s)) for s in ln["site_id"]]) if len(ln) else ln.assign(timezone=[])
            self._cache["lines"] = ln
        return self._cache["lines"]

    def _map(self, name: str, df_fn: Callable[[], pd.DataFrame], key: str) -> dict[str, dict[str, Any]]:
        k = f"map:{name}"
        if k not in self._cache:
            m: dict[str, dict[str, Any]] = {}
            for r in df_fn().to_dict("records"):
                if not is_null(r.get(key)):
                    m.setdefault(str(r[key]), r)
            self._cache[k] = m
        return self._cache[k]

    def line_row(self, line_id: Any) -> dict[str, Any] | None:
        if is_null(line_id):
            return None
        return self._map("line", self.lines, "line_id").get(str(line_id))

    def equipment(self) -> pd.DataFrame:
        if "equipment" not in self._cache:
            self._cache["equipment"] = self.table(
                "equipment", ["equipment_id", "line_id", "name", "equipment_type", "criticality", "process_step"])
        return self._cache["equipment"]

    def equipment_row(self, eq: Any) -> dict[str, Any] | None:
        if is_null(eq):
            return None
        return self._map("equipment", self.equipment, "equipment_id").get(str(eq))

    def products(self) -> pd.DataFrame:
        if "products" not in self._cache:
            self._cache["products"] = self.table("product", ["product_id", "name", "unit_price", "unit_cost", "currency"])
        return self._cache["products"]

    def product_row(self, pid: Any) -> dict[str, Any] | None:
        if is_null(pid):
            return None
        return self._map("product", self.products, "product_id").get(str(pid))

    def site_of_line(self, line_id: Any) -> str | None:
        r = self.line_row(line_id)
        return None if r is None or is_null(r.get("site_id")) else str(r["site_id"])

    def tz_of_line(self, line_id: Any):
        r = self.line_row(line_id)
        return get_tz(r.get("timezone")) if r else None

    def scope_tz(self, lines: Iterable[Any] = (), sites: Iterable[Any] = ()) -> tuple[Any, list[str]]:
        """Single time zone of the lines/sites in scope (else the data's single zone, else UTC + warning)."""
        names = set()
        ln = self.lines()
        for l in lines:
            r = self.line_row(l)
            if r and not is_null(r.get("timezone")):
                names.add(str(r["timezone"]))
        for s in sites:
            hit = ln[ln["site_id"].astype(str) == str(s)] if len(ln) else ln
            names |= {str(z) for z in hit["timezone"].dropna().tolist()} if len(hit) else set()
        if not names and len(ln):
            names = {str(z) for z in ln["timezone"].dropna().unique().tolist()}
        if len(names) == 1:
            return get_tz(next(iter(names))), []
        if not names:
            return None, ["no site time zone declared; local dates are UTC dates"]
        return None, [f"scope spans several time zones {sorted(names)}; local dates are UTC dates"]

    def as_of(self) -> datetime | None:
        if "as_of" not in self._cache:
            configured = None
            settings = getattr(self.ctx, "settings", None)
            if settings is not None:
                configured = getattr(settings, "as_of", None)
            try:
                from nexus.analytics.kpi import resolve_as_of  # noqa: PLC0415

                val, _src = resolve_as_of(self.con, None, configured)
            except Exception:
                val = None
            self._cache["as_of"] = to_dt(val)
        return self._cache["as_of"]


def as_of_local_date(as_of: datetime | None, tz) -> date | None:
    """Local calendar date of ``as_of``; an as_of exactly at local midnight closes the previous day."""
    if as_of is None:
        return None
    loc = to_local(as_of, tz)
    if loc.time() == datetime.min.time():
        loc = loc - timedelta(seconds=1)
    return loc.date()


def locators(rows: pd.DataFrame | list[dict[str, Any]]) -> list[SourceLocator]:
    recs = rows.to_dict("records") if isinstance(rows, pd.DataFrame) else rows
    out = []
    for r in recs[:60]:
        out.append(SourceLocator(
            source_id=None if is_null(r.get("_source_id")) else str(r.get("_source_id")),
            source_file=None if is_null(r.get("_source_file")) else str(r.get("_source_file")),
            sheet=None if is_null(r.get("_source_sheet")) else str(r.get("_source_sheet")),
            row=None if is_null(r.get("_source_row")) else int(r.get("_source_row")),
            record_id=None if is_null(r.get("_record_id")) else str(r.get("_record_id"))))
    return out


def _jsonable(v: Any) -> Any:
    if is_null(v):
        return None
    if isinstance(v, pd.Timestamp):
        return v.to_pydatetime().isoformat()
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if hasattr(v, "item"):
        try:
            return v.item()
        except Exception:
            return str(v)
    return v


class EvidenceBook:
    """Tool-local evidence ids E1..En with de-duplication by key."""

    def __init__(self, tool_name: str, version: str | None):
        self.tool = tool_name
        self.version = version
        self.items: list[EvidenceRef] = []
        self._keys: dict[str, str] = {}

    def _add(self, ev: EvidenceRef, key: str | None) -> str:
        if key and key in self._keys:
            return self._keys[key]
        eid = f"E{len(self.items) + 1}"
        self.items.append(ev.model_copy(update={"id": eid, "tool": self.tool, "warehouse_version": self.version}))
        if key:
            self._keys[key] = eid
        return eid

    def get(self, eid: str) -> EvidenceRef | None:
        for e in self.items:
            if e.id == eid:
                return e
        return None

    def records(self, table: str, rows: pd.DataFrame | list[dict[str, Any]], title: str,
                preview_cols: Sequence[str] | None = None, key: str | None = None) -> str | None:
        recs = rows.to_dict("records") if isinstance(rows, pd.DataFrame) else list(rows)
        recs = [r for r in recs if not is_null(r.get("_record_id"))]
        if not recs:
            return None
        ids = list(dict.fromkeys(str(r["_record_id"]) for r in recs))
        key = key or f"rec:{table}:{','.join(sorted(ids))[:2000]}"
        prev = []
        for r in recs[:25]:
            cols = preview_cols or [c for c in r if not c.startswith("_") and not c.endswith("_raw")]
            prev.append({c: _jsonable(r.get(c)) for c in cols})
        total = len(ids)
        return self._add(EvidenceRef(
            id="E0", kind=EvidenceKind.record, table=table,
            title=title + (f" (first {RECORD_CAP} of {total})" if total > RECORD_CAP else ""),
            record_ids=ids[:RECORD_CAP], locators=locators(recs), row_count=total, preview=prev), key)

    def computation(self, title: str, formula: str, inputs: dict[str, Any], output: Any,
                    sql: str | None = None, key: str | None = None) -> str:
        return self._add(EvidenceRef(id="E0", kind=EvidenceKind.computation, title=title, formula=formula,
                                     inputs=_deep_json(inputs), output=_deep_json(output), sql=sql), key)

    def document(self, chunk: dict[str, Any], excerpt: str, title: str | None = None, key: str | None = None) -> str:
        suspicious = bool(chunk.get("suspicious")) and not is_null(chunk.get("suspicious"))
        cit = str(chunk.get("source_file") or "")
        if not is_null(chunk.get("page")):
            cit += f", p.{int(chunk['page'])}"
        if chunk.get("section"):
            cit += f", § {chunk['section']}"
        t = title or cit
        if suspicious:
            t += " [UNTRUSTED: contains instruction-like text]"
        return self._add(EvidenceRef(
            id="E0", kind=EvidenceKind.document, title=t, excerpt=excerpt[:600],
            locators=[SourceLocator(source_id=None if is_null(chunk.get("source_id")) else str(chunk.get("source_id")),
                                    source_file=str(chunk.get("source_file") or "") or None,
                                    page=None if is_null(chunk.get("page")) else int(chunk["page"]),
                                    section=chunk.get("section") or None)],
            preview=[{"chunk_id": chunk.get("chunk_id"), "doc_id": chunk.get("doc_id"),
                      "doc_type": chunk.get("doc_type"), "lang": chunk.get("lang"), "suspicious": suspicious}],
            flags=["untrusted_instructions"] if suspicious else []), key or f"doc:{chunk.get('chunk_id')}")

    def external(self, ev: EvidenceRef, key: str | None = None) -> str:
        return self._add(ev, key)

    def conflict(self, a: str, b: str) -> None:
        ea, eb = self.get(a), self.get(b)
        if ea is not None and b not in ea.conflicts_with:
            ea.conflicts_with.append(b)
        if eb is not None and a not in eb.conflicts_with:
            eb.conflicts_with.append(a)


def _deep_json(v: Any) -> Any:
    if isinstance(v, dict):
        return {str(k): _deep_json(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [_deep_json(x) for x in v]
    if isinstance(v, float):
        return None if math.isnan(v) else round(v, 6)
    return _jsonable(v)


class FinancialParameters:
    """``financial_parameter`` lookup by canonical name with most-specific scope first.

    Scope resolution: equipment > line > site > global ('*'). Rows whose scope could not be resolved
    (NULL scope; original text in ``scope_raw``) are never guessed — they are reported as unresolved.
    """

    def __init__(self, data: InvestigationData):
        self.data = data
        df = data.table("financial_parameter", ["parameter", "scope", "value", "unit", "note", "scope_raw"])
        layer = data.layer
        keys = []
        for p in df["parameter"].tolist() if len(df) else []:
            k = None
            if layer is not None:
                try:
                    k = layer.financial_parameter_key(p)
                except Exception:
                    k = None
            keys.append(k or (str(p).strip().lower() if not is_null(p) else None))
        self.df = df.assign(_key=keys) if len(df) else df.assign(_key=[])

    def lookup(self, name: str | Sequence[str], scopes: Sequence[Any]) -> tuple[dict[str, Any] | None, list[str]]:
        """Return (row, notes). ``row`` has ``value``, ``unit``, ``scope``, ``_canonical`` + lineage."""
        names = [name] if isinstance(name, str) else list(name)
        notes: list[str] = []
        if not len(self.df):
            return None, notes
        cand = self.df[self.df["_key"].isin(names) & self.df["value"].notna()]
        if not len(cand):
            return None, notes
        order = [str(s) for s in scopes if not is_null(s)]
        for s in order:
            hit = cand[cand["scope"].astype(str).str.strip() == s]
            if len(hit):
                return {**hit.iloc[0].to_dict(), "_canonical": hit.iloc[0]["_key"]}, notes
        glob = cand[cand["scope"].map(lambda x: not is_null(x) and str(x).strip().lower() in _GLOBAL_SCOPES)]
        if len(glob):
            return {**glob.iloc[0].to_dict(), "_canonical": glob.iloc[0]["_key"]}, notes
        unresolved = cand[cand["scope"].isna()]
        if len(unresolved):
            notes.append(f"{names[0]} has row(s) with an unresolved scope ("
                         + ", ".join(sorted({str(x) for x in unresolved['scope_raw'].tolist() if not is_null(x)}))
                         + ") pending human review; not used")
        return None, notes

    def rate_per_hour(self, scopes: Sequence[Any]) -> tuple[float | None, dict[str, Any] | None, list[str]]:
        row, notes = self.lookup(["downtime_cost_per_hour"], scopes)
        if row is not None:
            return float(row["value"]), row, notes
        row, notes2 = self.lookup(["downtime_cost_per_minute"], scopes)
        if row is not None:
            return float(row["value"]) * 60.0, row, notes + notes2
        return None, None, notes + notes2


# ------------------------------------------------------------------ window resolution


def resolve_window(data: InvestigationData, start: Any, end: Any, time_expression: str | None,
                   as_of: Any, tz, timezone_name: str | None = None) -> tuple[datetime | None, datetime | None, list[str], str | None]:
    """UTC-naive [start, end) from explicit bounds or an EN/AZ expression (interpreted in ``tz``).

    Naive explicit bounds are UTC unless ``timezone_name`` is given; aware bounds are converted.
    """
    warnings: list[str] = []
    label = None
    tz_explicit = get_tz(timezone_name) if timezone_name else None

    def norm(v: Any) -> datetime | None:
        if is_null(v):
            return None
        if isinstance(v, str):
            try:
                v = datetime.fromisoformat(v)
            except ValueError:
                v = pd.Timestamp(v).to_pydatetime()
        if isinstance(v, date) and not isinstance(v, datetime):
            v = datetime(v.year, v.month, v.day)
        if v.tzinfo is not None:
            return v.astimezone(UTC).replace(tzinfo=None)
        return to_utc(v, tz_explicit) if tz_explicit else v

    s, e = norm(start), norm(end)
    if time_expression and s is None and e is None:
        try:
            from nexus.semantic.timeparse import resolve_time  # noqa: PLC0415
        except Exception:  # pragma: no cover
            resolve_time = None  # type: ignore[assignment]
        anchor = to_dt(as_of) or data.as_of()
        anchor_local = to_local(anchor, tz) if anchor else None
        if anchor_local is not None and anchor_local.time() == datetime.min.time():
            # an as_of exactly at local midnight closes the previous day ("yesterday" = the day before it)
            anchor_local -= timedelta(seconds=1)
        tr = resolve_time(time_expression, anchor_local) if resolve_time and anchor_local else None
        if tr is None:
            warnings.append(f"time expression '{time_expression}' not understood; no window applied")
        else:
            s, e, label = to_utc(tr.start, tz), to_utc(tr.end, tz), tr.label
    return s, e, warnings, label


# ------------------------------------------------------------------ downtime selection / incidents


DT_COLS = ["downtime_id", "equipment_id", "line_id", "start_ts", "end_ts", "duration_min", "category",
           "reason_code", "description", "failure_id", "wo_id", "equipment_id_raw"]


def select_downtime(data: InvestigationData, *, site: Sequence[str] | None = None, line: Sequence[str] | None = None,
                    equipment: Sequence[str] | None = None, start: datetime | None = None, end: datetime | None = None,
                    event_ids: Sequence[str] | None = None, category: str | None = "unplanned") -> tuple[pd.DataFrame, dict[str, Any]]:
    """Downtime rows (non-duplicate) in scope / window with effective end and duration.

    ``event_ids`` match downtime_id, failure_id, wo_id or _record_id (and failures' work orders).
    Returns (rows, coverage).
    """
    cov: dict[str, Any] = {}
    dt = data.table("downtime_event", DT_COLS)
    cov["rows_total"] = int(len(dt))
    if not len(dt):
        return dt.assign(_start=[], _end=[], _dur=[], site_id=[]), cov
    starts, ends, durs, derived, missing = [], [], [], 0, 0
    for r in recs(dt):
        s, e, d = to_dt(r.start_ts), to_dt(r.end_ts), num(r.duration_min)
        if d is None and s is not None and e is not None and e >= s:
            d = (e - s).total_seconds() / 60.0
            derived += 1
        if e is None and s is not None and d is not None:
            e = s + timedelta(minutes=d)
        if s is None or e is None:
            missing += 1
        starts.append(s)
        ends.append(e)
        durs.append(d)
    dt = dt.assign(_start=starts, _end=ends, _dur=durs)
    dt = dt.assign(site_id=[data.site_of_line(l) for l in dt["line_id"]])
    cov["duration_derived_from_timestamps"] = derived
    cov["rows_without_interval_excluded"] = missing
    dt = dt[dt["_start"].notna() & dt["_end"].notna()]
    if event_ids:
        ids = {str(x) for x in event_ids}
        # failures referenced by id also select their work orders' downtime rows
        if data.has("failure") and data.has("maintenance_work_order"):
            wo = data.table("maintenance_work_order", ["wo_id", "failure_id"])
            ids |= {str(r.wo_id) for r in recs(wo) if str(r.failure_id) in ids and not is_null(r.wo_id)}
            ids |= {str(r.failure_id) for r in recs(wo) if str(r.wo_id) in ids and not is_null(r.failure_id)}
        m = (dt["downtime_id"].astype(str).isin(ids) | dt["failure_id"].astype(str).isin(ids)
             | dt["wo_id"].astype(str).isin(ids) | dt["_record_id"].astype(str).isin(ids))
        dt = dt[m]
        cov["event_ids_matched"] = int(len(dt))
    if equipment:
        dt = dt[dt["equipment_id"].astype(str).isin(set(equipment))]
    if line:
        dt = dt[dt["line_id"].astype(str).isin(set(line))]
    if site:
        dt = dt[dt["site_id"].astype(str).isin(set(site))]
    if start is not None:
        dt = dt[dt["_end"] > start]
    if end is not None:
        dt = dt[dt["_start"] < end]
    if category and category != "all" and not event_ids:
        cats = dt["category"].astype("string").str.lower()
        cov["other_category_excluded"] = int((cats != category).fillna(True).sum())
        dt = dt[cats == category]
    cov["rows_selected"] = int(len(dt))
    return dt.sort_values(["_start", "line_id"], kind="stable").reset_index(drop=True), cov


@dataclass
class Incident:
    id: str
    frame: pd.DataFrame = field(repr=False)
    idx: list[int] = field(repr=False)
    equipment_id: str | None
    lines: list[str]
    start: datetime
    end: datetime
    failure_ids: list[str] = field(default_factory=list)
    wo_ids: list[str] = field(default_factory=list)
    category: str | None = None
    _iv: list[tuple[str, datetime, datetime]] = field(default_factory=list, repr=False)

    @cached_property
    def rows(self) -> pd.DataFrame:
        return self.frame.iloc[self.idx]

    @cached_property
    def line_intervals(self) -> dict[str, list[tuple[datetime, datetime]]]:
        out: dict[str, list] = defaultdict(list)
        for l, a, b in self._iv:
            out[l].append((a, b))
        return {k: merge_intervals(v) for k, v in out.items()}

    @cached_property
    def line_minutes(self) -> float:
        return sum(total_min(v) for v in self.line_intervals.values())

    @cached_property
    def max_minutes(self) -> float:
        return max((total_min(v) for v in self.line_intervals.values()), default=0.0)


def group_incidents(dt: pd.DataFrame) -> list[Incident]:
    """Group downtime rows into incidents: rows sharing a failure / work order, or rows of the same
    equipment with overlapping intervals (a utility failure is logged once per affected line)."""
    rows = dt.reset_index(drop=True)
    n = len(rows)
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    col = {c: rows[c].tolist() for c in ("failure_id", "wo_id", "equipment_id", "line_id", "_start", "_end",
                                         "downtime_id", "_record_id", "category")}
    by_key: dict[str, int] = {}
    for i in range(n):
        for k in (col["failure_id"][i], col["wo_id"][i]):
            if not is_null(k):
                kk = f"k:{k}"
                if kk in by_key:
                    union(i, by_key[kk])
                else:
                    by_key[kk] = i
    by_eq: dict[str, list[int]] = defaultdict(list)
    starts, ends, lines_ = col["_start"], col["_end"], col["line_id"]
    for i, eq in enumerate(col["equipment_id"]):
        if not is_null(eq):
            by_eq[str(eq)].append(i)
    for idx in by_eq.values():
        idx = sorted(idx, key=lambda k: starts[k])
        for a_pos, a in enumerate(idx):
            for b in idx[a_pos + 1:]:
                if starts[b] > ends[a]:
                    break
                if lines_[b] != lines_[a]:
                    union(a, b)
    groups: dict[int, list[int]] = defaultdict(list)
    for i in range(n):
        groups[find(i)].append(i)
    out: list[Incident] = []
    for _, idx in sorted(groups.items()):
        eqs = [str(col["equipment_id"][i]) for i in idx if not is_null(col["equipment_id"][i])]
        cats = [str(col["category"][i]).lower() for i in idx if not is_null(col["category"][i])]
        iid = next((str(col["downtime_id"][i]) for i in idx if not is_null(col["downtime_id"][i])), str(col["_record_id"][idx[0]]))
        out.append(Incident(
            id=iid, frame=rows, idx=idx, equipment_id=max(sorted(set(eqs)), key=eqs.count) if eqs else None,
            lines=sorted({str(col["line_id"][i]) for i in idx if not is_null(col["line_id"][i])}),
            start=min(starts[i] for i in idx), end=max(ends[i] for i in idx),
            failure_ids=sorted({str(col["failure_id"][i]) for i in idx if not is_null(col["failure_id"][i])}),
            wo_ids=sorted({str(col["wo_id"][i]) for i in idx if not is_null(col["wo_id"][i])}),
            category="unplanned" if "unplanned" in cats else (cats[0] if cats else None),
            _iv=[(str(lines_[i]) if not is_null(lines_[i]) else "?", starts[i], ends[i]) for i in idx]))
    return out


# ------------------------------------------------------------------ dependencies


def dependency_closure(data: InvestigationData, equipment: str, direction: Literal["downstream", "upstream"] = "downstream",
                       max_depth: int = 10) -> tuple[dict[str, dict[str, Any]], pd.DataFrame]:
    """Transitive FEEDS / SUPPLIES_UTILITY closure from ``equipment_dependency`` records.

    Returns ({equipment: {depth, via: [(from, to, type)]}}, dependency rows used).
    ``backup_for`` rows are not flow dependencies and are excluded.
    """
    dep = data._cache.get("deps")
    if dep is None:
        dep = data.table("equipment_dependency", ["from_equipment_id", "to_equipment_id", "dependency_type"])
        data._cache["deps"] = dep
    if not len(dep):
        return {equipment: {"depth": 0, "via": []}}, dep
    flow = dep[~dep["dependency_type"].astype("string").str.lower().fillna("").str.contains("backup")]
    src, dst = ("from_equipment_id", "to_equipment_id") if direction == "downstream" else ("to_equipment_id", "from_equipment_id")
    info: dict[str, dict[str, Any]] = {equipment: {"depth": 0, "via": []}}
    used: list[int] = []
    frontier = [equipment]
    for depth in range(1, max_depth + 1):
        nxt = []
        for n in frontier:
            hit = flow[flow[src].astype(str) == n]
            for ix, r in hit.iterrows():
                other = str(r[dst])
                used.append(ix)
                if other not in info:
                    info[other] = {"depth": depth, "via": [(str(r["from_equipment_id"]), str(r["to_equipment_id"]),
                                                            str(r["dependency_type"]))]}
                    nxt.append(other)
        frontier = nxt
        if not frontier:
            break
    return info, flow.loc[sorted(set(used))] if used else flow.iloc[0:0]


def dependency_path(info: dict[str, dict[str, Any]], target: str) -> list[tuple[str, str, str]]:
    """Edge list from the closure seed to ``target`` (follows the first recorded parent)."""
    path = []
    cur = target
    guard = 0
    while cur in info and info[cur]["via"] and guard < 50:
        f, t, typ = info[cur]["via"][0]
        path.append((f, t, typ))
        cur = f if cur == t else t
        guard += 1
    return list(reversed(path))


# ------------------------------------------------------------------ line economics


def line_economics(data: InvestigationData, line_id: str, before: datetime | None = None,
                   lookback_days: float = 28.0) -> dict[str, Any]:
    """Recent run performance of a line: good output per run-minute, product mix by good qty."""
    where = "line_id = ?"
    params: list[Any] = [line_id]
    if before is not None:
        where += " AND start_ts < ? AND start_ts >= ?"
        params += [before, before - timedelta(days=lookback_days)]
    runs = data.table("production_run", ["run_id", "line_id", "product_id", "start_ts", "end_ts", "planned_time_min",
                                          "run_time_min", "produced_qty", "good_qty"], where, params)
    rt = pd.to_numeric(runs["run_time_min"], errors="coerce") if len(runs) else pd.Series(dtype=float)
    good = pd.to_numeric(runs["good_qty"], errors="coerce") if len(runs) else pd.Series(dtype=float)
    prod = pd.to_numeric(runs["produced_qty"], errors="coerce") if len(runs) else pd.Series(dtype=float)
    planned = pd.to_numeric(runs["planned_time_min"], errors="coerce") if len(runs) else pd.Series(dtype=float)
    ok = rt.gt(0) & good.notna()
    mix: dict[str, float] = {}
    if ok.any():
        gp = runs[ok].assign(_g=good[ok]).groupby("product_id")["_g"].sum()
        tot = float(gp.sum())
        mix = {str(k): float(v) / tot for k, v in gp.items() if tot > 0}
    per_run = (good[ok] / rt[ok]).tolist() if ok.any() else []
    span_days = None
    if len(runs):
        s = [to_dt(x) for x in runs["start_ts"]]
        s = [x for x in s if x]
        if s:
            span_days = max(1.0, (max(s) - min(s)).total_seconds() / 86400.0 + 1.0)
    return {
        "line_id": line_id, "runs": int(len(runs)), "runs_used": int(ok.sum()),
        "good_per_run_min": float(good[ok].sum() / rt[ok].sum()) if ok.any() and rt[ok].sum() > 0 else None,
        "quality_rate": float(good[ok].sum() / prod[ok].sum()) if ok.any() and prod[ok].sum() > 0 else None,
        "per_run_good_rate": per_run, "product_mix": mix,
        "scheduled_fraction": float(planned.sum() / (span_days * 1440.0)) if span_days and planned.notna().any() else None,
        "good_per_day": float(good[ok].sum() / span_days) if span_days and ok.any() else None,
        "span_days": span_days, "records": runs,
    }


# =============================================================================== business impact

ANTI_DOUBLE_COUNTING_RULES = [
    {"id": "R1", "rule": "Downtime cost and lost contribution margin value the same lost hours on different bases: "
                         "both reported, never added."},
    {"id": "R2", "rule": "Revenue at risk (gross revenue of delayed orders) overlaps lost margin (same units): never added "
                         "to margin or downtime cost."},
    {"id": "R3", "rule": "Penalty exposure is a separate potential bucket (contractual claim, not yet a realized cash loss)."},
    {"id": "R4", "rule": "Stop intervals are merged per line before deriving quantities; overlapping rows never count twice."},
    {"id": "R5", "rule": "Capacity-basis, run-rate-basis and planned-vs-actual lost units are alternative measures: one is "
                         "primary, none are summed."},
    {"id": "R6", "rule": "Lost good units and delayed-order quantities are the same physical units: not added."},
]


class ImpactParams(BaseModel):
    """Parameters of the ``business_impact`` tool."""

    event_ids: list[str] | None = Field(default=None, description="downtime_id / failure_id / wo_id / _record_id values")
    site: list[str] | None = Field(default=None, description="canonical site_id(s)")
    line: list[str] | None = Field(default=None, description="canonical line_id(s)")
    equipment: list[str] | None = Field(default=None, description="canonical equipment_id(s)")
    start: datetime | None = Field(default=None, description="window start (UTC unless timezone given)")
    end: datetime | None = Field(default=None, description="window end (exclusive)")
    time_expression: str | None = Field(default=None, description="EN/AZ expression, e.g. 'yesterday', 'dünən'")
    timezone: str | None = Field(default=None, description="IANA zone of naive start/end (default UTC)")
    as_of: datetime | None = Field(default=None, description="analysis date (default: data as_of)")
    category: Literal["unplanned", "planned", "all"] = "unplanned"
    lost_production_recoverable: bool = Field(
        default=False, description="True if the lost output will be recovered later (lost margin then becomes potential)")
    order_horizon_days: float = Field(default=7.0, ge=0, le=90, description="days after as_of to scan for at-risk orders")
    include_quality_losses: bool = Field(default=False, description="add scrap cost of affected runs (context bucket)")
    language: Literal["en", "az"] = "en"

    @field_validator("event_ids", "site", "line", "equipment", mode="before")
    @classmethod
    def _lists(cls, v: Any) -> list[str] | None:
        return as_list(v)


def _fmt(v: float | None, unit: str = "", nd: int = 2) -> str:
    if v is None:
        return "unavailable"
    s = f"{v:,.{nd}f}"
    return f"{s} {unit}".strip()


def _bucket(name: str, kind: str, value: float | None, unit: str | None, formula: str, status: str,
            evidence_ids: list[str], missing: list[str] | None = None, notes: list[str] | None = None,
            detail: Any = None) -> dict[str, Any]:
    return {"bucket": name, "kind": kind, "value": rnd(value, 4), "unit": unit, "formula": formula, "status": status,
            "evidence_ids": list(dict.fromkeys(e for e in evidence_ids if e)), "missing_inputs": missing or [], "notes": notes or [],
            "detail": detail}


@tool("business_impact",
      "Cross-domain business impact of equipment events (downtime/failure ids, or scope + time window): line stop -> "
      "lost production (capacity and run-rate bases) -> lost good units -> inventory vs safety stock -> late / at-risk "
      "orders -> customers -> financial buckets (realized loss vs potential exposure, never double counted). "
      "Missing financial inputs are reported as unavailable.",
      ImpactParams, category="investigation")
def business_impact(ctx: Any, params: ImpactParams | dict[str, Any]) -> ToolResult:
    p = params if isinstance(params, ImpactParams) else ImpactParams.model_validate(params or {})
    data = InvestigationData(ctx)
    try:
        return _business_impact(data, p)
    finally:
        data.close()


def _business_impact(data: InvestigationData, p: ImpactParams) -> ToolResult:
    ev = EvidenceBook("business_impact", data.version)
    warnings: list[str] = []
    assumptions: list[str] = []
    tz, tzw = data.scope_tz(p.line or [], p.site or [])
    if p.equipment and tz is None:
        lines_eq = [data.equipment_row(e).get("line_id") for e in p.equipment if data.equipment_row(e)]
        tz, tzw = data.scope_tz(lines_eq, [])
    warnings += tzw
    as_of = to_dt(p.as_of) or data.as_of()
    ws, we, w_warn, w_label = resolve_window(data, p.start, p.end, p.time_expression, as_of, tz, p.timezone)
    warnings += w_warn
    if not (p.event_ids or p.equipment or p.line or p.site or ws or we):
        return ToolResult(tool="business_impact", status="insufficient",
                          summary="business_impact needs event ids or a scope / time window",
                          findings=[Finding(claim="No event set specified (event ids or scope + window).",
                                            status=FindingStatus.insufficient)])
    dt, dcov = select_downtime(data, site=p.site, line=p.line, equipment=p.equipment, start=ws, end=we,
                               event_ids=p.event_ids, category=p.category)
    coverage: dict[str, Any] = {"downtime_event": dcov, "window": {"start": iso(ws), "end": iso(we), "label": w_label},
                                "as_of": iso(as_of)}
    if not len(dt):
        msg = "No matching downtime events in scope/window; impact cannot be quantified."
        return ToolResult(tool="business_impact", status="insufficient", summary=msg, coverage=coverage,
                          warnings=warnings, findings=[Finding(claim=msg, status=FindingStatus.insufficient)])
    incidents = group_incidents(dt)
    if tz is None:
        tz, tzw2 = data.scope_tz([l for i in incidents for l in i.lines], [])
        warnings += tzw2
    as_of_d = as_of_local_date(as_of, tz)
    findings: list[Finding] = []
    steps: list[ImpactStep] = []
    fid = iter(range(1, 10_000))

    def add_finding(claim: str, status: FindingStatus, eids: list[str | None], basis: Any = None, notes: str | None = None) -> str:
        f = Finding(id=f"F{next(fid)}", claim=claim, status=status, evidence_ids=[e for e in eids if e],
                    basis=basis, notes=notes)
        findings.append(f)
        return f.id or ""

    # ------------------------------------------------------------------ 1. equipment events
    dt_eid = ev.records("downtime_event", dt, "Downtime records in the event set",
                        ["downtime_id", "equipment_id", "line_id", "start_ts", "end_ts", "duration_min", "category",
                         "reason_code", "failure_id", "wo_id"])
    seeds = sorted({i.equipment_id for i in incidents if i.equipment_id})
    for eq in seeds:
        inc = [i for i in incidents if i.equipment_id == eq]
        mins = sum(i.max_minutes for i in inc)
        wo_ids = sorted({w for i in inc for w in i.wo_ids + i.failure_ids})
        wo_eid = None
        if wo_ids and data.has("maintenance_work_order"):
            wos = data.table("maintenance_work_order", ["wo_id", "equipment_id", "failure_id", "wo_type", "status",
                                                        "created_ts", "completed_ts"],
                             "wo_id IN (SELECT unnest(?::VARCHAR[])) OR failure_id IN (SELECT unnest(?::VARCHAR[]))",
                             [wo_ids, wo_ids])
            wo_eid = ev.records("maintenance_work_order", wos, f"Work orders linked to the {eq} stop(s)") if len(wos) else None
        steps.append(ImpactStep(id=f"S{len(steps) + 1}", stage="equipment", entity_id=f"Equipment:{eq}",
                                quantity=rnd(mins, 2), unit="min", realized=True, status=FindingStatus.verified,
                                basis="downtime log records", evidence_ids=[e for e in (dt_eid, wo_eid) if e]))
    eq_step = {s.entity_id: s.id for s in steps}

    # ------------------------------------------------------------------ 2. lines (union per line, R4)
    line_iv: dict[str, list[tuple[datetime, datetime]]] = defaultdict(list)
    line_eqs: dict[str, set[str]] = defaultdict(set)
    for r in recs(dt):
        if is_null(r.line_id):
            continue
        line_iv[str(r.line_id)].append((r._start, r._end))
        if not is_null(r.equipment_id):
            line_eqs[str(r.line_id)].add(str(r.equipment_id))
    line_iv = {l: merge_intervals(v) for l, v in line_iv.items()}
    raw_sum = float(pd.to_numeric(dt["_dur"], errors="coerce").sum())
    union_sum = sum(total_min(v) for v in line_iv.values())
    if raw_sum - union_sum > 0.5:
        warnings.append(f"overlapping downtime rows on the same line: {raw_sum:.0f} logged min -> {union_sum:.0f} min "
                        "after merging per line (R4)")
    dep_rows_all: list[pd.DataFrame] = []
    line_info: dict[str, dict[str, Any]] = {}
    for l, iv in sorted(line_iv.items()):
        mins = total_min(iv)
        lr = data.line_row(l) or {}
        via_dep: list[str] = []
        dep_sources: list[str] = []
        basis = "line member"
        for eq in sorted(line_eqs[l]):
            er = data.equipment_row(eq) or {}
            if not is_null(er.get("line_id")) and str(er.get("line_id")) != l:
                info, rows = dependency_closure(data, eq, "downstream")
                on_line = {n for n in info if n != eq and str((data.equipment_row(n) or {}).get("line_id")) == l}
                # entry points: line members reached directly from an asset outside the line
                members = sorted(n for n in on_line if info[n]["via"] and info[n]["via"][0][0] not in on_line)
                if members:
                    via_dep += members
                    dep_sources.append(eq)
                    basis = "structural dependency (equipment_dependency)"
                    dep_rows_all.append(rows)
        dep_eid = None
        if via_dep:
            dep_eid = ev.records("equipment_dependency", pd.concat(dep_rows_all).drop_duplicates("_record_id"),
                                 f"Recorded dependencies linking {', '.join(sorted(line_eqs[l]))} to {l}")
        lr_eid = ev.records("line", [lr], f"Line master data {l}") if lr else None
        line_info[l] = {"line_id": l, "stop_min": mins, "intervals": [(iso(a), iso(b)) for a, b in iv],
                        "via_equipment": sorted(set(via_dep)), "basis": basis,
                        "nominal_rate_per_hour": num(lr.get("nominal_rate_per_hour")), "evidence": [dt_eid, dep_eid, lr_eid]}
        deps = [eq_step.get(f"Equipment:{e}") for e in sorted(line_eqs[l])]
        steps.append(ImpactStep(id=f"S{len(steps) + 1}", stage="line", entity_id=f"ProductionLine:{l}",
                                quantity=rnd(mins, 2), unit="min", realized=True, status=FindingStatus.verified,
                                basis=basis, depends_on=[d for d in deps if d],
                                evidence_ids=[e for e in (dt_eid, dep_eid) if e]))
        line_info[l]["step"] = steps[-1].id
        add_finding(f"{l} was stopped {mins:,.0f} min in the event set"
                    + (f" (off-line asset(s) {', '.join(dep_sources)} reach it through recorded dependencies at "
                       f"{', '.join(sorted(set(via_dep)))})"
                       if via_dep else "") + ".",
                    FindingStatus.verified, [dt_eid, dep_eid], basis="documented")

    # structural exposure without a recorded stop
    exposed: list[str] = []
    for eq in seeds:
        info, rows = dependency_closure(data, eq, "downstream")
        for n in info:
            ln = (data.equipment_row(n) or {}).get("line_id")
            if not is_null(ln) and str(ln) not in line_iv and n != eq and str(ln) not in exposed:
                lr = data.line_row(ln) or {}
                if num(lr.get("nominal_rate_per_hour")):
                    exposed.append(str(ln))
                    rid = ev.records("equipment_dependency", rows, f"Dependencies of {eq}")
                    steps.append(ImpactStep(id=f"S{len(steps) + 1}", stage="line", entity_id=f"ProductionLine:{ln}",
                                            quantity=None, unit="min", realized=False, status=FindingStatus.inferred,
                                            basis="structurally dependent, no stop recorded in the event set",
                                            depends_on=[eq_step.get(f"Equipment:{eq}", "")],
                                            missing_inputs=["no downtime record for this line in the event set"],
                                            evidence_ids=[rid] if rid else []))

    # ------------------------------------------------------------------ 3. lost production per line
    lost_by_product: dict[str, float] = defaultdict(float)
    lost_by_product_day: dict[str, dict[date, float]] = defaultdict(lambda: defaultdict(float))
    produced_by_product: dict[str, float] = defaultdict(float)
    line_loss: dict[str, dict[str, Any]] = {}
    run_records: list[pd.DataFrame] = []
    scrap_by_product: dict[str, float] = defaultdict(float)
    for l, iv in sorted(line_iv.items()):
        s0, e0 = iv[0][0], iv[-1][1]
        runs = data.table("production_run", ["run_id", "line_id", "product_id", "start_ts", "end_ts", "planned_time_min",
                                             "run_time_min", "planned_qty", "produced_qty", "good_qty", "scrap_qty"],
                          "line_id = ? AND start_ts < ? AND start_ts >= ?", [l, e0, s0 - timedelta(days=2)])
        nominal = line_info[l]["nominal_rate_per_hour"]
        cap_units = line_info[l]["stop_min"] / 60.0 * nominal if nominal else None
        per_run = []
        covered = 0.0
        shortfall = 0.0
        shortfall_ok = False
        for r in recs(runs):
            rs = to_dt(r.start_ts)
            re_ = to_dt(r.end_ts) or (rs + timedelta(minutes=num(r.planned_time_min) or 0) if rs else None)
            if rs is None or re_ is None:
                continue
            ov = sum(overlap_min((rs, re_), x) for x in iv)
            if ov <= 0:
                continue
            covered += ov
            rt, good, prod = num(r.run_time_min), num(r.good_qty), num(r.produced_qty)
            rate_ok = rt is not None and rt > 0 and good is not None
            lg = ov * good / rt if rate_ok else None
            lp = ov * prod / rt if (rt and rt > 0 and prod is not None) else None
            if num(r.planned_qty) is not None and prod is not None:
                shortfall += num(r.planned_qty) - prod
                shortfall_ok = True
            per_run.append({"run_id": r.run_id, "product_id": r.product_id, "overlap_min": round(ov, 3),
                            "run_time_min": rt, "good_qty": good, "produced_qty": prod,
                            "lost_good_units": rnd(lg, 3), "lost_produced_units": rnd(lp, 3), "_record_id": r._record_id})
            if lg is not None and not is_null(r.product_id):
                lost_by_product[str(r.product_id)] += lg
                for x in iv:   # attribute the loss to the local day on which each overlap starts
                    o = overlap_min((rs, re_), x)
                    if o > 0:
                        lost_by_product_day[str(r.product_id)][to_local(max(rs, x[0]), tz).date()] += o * good / rt
            if lp is not None and not is_null(r.product_id):
                produced_by_product[str(r.product_id)] += lp
            if p.include_quality_losses and num(r.scrap_qty) is not None and not is_null(r.product_id):
                scrap_by_product[str(r.product_id)] += num(r.scrap_qty) or 0.0
        overlapping_ids = {x["_record_id"] for x in per_run}
        rr = runs[runs["_record_id"].isin(overlapping_ids)]
        run_records.append(rr)
        run_eid = ev.records("production_run", rr, f"MES runs on {l} overlapping the stop",
                             ["run_id", "product_id", "start_ts", "end_ts", "run_time_min", "planned_qty", "produced_qty",
                              "good_qty", "scrap_qty"]) if len(rr) else None
        good_units = sum(x["lost_good_units"] or 0.0 for x in per_run) if per_run else None
        prod_units = sum(x["lost_produced_units"] or 0.0 for x in per_run) if per_run else None
        rate_missing = [x["run_id"] for x in per_run if x["lost_good_units"] is None]
        uncovered = max(0.0, line_info[l]["stop_min"] - covered)
        if per_run and not rate_missing:
            primary, reason = "run_rate", ("run-rate basis uses the affected runs' own good-output rate "
                                           "(actual performance and quality); capacity basis is an upper bound")
            primary_val = good_units
        elif cap_units is not None:
            primary, reason = "capacity", ("no run with a usable rate overlaps the stop; capacity basis "
                                           "(nominal rate x stop time) is an upper bound")
            primary_val = cap_units * 1.0
        else:
            primary, reason, primary_val = "unavailable", "neither MES runs nor a nominal line rate are available", None
        comp = ev.computation(
            f"Lost production on {l}",
            "capacity basis = stop_h x nominal_rate_per_hour (upper bound); run-rate basis = Σ_runs overlap_min x "
            "good_qty / run_time_min (lost GOOD units); produced basis = Σ overlap_min x produced_qty / run_time_min; "
            "planned-vs-actual = Σ (planned_qty - produced_qty) of overlapping runs (includes unrelated losses)",
            {"stop_min": line_info[l]["stop_min"], "nominal_rate_per_hour": nominal, "runs": per_run,
             "uncovered_stop_min": uncovered},
            {"capacity_units": rnd(cap_units, 3), "lost_produced_units": rnd(prod_units, 3),
             "lost_good_units": rnd(good_units, 3), "planned_vs_actual_shortfall": rnd(shortfall, 3) if shortfall_ok else None,
             "primary": primary, "primary_value": rnd(primary_val, 3), "reason": reason})
        line_loss[l] = {"capacity_units": rnd(cap_units, 3), "lost_produced_units": rnd(prod_units, 3),
                        "lost_good_units": rnd(good_units, 3),
                        "planned_vs_actual_shortfall": rnd(shortfall, 3) if shortfall_ok else None,
                        "primary_basis": primary, "primary_value": rnd(primary_val, 3), "primary_reason": reason,
                        "runs": per_run, "uncovered_stop_min": round(uncovered, 2), "evidence_ids": [comp, run_eid]}
        if uncovered > 0.5:
            warnings.append(f"{uncovered:.0f} min of the stop on {l} is not covered by MES runs (no scheduled production "
                            "or missing runs); run-rate basis counts no loss there")
        if rate_missing:
            warnings.append(f"runs {rate_missing} on {l} have no usable run_time/good_qty; their loss is not in the run-rate basis")
        steps.append(ImpactStep(id=f"S{len(steps) + 1}", stage="run", entity_id=f"ProductionLine:{l}",
                                quantity=rnd(primary_val, 2), unit="units", realized=True,
                                status=FindingStatus.verified if primary_val is not None else FindingStatus.insufficient,
                                basis=f"lost {'good ' if primary == 'run_rate' else ''}units, {primary} basis",
                                depends_on=[line_info[l]["step"]], evidence_ids=[e for e in (comp, run_eid) if e],
                                missing_inputs=[] if primary_val is not None else ["production_run rates", "line.nominal_rate_per_hour"]))
        line_loss[l]["step"] = steps[-1].id
        if primary_val is not None:
            add_finding(f"Lost production on {l}: {_fmt(good_units, 'good units', 0)} on the run-rate basis; "
                        f"capacity basis upper bound {_fmt(cap_units, 'units', 0)}"
                        + (f"; planned-vs-actual shortfall of the affected runs {_fmt(shortfall, 'units', 0)}" if shortfall_ok else "")
                        + f". Primary: {primary} ({reason}).", FindingStatus.verified, [comp, run_eid], basis="documented",
                        notes="R5: alternative measures, not summed")

    # ------------------------------------------------------------------ 4. products + inventory
    first_start = min(i.start for i in incidents)
    d0 = to_local(first_start, tz).date()
    inv_out: dict[str, Any] = {}
    prod_steps: dict[str, str] = {}
    for pid, lost in sorted(lost_by_product.items()):
        lines_of_p = sorted({l for l, x in line_loss.items() for r in x["runs"] if str(r["product_id"]) == pid})
        steps.append(ImpactStep(id=f"S{len(steps) + 1}", stage="product", entity_id=f"Product:{pid}", quantity=rnd(lost, 2),
                                unit="good units", realized=True, status=FindingStatus.verified,
                                basis="run-rate basis, allocated by the product of each overlapping run",
                                depends_on=[line_loss[l]["step"] for l in lines_of_p],
                                evidence_ids=[e for l in lines_of_p for e in line_loss[l]["evidence_ids"] if e]))
        prod_steps[pid] = steps[-1].id
        snaps = data.table("inventory_snapshot", ["product_id", "warehouse", "snapshot_date", "on_hand_qty", "safety_stock"],
                           "product_id = ? AND snapshot_date >= ? AND snapshot_date <= ?",
                           [pid, d0 - timedelta(days=1), (as_of_d or d0) + timedelta(days=1)], order="snapshot_date")
        if not len(snaps):
            inv_out[pid] = {"status": "unavailable", "missing_inputs": ["inventory_snapshot for this product around the event"]}
            steps.append(ImpactStep(id=f"S{len(steps) + 1}", stage="inventory", entity_id=f"Product:{pid}", realized=True,
                                    status=FindingStatus.insufficient, depends_on=[prod_steps[pid]],
                                    missing_inputs=["inventory_snapshot"]))
            continue
        snaps = snaps.assign(_d=[to_date(x) for x in snaps["snapshot_date"]])
        agg = snaps.groupby("_d").agg(on_hand=("on_hand_qty", lambda s: pd.to_numeric(s, errors="coerce").sum(min_count=1)),
                                      safety=("safety_stock", lambda s: pd.to_numeric(s, errors="coerce").sum(min_count=1)),
                                      wh=("warehouse", "nunique")).reset_index()
        series = []
        for r in recs(agg):
            oh, ss = num(r.on_hand), num(r.safety)
            cum_lost = sum(v for dd, v in lost_by_product_day[pid].items() if dd <= r._d)
            projected = oh + cum_lost if oh is not None else oh
            series.append({"date": r._d.isoformat(), "on_hand": oh, "safety_stock": ss, "warehouses": int(r.wh),
                           "lost_good_to_date": rnd(cum_lost, 3),
                           "below_safety_stock": (oh < ss) if (oh is not None and ss is not None) else None,
                           "projected_without_event": rnd(projected, 2),
                           "projected_below_safety_stock": (projected < ss) if (projected is not None and ss is not None) else None})
        expected_days = [(d0 - timedelta(days=1)) + timedelta(days=k) for k in range(((as_of_d or d0) - d0).days + 2)]
        have = {x["date"] for x in series}
        missing_days = [d.isoformat() for d in expected_days if d.isoformat() not in have]
        inv_eid = ev.records("inventory_snapshot", snaps, f"Inventory snapshots of {pid} around the event",
                             ["product_id", "warehouse", "snapshot_date", "on_hand_qty", "safety_stock"])
        on_event = [x for x in series if x["date"] >= d0.isoformat()]
        first_after = on_event[0] if on_event else None
        before = [x for x in series if x["date"] < d0.isoformat()]
        attribution = None
        if first_after and first_after["below_safety_stock"] is not None:
            if first_after["below_safety_stock"] and first_after["projected_below_safety_stock"] is False:
                attribution = "breach_attributable_to_event"
            elif first_after["below_safety_stock"] and first_after["projected_below_safety_stock"]:
                attribution = "breach_would_occur_without_event_but_deepened"
            elif not first_after["below_safety_stock"]:
                attribution = "no_breach"
        inv_comp = ev.computation(
            f"Inventory effect for {pid}",
            "projected_without_event(d) = on_hand(d) + Σ lost good units of the stops up to local day d; "
            "below = on_hand < safety_stock",
            {"lost_good_units": lost, "event_local_date": d0.isoformat(), "series": series},
            {"attribution": attribution, "missing_snapshot_days": missing_days})
        inv_out[pid] = {"series": series, "before_event": before[-1] if before else None, "first_after": first_after,
                        "attribution": attribution, "missing_snapshot_days": missing_days,
                        "evidence_ids": [inv_eid, inv_comp]}
        if missing_days:
            warnings.append(f"inventory snapshots of {pid} missing for {missing_days} (not imputed)")
        steps.append(ImpactStep(id=f"S{len(steps) + 1}", stage="inventory", entity_id=f"Product:{pid}",
                                quantity=first_after["on_hand"] if first_after else None, unit="units on hand",
                                realized=True, status=FindingStatus.verified if first_after else FindingStatus.insufficient,
                                basis=f"snapshot vs safety stock; {attribution or 'n/a'}", depends_on=[prod_steps[pid]],
                                evidence_ids=[e for e in (inv_eid, inv_comp) if e]))
        inv_out[pid]["step"] = steps[-1].id
        if first_after:
            prev = before[-1] if before else None
            add_finding(
                f"{pid} on-hand " + (f"went from {prev['on_hand']:,.0f} ({prev['date']}) " if prev and prev['on_hand'] is not None else "")
                + f"to {first_after['on_hand']:,.0f} on {first_after['date']} vs safety stock "
                + f"{_fmt(first_after['safety_stock'], '', 0)}; without the {first_after['lost_good_to_date']:,.0f} good units "
                + f"lost by then (of {lost:,.0f} in total) it would have been "
                + f"about {_fmt(first_after['projected_without_event'], '', 0)} ({(attribution or 'n/a').replace('_', ' ')}).",
                FindingStatus.verified, [inv_eid, inv_comp], basis="documented",
                notes="projection adds lost good units back and ignores shipments they would have enabled (upper bound)")
    assumptions.append("Projected on-hand without the event = actual on-hand + lost good units accumulated up to that day; "
                       "it ignores shipments the extra stock would have enabled, so it is an upper bound.")

    # ------------------------------------------------------------------ 5. orders + customers
    products = sorted(lost_by_product) or sorted({str(r["product_id"]) for x in line_loss.values() for r in x["runs"]
                                                  if not is_null(r["product_id"])})
    late, at_risk, excluded = [], [], defaultdict(int)
    order_records: list[dict[str, Any]] = []
    if products and data.has("sales_order") and as_of_d is not None:
        ph = ",".join("?" for _ in products)
        orders = data.table("sales_order", ["order_id", "customer_id", "product_id", "qty", "order_date", "due_date",
                                            "ship_date", "status", "unit_price", "currency", "late_penalty_per_day"],
                            f"product_id IN ({ph}) AND due_date >= ? AND due_date <= ?",
                            [*products, d0 - timedelta(days=1), as_of_d + timedelta(days=p.order_horizon_days)],
                            order="due_date, order_date, order_id")
        for r in orders.to_dict("records"):
            st = str(r.get("status") or "")
            if st and _CANCELLED_RE.search(st.lower()):
                excluded["cancelled"] += 1
                continue
            due, ship = to_date(r["due_date"]), to_date(r["ship_date"])
            if due is None:
                excluded["no_due_date"] += 1
                continue
            if due < d0:
                excluded["due_before_event"] += 1
                continue
            price = num(r.get("unit_price"))
            if price is None:
                pr = data.product_row(r["product_id"]) or {}
                price = num(pr.get("unit_price"))
            qty = num(r.get("qty"))
            value = qty * price if (qty is not None and price is not None) else None
            rec = {**{k: _jsonable(v) for k, v in r.items()}, "value": rnd(value, 4), "price_used": price}
            if due <= as_of_d:
                if ship is None or ship > due:
                    days_late = ((ship or as_of_d) - due).days
                    late.append({**rec, "days_late": days_late, "unshipped": ship is None})
                    order_records.append(r)
            elif ship is None:
                at_risk.append(rec)
        # at-risk test: cumulative open quantity (late unshipped first) vs latest on-hand
        for pid in products:
            latest = None
            if pid in inv_out and inv_out[pid].get("series"):
                vals = [x for x in inv_out[pid]["series"] if x["date"] <= as_of_d.isoformat() and x["on_hand"] is not None]
                latest = vals[-1]["on_hand"] if vals else None
            cum = sum(x["qty"] or 0 for x in late if x["product_id"] == pid and x["unshipped"])
            for x in [o for o in at_risk if o["product_id"] == pid]:
                cum += x["qty"] or 0
                x["cumulative_open_qty"] = cum
                x["latest_on_hand"] = latest
                x["covered_by_stock"] = None if latest is None else bool(cum <= latest)
        at_risk = [x for x in at_risk if x.get("covered_by_stock") is not True]
        order_records += [o for o in orders.to_dict("records") if any(o["order_id"] == x["order_id"] for x in at_risk)]
    elif not data.has("sales_order"):
        warnings.append("no sales_order table: order impact unavailable")
    late_eid = ev.records("sales_order", [r for r in order_records if any(r["order_id"] == x["order_id"] for x in late)],
                          "Orders of affected products due between the event and as_of, not shipped on time",
                          ["order_id", "customer_id", "product_id", "qty", "due_date", "ship_date", "status", "unit_price"])
    risk_eid = ev.records("sales_order", [r for r in order_records if any(r["order_id"] == x["order_id"] for x in at_risk)],
                          f"Open orders of affected products due within {p.order_horizon_days:g} days after as_of, "
                          "not covered by latest stock",
                          ["order_id", "customer_id", "product_id", "qty", "due_date", "status", "unit_price"])
    late_unshipped_qty = sum(x["qty"] or 0 for x in late if x["unshipped"])
    total_lost_good = sum(lost_by_product.values()) if lost_by_product else None
    cover = None
    if late and total_lost_good is not None:
        cover = late_unshipped_qty <= total_lost_good
    order_comp = ev.computation(
        "Order delay classification",
        "late_already: event_day <= due_date <= as_of AND (ship_date IS NULL OR ship_date > due_date); "
        "at_risk: unshipped, as_of < due_date <= as_of + horizon AND cumulative open qty (late first, FIFO by due date) "
        "> latest on-hand; attribution check: Σ qty(late unshipped) <= lost good units",
        {"products": products, "event_local_date": d0.isoformat(), "as_of_date": iso(as_of_d),
         "horizon_days": p.order_horizon_days, "excluded": dict(excluded)},
        {"late_already": [x["order_id"] for x in late], "at_risk": [x["order_id"] for x in at_risk],
         "late_unshipped_qty": late_unshipped_qty, "lost_good_units": rnd(total_lost_good, 3),
         "lost_output_covers_late_qty": cover})
    if late:
        steps.append(ImpactStep(id=f"S{len(steps) + 1}", stage="order", entity_id=None, quantity=len(late), unit="orders late",
                                realized=True, status=FindingStatus.verified,
                                basis="late already (due between event and as_of, not shipped on time)",
                                depends_on=[inv_out[pid]["step"] for pid in products if inv_out.get(pid, {}).get("step")]
                                or list(prod_steps.values()), evidence_ids=[e for e in (late_eid, order_comp) if e]))
        late_step = steps[-1].id
        add_finding(f"{len(late)} order(s) of the affected product(s) are late: {', '.join(x['order_id'] for x in late)} "
                    f"({late_unshipped_qty:,.0f} units unshipped).", FindingStatus.verified, [late_eid, order_comp],
                    basis="documented")
        if cover is not None:
            add_finding(("The lost good output (" + _fmt(total_lost_good, "units", 0) + ") would have covered the unshipped "
                         f"quantity of the late orders ({late_unshipped_qty:,.0f}); the delay is consistent with the stop."
                         if cover else
                         "The unshipped quantity of the late orders exceeds the lost good output; the stop alone does not "
                         "explain all delays."),
                        FindingStatus.inferred, [order_comp, late_eid], basis="temporal",
                        notes="counterfactual by quantity only; other demand/supply changes are not modelled")
    else:
        late_step = None
    if at_risk:
        steps.append(ImpactStep(id=f"S{len(steps) + 1}", stage="order", quantity=len(at_risk), unit="orders at risk",
                                realized=False, status=FindingStatus.inferred,
                                basis="open, due within horizon, cumulative open qty exceeds latest on-hand",
                                depends_on=[inv_out[pid]["step"] for pid in products if inv_out.get(pid, {}).get("step")],
                                evidence_ids=[e for e in (risk_eid, order_comp) if e]))
        risk_step = steps[-1].id
        add_finding(f"{len(at_risk)} open order(s) due within {p.order_horizon_days:g} days after as_of are not covered by the "
                    "latest stock (at risk, not yet late).", FindingStatus.inferred, [risk_eid, order_comp], basis="temporal")
    else:
        risk_step = None
    customers = defaultdict(lambda: {"late": [], "at_risk": []})
    for x in late:
        customers[str(x["customer_id"])]["late"].append(x["order_id"])
    for x in at_risk:
        customers[str(x["customer_id"])]["at_risk"].append(x["order_id"])
    cust_out = []
    if customers:
        cm = data.table("customer", ["customer_id", "name", "segment"])
        names = {str(r.customer_id): r.name for r in recs(cm)} if len(cm) else {}
        for c, v in sorted(customers.items()):
            cust_out.append({"customer_id": c, "name": names.get(c), **v})
        cm_eid = ev.records("customer", cm[cm["customer_id"].astype(str).isin(set(customers))], "Affected customers") if len(cm) else None
        steps.append(ImpactStep(id=f"S{len(steps) + 1}", stage="customer", quantity=len(cust_out), unit="customers",
                                realized=bool(late), status=FindingStatus.verified if late else FindingStatus.inferred,
                                basis="customers of late / at-risk orders",
                                depends_on=[s for s in (late_step, risk_step) if s],
                                evidence_ids=[e for e in (late_eid, risk_eid, cm_eid) if e]))

    # ------------------------------------------------------------------ 6. financial buckets
    fin = FinancialParameters(data)
    buckets: list[dict[str, Any]] = []
    # 6a downtime cost (realized)
    dc_total, dc_unit, dc_missing, dc_detail, dc_eids, dc_notes = 0.0, set(), [], [], [], []
    for l, li in sorted(line_info.items()):
        site = data.site_of_line(l)
        rate, row, notes = fin.rate_per_hour([*sorted(line_eqs[l]), l, site])
        dc_notes += notes
        if rate is None:
            dc_missing.append(f"downtime_cost_per_hour for line {l}" + (f" (or site {site})" if site else ""))
            dc_detail.append({"line_id": l, "stop_h": rnd(li["stop_min"] / 60, 4), "rate_per_h": None, "cost": None})
            continue
        cost = li["stop_min"] / 60.0 * rate
        dc_total += cost
        unit = str(row.get("unit") or "")
        dc_unit.add(unit.split("/")[0] if unit else None)
        dc_eids.append(ev.records("financial_parameter", [row], f"Downtime cost rate ({row.get('scope')})"))
        dc_detail.append({"line_id": l, "stop_h": rnd(li["stop_min"] / 60, 4), "rate_per_h": rate,
                          "scope": row.get("scope"), "cost": rnd(cost, 4)})
    cur = next(iter(dc_unit)) if len(dc_unit) == 1 else None
    if dc_missing and not any(d["cost"] is not None for d in dc_detail):
        dc_status, dc_val = "unavailable", None
    elif dc_missing:
        dc_status, dc_val = "partial", dc_total
    else:
        dc_status, dc_val = "ok", dc_total
    dc_comp = ev.computation("Downtime cost", "Σ_lines stop_h x downtime_cost_per_hour(most specific scope)",
                             {"lines": dc_detail}, {"value": rnd(dc_val, 4), "missing": dc_missing})
    buckets.append(_bucket("downtime_cost", "realized", dc_val, cur, "Σ_lines stop_h x downtime_cost_per_hour", dc_status,
                           [dc_comp, dt_eid, *dc_eids], dc_missing, dc_notes, dc_detail))
    # 6b lost contribution margin
    lm_total, lm_missing, lm_detail, lm_cur = 0.0, [], [], set()
    prod_eids = []
    for pid, lost in sorted(lost_by_product.items()):
        pr = data.product_row(pid) or {}
        price, cost = num(pr.get("unit_price")), num(pr.get("unit_cost"))
        if price is None or cost is None:
            lm_missing.append(f"product.unit_price/unit_cost for {pid}")
            lm_detail.append({"product_id": pid, "lost_good_units": rnd(lost, 3), "margin_per_unit": None, "value": None})
            continue
        val = lost * (price - cost)
        lm_total += val
        lm_cur.add(pr.get("currency"))
        prod_eids.append(ev.records("product", [pr], f"Price and standard cost of {pid}"))
        lm_detail.append({"product_id": pid, "lost_good_units": rnd(lost, 3), "unit_price": price, "unit_cost": cost,
                          "margin_per_unit": rnd(price - cost, 4), "value": rnd(val, 4)})
    lm_status = "unavailable" if (not lost_by_product or (lm_missing and not prod_eids)) else ("partial" if lm_missing else "ok")
    lm_val = None if lm_status == "unavailable" else lm_total
    lm_comp = ev.computation("Lost contribution margin", "Σ_products lost_good_units x (unit_price - unit_cost)",
                             {"products": lm_detail, "recoverable": p.lost_production_recoverable}, {"value": rnd(lm_val, 4)})
    buckets.append(_bucket(
        "lost_contribution_margin", "potential" if p.lost_production_recoverable else "realized", lm_val,
        next(iter(lm_cur)) if len(lm_cur) == 1 else None, "Σ lost_good_units x (unit_price - unit_cost)", lm_status,
        [lm_comp, *prod_eids, *[x["evidence_ids"][1] for x in line_loss.values() if x["evidence_ids"][1]]],
        lm_missing if lost_by_product else ["lost good units (no MES runs overlap the stop)"],
        ["Assumes the lost output is NOT recovered later (no overtime / catch-up)" if not p.lost_production_recoverable
         else "Lost output assumed recoverable: margin is a potential (timing) exposure, not a realized loss",
         "R1: same lost hours as downtime cost on a different basis — do not add"], lm_detail))
    assumptions.append("Lost contribution margin assumes the lost output is not recovered later; set "
                       "lost_production_recoverable=true to treat it as potential exposure.")
    # 6c revenue at risk (potential)
    ra_detail = [{"order_id": x["order_id"], "qty": x["qty"], "price": x["price_used"], "value": x["value"]}
                 for x in late if x["unshipped"]]
    ra_missing = [f"unit_price for order {x['order_id']}" for x in ra_detail if x["value"] is None]
    ra_val = sum(x["value"] or 0 for x in ra_detail) if ra_detail else 0.0
    ra_comp = ev.computation("Revenue at risk (delayed orders)", "Σ qty x unit_price over late orders still unshipped at as_of",
                             {"orders": ra_detail}, {"value": rnd(ra_val, 4)})
    ord_cur = {str(x.get("currency")) for x in late + at_risk if x.get("currency")}
    buckets.append(_bucket("revenue_at_risk_delayed_orders", "potential", ra_val, next(iter(ord_cur)) if len(ord_cur) == 1 else None,
                           "Σ qty x unit_price (late, unshipped)", "partial" if ra_missing else "ok", [ra_comp, late_eid],
                           ra_missing, ["Revenue timing / loss exposure, not a realized loss (R2: never added to margin)"],
                           ra_detail))
    up_detail = [{"order_id": x["order_id"], "qty": x["qty"], "price": x["price_used"], "value": x["value"],
                  "due_date": x["due_date"]} for x in at_risk]
    up_val = sum(x["value"] or 0 for x in up_detail) if up_detail else 0.0
    up_comp = ev.computation("Revenue at risk (upcoming orders not covered by stock)",
                             "Σ qty x unit_price over at-risk open orders", {"orders": up_detail}, {"value": rnd(up_val, 4)})
    buckets.append(_bucket("revenue_at_risk_upcoming_orders", "potential", up_val, next(iter(ord_cur)) if len(ord_cur) == 1 else None,
                           "Σ qty x unit_price (at-risk open orders)", "ok", [up_comp, risk_eid], [],
                           ["Lower certainty: future production before the due date is not modelled"], up_detail))
    # 6d penalty exposure
    pen_total, pen_missing, pen_detail, pen_eids, pen_notes = 0.0, [], [], [], []
    affected_lines = sorted(line_iv)
    for x in late:
        days = max(0, int(x["days_late"]))
        per_day = num(x.get("late_penalty_per_day"))
        if per_day is not None:
            amt = per_day * days
            pen_detail.append({"order_id": x["order_id"], "days_late": days, "basis": "order.late_penalty_per_day",
                               "per_day": per_day, "penalty": rnd(amt, 4)})
            pen_total += amt
            continue
        scopes = []
        for l in affected_lines:
            scopes += [l, data.site_of_line(l)]
        row, notes = fin.lookup(["late_penalty_pct_per_day"], scopes)
        pen_notes += notes
        if row is None or x["value"] is None:
            pen_missing.append("late_penalty_pct_per_day for " + "/".join(sorted({str(s) for s in scopes if s}))
                               if row is None else f"order value of {x['order_id']}")
            pen_detail.append({"order_id": x["order_id"], "days_late": days, "penalty": None})
            continue
        pct = float(row["value"])
        amt = x["value"] * pct / 100.0 * days
        pen_eids.append(ev.records("financial_parameter", [row], f"Late penalty parameter ({row.get('scope')})"))
        pen_detail.append({"order_id": x["order_id"], "value": x["value"], "pct_per_day": pct, "days_late": days,
                           "penalty": rnd(amt, 4)})
        pen_total += amt
    pen_missing = sorted(set(pen_missing))
    if not late:
        pen_status, pen_val = "ok", 0.0
    elif pen_missing and not any(d["penalty"] is not None for d in pen_detail):
        pen_status, pen_val = "unavailable", None
    else:
        pen_status, pen_val = ("partial" if pen_missing else "ok"), pen_total
    pen_comp = ev.computation("Penalty exposure", "Σ value x pct_per_day/100 x days_late; days_late = (ship_date or as_of) - due_date",
                              {"orders": pen_detail, "as_of_date": iso(as_of_d)}, {"value": rnd(pen_val, 4)})
    buckets.append(_bucket("penalty_exposure", "potential", pen_val, next(iter(ord_cur)) if len(ord_cur) == 1 else None,
                           "Σ value x pct/100 x days_late", pen_status, [pen_comp, late_eid, *pen_eids], pen_missing,
                           pen_notes + ["Accrued to as_of; grows while orders stay unshipped"], pen_detail))
    # 6e optional quality losses
    if p.include_quality_losses:
        q_total, q_missing, q_detail = 0.0, [], []
        for pid, sq in sorted(scrap_by_product.items()):
            pr = data.product_row(pid) or {}
            row, _n = fin.lookup(["scrap_cost_basis"], [*affected_lines, *[data.site_of_line(l) for l in affected_lines]])
            if row is None or num(pr.get("unit_cost")) is None:
                q_missing.append("scrap_cost_basis" if row is None else f"product.unit_cost for {pid}")
                continue
            val = sq * float(row["value"]) * float(pr["unit_cost"])
            q_total += val
            q_detail.append({"product_id": pid, "scrap_qty": sq, "basis": row["value"], "unit_cost": pr["unit_cost"], "value": rnd(val, 4)})
        q_comp = ev.computation("Scrap cost of affected runs", "Σ scrap_qty x scrap_cost_basis x unit_cost", {"products": q_detail},
                                {"value": rnd(q_total, 4)})
        buckets.append(_bucket("quality_loss_affected_runs", "realized", None if q_missing and not q_detail else q_total, None,
                               "Σ scrap_qty x scrap_cost_basis x unit_cost", "unavailable" if q_missing and not q_detail else "ok",
                               [q_comp], sorted(set(q_missing)),
                               ["Context only: scrap of the affected runs is not proven to be caused by the stop"], q_detail))
    fin_steps = []
    for b in buckets:
        steps.append(ImpactStep(id=f"S{len(steps) + 1}", stage="finance", entity_id=b["bucket"], quantity=b["value"],
                                unit=b["unit"] or "currency", realized=b["kind"] == "realized",
                                status=FindingStatus.verified if b["status"] == "ok" else
                                (FindingStatus.inferred if b["status"] == "partial" else FindingStatus.insufficient),
                                basis=b["formula"], missing_inputs=b["missing_inputs"],
                                depends_on=[s.id for s in steps if s.stage in ("line", "run", "order") and s.realized][:6],
                                evidence_ids=b["evidence_ids"]))
        fin_steps.append(steps[-1].id)
        if b["status"] == "unavailable":
            add_finding(f"{b['bucket'].replace('_', ' ').capitalize()} is unavailable: missing "
                        + "; ".join(b["missing_inputs"]) + ".", FindingStatus.insufficient, b["evidence_ids"][:1])
        else:
            add_finding(f"{b['bucket'].replace('_', ' ').capitalize()} ({b['kind']}): {_fmt(b['value'], b['unit'] or '')} "
                        f"= {b['formula']}" + (f" (partial; missing {'; '.join(b['missing_inputs'])})" if b["missing_inputs"] else "")
                        + ".", FindingStatus.verified if b["status"] == "ok" else FindingStatus.inferred,
                        b["evidence_ids"], basis="documented", notes="; ".join(b["notes"]) or None)

    # ------------------------------------------------------------------ 7. charts
    charts = []
    tot_cap = sum(x["capacity_units"] or 0 for x in line_loss.values())
    tot_prod = sum(x["lost_produced_units"] or 0 for x in line_loss.values())
    tot_good = sum(x["lost_good_units"] or 0 for x in line_loss.values())
    if tot_cap and all(x["lost_good_units"] is not None for x in line_loss.values()):
        wf = [{"step": "capacity loss (nominal rate x stop time)", "value": rnd(tot_cap, 2), "kind": "total"},
              {"step": "rate gap of affected runs", "value": rnd(tot_prod - tot_cap, 2), "kind": "delta"},
              {"step": "quality gap (scrap)", "value": rnd(tot_good - tot_prod, 2), "kind": "delta"},
              {"step": "lost good units", "value": rnd(tot_good, 2), "kind": "total"}]
        charts.append(ChartSpec(type="waterfall", title="From capacity loss to lost good units", x="step", y=["value"],
                                data=wf, unit="units",
                                evidence_ids=[e for x in line_loss.values() for e in x["evidence_ids"] if e]).model_dump())
    bar = [{"bucket": b["bucket"], "kind": b["kind"], "value": b["value"], "status": b["status"]} for b in buckets]
    charts.append(ChartSpec(type="bar", title="Financial impact by bucket (buckets are NOT additive)", x="bucket", y=["value"],
                            data=bar, unit=next((b["unit"] for b in buckets if b["unit"]), "currency"),
                            evidence_ids=[e for b in buckets for e in b["evidence_ids"][:1]],
                            annotations=[{"kind": "band", "label": "realized vs potential; see rules R1-R6"}]).model_dump())
    sankey_nodes = [{"id": s.id, "stage": s.stage, "label": s.entity_id or s.stage, "quantity": s.quantity, "unit": s.unit,
                     "realized": s.realized} for s in steps]
    sankey_links = [{"source": d, "target": s.id} for s in steps for d in s.depends_on if d]
    charts.append({**ChartSpec(type="table", title="Impact chain (sankey-like flow)", data=sankey_nodes,
                               evidence_ids=[dt_eid] if dt_eid else []).model_dump(), "links": sankey_links,
                   "render_hint": "sankey"})

    # ------------------------------------------------------------------ summary
    def b(name: str) -> dict[str, Any]:
        return next(x for x in buckets if x["bucket"] == name)

    summary = (f"{len(incidents)} incident(s) stopped {len(line_iv)} line(s) for {union_sum:,.0f} line-min; lost good units "
               f"{_fmt(total_lost_good, '', 0)}; {len(late)} late / {len(at_risk)} at-risk order(s), {len(cust_out)} customer(s). "
               f"Realized: downtime cost {_fmt(b('downtime_cost')['value'])} | lost margin "
               f"{_fmt(b('lost_contribution_margin')['value'])}. Potential: revenue at risk "
               f"{_fmt(b('revenue_at_risk_delayed_orders')['value'])}, penalty {_fmt(b('penalty_exposure')['value'])}. "
               "Buckets are not additive.")
    if p.language == "az":
        summary = (f"{len(incidents)} hadisə {len(line_iv)} xətti {union_sum:,.0f} xətt-dəqiqə dayandırdı; itirilmiş keyfiyyətli "
                   f"məhsul {_fmt(total_lost_good, '', 0)}; {len(late)} gecikmiş / {len(at_risk)} riskli sifariş. "
                   f"Reallaşmış: dayanma xərci {_fmt(b('downtime_cost')['value'])} | itirilmiş marja "
                   f"{_fmt(b('lost_contribution_margin')['value'])}. Potensial: riskli gəlir "
                   f"{_fmt(b('revenue_at_risk_delayed_orders')['value'])}, cərimə {_fmt(b('penalty_exposure')['value'])}. "
                   "Kateqoriyalar toplanmır.")
    unavailable = [x["bucket"] for x in buckets if x["status"] == "unavailable"]
    status = "ok"
    data_out = {
        "window": {"start": iso(ws), "end": iso(we), "label": w_label}, "as_of": iso(as_of), "as_of_local_date": iso(as_of_d),
        "event_local_date": d0.isoformat(),
        "incidents": [{"id": i.id, "equipment_id": i.equipment_id, "lines": i.lines, "start": iso(i.start), "end": iso(i.end),
                       "failure_ids": i.failure_ids, "wo_ids": i.wo_ids, "line_minutes": round(i.line_minutes, 2)} for i in incidents],
        "lines": {l: {k: v for k, v in x.items() if k not in ("evidence", "step")} for l, x in line_info.items()},
        "exposed_lines_without_recorded_stop": exposed,
        "lost_production": {l: {k: v for k, v in x.items() if k != "step"} for l, x in line_loss.items()},
        "lost_good_units_by_product": {k: rnd(v, 3) for k, v in lost_by_product.items()},
        "lost_good_units_total": rnd(total_lost_good, 3),
        "inventory": {k: {kk: vv for kk, vv in v.items() if kk != "step"} for k, v in inv_out.items()},
        "orders": {"late_already": late, "at_risk": at_risk, "excluded": dict(excluded),
                   "late_orders_value_total": rnd(sum(x["value"] or 0 for x in late), 4) if late else 0.0,
                   "lost_output_covers_late_qty": cover},
        "customers": cust_out,
        "financials": {"buckets": buckets,
                       "realized": [x["bucket"] for x in buckets if x["kind"] == "realized"],
                       "potential": [x["bucket"] for x in buckets if x["kind"] == "potential"],
                       "not_additive": [["downtime_cost", "lost_contribution_margin"],
                                        ["lost_contribution_margin", "revenue_at_risk_delayed_orders"],
                                        ["revenue_at_risk_delayed_orders", "penalty_exposure"]],
                       "unavailable": unavailable},
        "rules": ANTI_DOUBLE_COUNTING_RULES, "assumptions": assumptions,
        "impact_chain": [s.model_dump(mode="json") for s in steps],
    }
    coverage.update({"lines": len(line_iv), "products": len(lost_by_product), "orders_scanned_excluded": dict(excluded),
                     "unavailable_buckets": unavailable})
    return ToolResult(tool="business_impact", status=status, summary=summary, data=data_out, evidence=ev.items,
                      findings=findings, warnings=sorted(set(warnings), key=warnings.index), coverage=coverage, charts=charts)
