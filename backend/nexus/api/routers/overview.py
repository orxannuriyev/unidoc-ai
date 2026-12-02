"""Command Center overview: KPI tiles (overall / per site / per line), top downtime assets, recent
critical events, inventory below safety stock and late orders — computed live from the KPI engine
and canonical tables of the pinned warehouse version (cached per version + parameters)."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Query

from nexus.analytics.kpi import KpiEngine, KpiParams, KpiResult, resolve_as_of
from nexus.semantic.timeparse import resolve_time

from ..deps import AppState, get_state
from ..errors import ApiError
from ..services import try_fetch

router = APIRouter(tags=["command-center"])

OVERVIEW_METRICS = ["oee", "availability", "performance", "quality_rate", "downtime", "unplanned_downtime", "mtbf",
                    "mttr", "defect_rate", "throughput", "output", "order_fulfillment", "late_orders"]
SCOPE_METRICS = ["oee", "availability", "performance", "quality_rate", "downtime", "mtbf", "mttr", "defect_rate",
                 "throughput"]
LIST_LIMIT = 15
KPI_WORKERS = 4
_ALL = {"all", "all time", "all-time", "*", ""}


def _tile(r: KpiResult, params: dict[str, Any]) -> dict[str, Any]:
    return {
        "metric": r.metric, "label": r.label, "value": r.value, "unit": r.unit, "status": r.status,
        "formula": r.formula, "assumptions": r.assumptions, "components": r.components, "coverage": r.coverage,
        "warnings": r.warnings, "missing_inputs": r.missing_inputs, "undefined_reason": r.undefined_reason,
        "record_totals": r.record_totals,
        "drilldown": {"endpoint": "POST /api/analytics/kpi_calculate", "params": {**params, "metric": r.metric}},
    }


def _scope_values(r: KpiResult, key: str) -> tuple[dict[str, dict[str, Any]], str | None]:
    if r.status != "ok":
        return {}, (r.missing_inputs or r.warnings or [None])[0]
    out = {}
    for row in r.breakdown:
        k = row.get(key)
        if k is None:
            continue
        comp = {c: v for c, v in row.items() if c not in (key, "value")}
        out[str(k)] = {"value": row.get("value"), "unit": r.unit, "status": "ok", "components": comp}
    return out, None


def _where_scope(alias_line: str, site: list[str] | None, line: list[str] | None, args: list[Any]) -> str:
    w = []
    if line:
        w.append(f"{alias_line} IN (SELECT unnest(?))")
        args.append(line)
    if site:
        w.append(f"{alias_line} IN (SELECT line_id FROM main.line WHERE site_id IN (SELECT unnest(?)))")
        args.append(site)
    return (" AND " + " AND ".join(w)) if w else ""


def _window_sql(col: str, tr: dict[str, Any] | None, args: list[Any]) -> str:
    if not tr or not tr.get("start_utc"):
        return ""
    args.extend([tr["start_utc"], tr["end_utc"]])
    return f" AND {col} >= CAST(? AS TIMESTAMP) AND {col} < CAST(? AS TIMESTAMP)"


_EQ = ("(SELECT equipment_id, any_value(name) AS name, any_value(line_id) AS line_id FROM main.equipment "
       "WHERE NOT coalesce(_is_duplicate, false) GROUP BY equipment_id)")


def _critical_events(con: Any, tr: dict[str, Any] | None, site: list[str] | None, line: list[str] | None
                     ) -> list[dict[str, Any]]:
    a1: list[Any] = []
    q1 = (f"SELECT 'failure' AS kind, f.failure_id AS id, f.equipment_id, e.name AS equipment_name, e.line_id, "
          "f.detected_ts AS ts, NULL::TIMESTAMP AS end_ts, f.severity, f.failure_mode AS label, "
          "f.documented_cause AS detail, NULL::DOUBLE AS duration_min, f._record_id, f._source_id, f._source_file, "
          f"f._source_sheet, f._source_row FROM main.failure f LEFT JOIN {_EQ} e USING (equipment_id) "
          "WHERE NOT coalesce(f._is_duplicate, false) AND lower(f.severity) IN ('critical', 'high')")
    q1 += _window_sql("f.detected_ts", tr, a1) + _where_scope("e.line_id", site, line, a1)
    q1 += f" ORDER BY f.detected_ts DESC NULLS LAST LIMIT {LIST_LIMIT}"
    a2: list[Any] = []
    q2 = ("SELECT 'downtime' AS kind, d.downtime_id AS id, d.equipment_id, e.name AS equipment_name, "
          "coalesce(d.line_id, e.line_id) AS line_id, d.start_ts AS ts, d.end_ts, NULL AS severity, "
          "coalesce(d.reason_code, d.category) AS label, d.description AS detail, d.duration_min, d._record_id, "
          f"d._source_id, d._source_file, d._source_sheet, d._source_row FROM main.downtime_event d LEFT JOIN {_EQ} e "
          "USING (equipment_id) WHERE NOT coalesce(d._is_duplicate, false) AND lower(coalesce(d.category, '')) = 'unplanned'")
    q2 += _window_sql("d.start_ts", tr, a2) + _where_scope("coalesce(d.line_id, e.line_id)", site, line, a2)
    q2 += f" ORDER BY d.duration_min DESC NULLS LAST, d.start_ts DESC LIMIT {LIST_LIMIT}"
    rows = try_fetch(con, q1, a1) + try_fetch(con, q2, a2)
    rows.sort(key=lambda r: str(r.get("ts") or ""), reverse=True)
    for r in rows:
        r["locator"] = {"record_id": r.pop("_record_id"), "source_id": r.pop("_source_id"),
                        "source_file": r.pop("_source_file"), "sheet": r.pop("_source_sheet"), "row": r.pop("_source_row")}
    return rows[: 2 * LIST_LIMIT]


def _inventory_below_safety(con: Any, as_of: datetime | None) -> list[dict[str, Any]]:
    args: list[Any] = []
    cond = ""
    if as_of is not None:
        cond = " AND snapshot_date <= CAST(? AS DATE)"
        args.append(as_of.date().isoformat())
    rows = try_fetch(con, f"""
        WITH s AS (
            SELECT *, row_number() OVER (PARTITION BY product_id, warehouse ORDER BY snapshot_date DESC) AS rn
            FROM main.inventory_snapshot WHERE NOT coalesce(_is_duplicate, false){cond})
        SELECT s.product_id, p.name AS product_name, s.warehouse, s.snapshot_date, s.on_hand_qty, s.safety_stock,
               s.safety_stock - s.on_hand_qty AS shortfall, s._record_id, s._source_id, s._source_file,
               s._source_sheet, s._source_row
        FROM s LEFT JOIN (SELECT product_id, any_value(name) AS name FROM main.product GROUP BY 1) p USING (product_id)
        WHERE s.rn = 1 AND s.on_hand_qty IS NOT NULL AND s.safety_stock IS NOT NULL AND s.on_hand_qty < s.safety_stock
        ORDER BY shortfall DESC LIMIT 50""", args)
    for r in rows:
        r["locator"] = {"record_id": r.pop("_record_id"), "source_id": r.pop("_source_id"),
                        "source_file": r.pop("_source_file"), "sheet": r.pop("_source_sheet"), "row": r.pop("_source_row")}
    return rows


def _late_orders(con: Any, r: KpiResult, as_of: datetime | None) -> list[dict[str, Any]]:
    rids = [x.get("_record_id") for x in r.records.get("sales_order", []) if x.get("_record_id")]
    if not rids:
        return []
    rows = try_fetch(con, """
        SELECT o.order_id, o.customer_id, c.name AS customer_name, o.product_id, o.qty, o.order_date, o.due_date,
               o.ship_date, o.status, o.late_penalty_per_day, o._record_id, o._source_id, o._source_file,
               o._source_sheet, o._source_row
        FROM main.sales_order o
        LEFT JOIN (SELECT customer_id, any_value(name) AS name FROM main.customer GROUP BY 1) c USING (customer_id)
        WHERE o._record_id IN (SELECT unnest(?)) ORDER BY o.due_date""", [rids])
    ref = as_of.date() if as_of else None
    for o in rows:
        due, ship = o.get("due_date"), o.get("ship_date")
        try:
            d = datetime.fromisoformat(str(due)).date()
            end = datetime.fromisoformat(str(ship)).date() if ship else ref
            o["days_late"] = (end - d).days if end else None
        except (TypeError, ValueError):
            o["days_late"] = None
        o["shipped"] = ship is not None
        o["locator"] = {"record_id": o.pop("_record_id"), "source_id": o.pop("_source_id"),
                        "source_file": o.pop("_source_file"), "sheet": o.pop("_source_sheet"), "row": o.pop("_source_row")}
    rows.sort(key=lambda o: -(o.get("days_late") or 0))
    return rows


def compute_overview(ctx: Any, window: str | None, start: datetime | None, end: datetime | None,
                     site: list[str] | None, line: list[str] | None, include_scopes: bool = True) -> dict[str, Any]:
    from nexus.semantic.layer import SemanticLayer

    sem = ctx.semantic
    layer = sem if isinstance(sem, SemanticLayer) else None
    configured = getattr(ctx.settings, "as_of", None) or None
    con = ctx.connect()
    try:
        as_of, as_of_source = resolve_as_of(con, layer, configured)
        params: dict[str, Any] = {"site": site, "line": line}
        if start or end:
            params.update(start=start, end=end)
        elif window is not None and window.strip().lower() not in _ALL:
            if resolve_time(window, as_of) is None:
                raise ApiError(422, "invalid_window", f"cannot interpret time window {window!r}",
                               detail={"examples": ["last 30 days", "last week", "this month", "2024-03-01..2024-03-31",
                                                    "ötən ay", "all"]})
            params["time_expression"] = window
        params = {k: v for k, v in params.items() if v not in (None, [], "")}
        # independent KPI computations run in parallel, each on its own read-only connection
        engine = KpiEngine(ctx.connect, layer=layer, as_of=configured, warehouse_version=ctx.version)
        jobs: dict[Any, KpiParams] = {("all", m): KpiParams(metric=m, **params) for m in OVERVIEW_METRICS}
        if include_scopes:
            for m in SCOPE_METRICS:
                for level in ("site", "line"):
                    jobs[(level, m)] = KpiParams(metric=m, group_by=[level], **params)
        jobs[("equipment", "downtime")] = KpiParams(metric="downtime", group_by=["equipment"], **params)
        with ThreadPoolExecutor(max_workers=KPI_WORKERS, thread_name_prefix="overview-kpi") as pool:
            futs = {k: pool.submit(engine.compute, p) for k, p in jobs.items()}
            computed = {k: f.result() for k, f in futs.items()}
        results = {m: computed[("all", m)] for m in OVERVIEW_METRICS}
        tiles = {m: _tile(r, {k: (v.isoformat() if isinstance(v, datetime) else v) for k, v in params.items()})
                 for m, r in results.items()}
        time_range = next((r.time_range for r in results.values() if r.time_range and r.time_range.get("start_utc")), None)
        sites = {r["site_id"]: {**r, "kpis": {}} for r in try_fetch(
            con, "SELECT site_id, any_value(name) AS name, any_value(timezone) AS timezone FROM main.site "
                 "WHERE NOT coalesce(_is_duplicate, false) GROUP BY site_id ORDER BY site_id")}
        lines = {r["line_id"]: {**r, "kpis": {}} for r in try_fetch(
            con, "SELECT line_id, any_value(site_id) AS site_id, any_value(name) AS name FROM main.line "
                 "WHERE NOT coalesce(_is_duplicate, false) GROUP BY line_id ORDER BY line_id")}
        if site:
            sites = {k: v for k, v in sites.items() if k in site}
            lines = {k: v for k, v in lines.items() if v.get("site_id") in site}
        if line:
            lines = {k: v for k, v in lines.items() if k in line}
        scope_notes: dict[str, dict[str, str]] = {"site": {}, "line": {}}
        for m in SCOPE_METRICS if include_scopes else []:
            for level, key, target in (("site", "site_id", sites), ("line", "line_id", lines)):
                r = computed[(level, m)]
                vals, note = _scope_values(r, key)
                if note:
                    scope_notes[level][m] = note
                for k, item in target.items():
                    item["kpis"][m] = vals.get(k) or {"value": None, "unit": r.unit, "status": "insufficient",
                                                      "note": note or "no data for this scope in the window"}
        dt = computed[("equipment", "downtime")]
        eq_names = {r["equipment_id"]: r for r in try_fetch(
            con, f"SELECT equipment_id, name, line_id FROM {_EQ}")}
        top = sorted([b for b in dt.breakdown if b.get("value")], key=lambda b: -(b.get("value") or 0))[:10]
        top_assets = [{"equipment_id": b.get("equipment_id"), "name": (eq_names.get(b.get("equipment_id")) or {}).get("name"),
                       "line_id": (eq_names.get(b.get("equipment_id")) or {}).get("line_id"),
                       "downtime_min": b.get("value"),
                       "components": {k: v for k, v in b.items() if k not in ("equipment_id", "value")}} for b in top]
        events = _critical_events(con, time_range, site, line)
        inventory = _inventory_below_safety(con, as_of)
        late = _late_orders(con, results["late_orders"], as_of)
        synthetic = bool(try_fetch(con, "SELECT 1 FROM meta.sources WHERE synthetic LIMIT 1"))
    finally:
        con.close()
    return {
        "warehouse_version": ctx.version, "as_of": as_of.isoformat() if as_of else None, "as_of_source": as_of_source,
        "window": window, "time_range": time_range, "filters": {"site": site, "line": line}, "synthetic": synthetic,
        "kpis": tiles,
        "sites": list(sites.values()), "lines": list(lines.values()), "scope_notes": scope_notes,
        "top_downtime_assets": {"items": top_assets, "status": dt.status, "unit": dt.unit,
                                "note": (dt.missing_inputs or [None])[0]},
        "critical_events": {"items": events, "definition": "failures with severity high/critical and the longest "
                            "unplanned downtime events in the window (most recent first)"},
        "inventory_below_safety_stock": {"items": inventory, "definition": "latest snapshot per product and warehouse "
                                         "on or before as_of with on_hand_qty < safety_stock (not filtered by site/line)"},
        "late_orders": {"items": late, "status": results["late_orders"].status,
                        "count": results["late_orders"].value,
                        "definition": "orders due in the window and on/before as_of, not shipped by the due date "
                                      "(same rule as the late_orders KPI; cancelled orders excluded)"},
    }


@router.get("/overview")
def overview(window: str | None = Query("last 30 days", max_length=80,
                                        description="EN/AZ time expression, or 'all'"),
             start: datetime | None = Query(None), end: datetime | None = Query(None),
             site: list[str] | None = Query(None), line: list[str] | None = Query(None),
             scopes: bool = Query(True, description="also compute per-site / per-line tiles"),
             state: AppState = Depends(get_state)) -> dict[str, Any]:
    ctx = state.context()
    assert ctx is not None
    site = [s for s in (site or []) if s][:20] or None
    line = [x for x in (line or []) if x][:50] or None
    return cached_overview(state, ctx, window, start, end, site, line, scopes)


def cached_overview(state: AppState, ctx: Any, window: str | None = "last 30 days", start: datetime | None = None,
                    end: datetime | None = None, site: list[str] | None = None, line: list[str] | None = None,
                    scopes: bool = True) -> dict[str, Any]:
    key = ("overview", ctx.version, window, start, end, tuple(site or ()), tuple(line or ()), scopes,
           getattr(state.settings, "as_of", None))
    return state.cache.get_or_compute(key, lambda: compute_overview(ctx, window, start, end, site, line, scopes))


@router.get("/findings")
def proactive_findings(state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Verified cross-source discrepancies of the current data version (computed once per version, cached)."""
    from nexus.analytics.proactive import discover  # noqa: PLC0415

    ctx = state.context()
    assert ctx is not None
    ov = cached_overview(state, ctx)
    items = state.cache.get_or_compute(("findings", ctx.version), lambda: discover(ctx, ov))
    return {"warehouse_version": ctx.version, "findings": items}
