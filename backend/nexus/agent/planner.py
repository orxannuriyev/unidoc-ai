"""Deterministic planner: :class:`~nexus.agent.router.Understanding` -> tool plan (a small DAG).

Plans come from intent templates, are parameterised from the understanding (entities, time
window, metrics, tables) and from *binding variables* that earlier steps produce
(``$focus_entity``, ``$focus_start`` ... — filled by the orchestrator after a group finishes).
Steps in the same ``group`` are independent and run in parallel; groups run in order.

Template SQL is generated from the canonical schema + semantic layer (table temporal
semantics, reference columns), never from dataset knowledge, and still passes the SQL guard.
Tools owned by other modules (analytics / investigation) are bound by parameter-name
conventions (:func:`nexus.agent.tools.bind_params`) and skipped when not registered.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from pydantic import BaseModel, Field

from .router import Understanding

__all__ = ["PlanStep", "Plan", "make_plan", "events_sql", "linked_records_sql", "exceedance_sql", "sql_lit",
           "widen_window", "list_sql", "ranking_sql"]


class PlanStep(BaseModel):
    id: str
    tool: str
    params: dict[str, Any] = Field(default_factory=dict)
    bind: bool = Field(default=False, description="fill params from the binding bag by name conventions")
    group: int = 0
    depends_on: list[str] = Field(default_factory=list)
    purpose: str = ""
    interpret: str | None = Field(default=None, description="offline interpreter turning the result into findings")
    section: str = "what_happened"
    optional: bool = True


class Plan(BaseModel):
    intent: str
    steps: list[PlanStep] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    unavailable: list[str] = Field(default_factory=list, description="tools the template wanted but are not registered")

    def groups(self) -> list[list[PlanStep]]:
        out: dict[int, list[PlanStep]] = {}
        for s in self.steps:
            out.setdefault(s.group, []).append(s)
        return [out[k] for k in sorted(out)]

    def summary(self) -> list[dict[str, Any]]:
        return [{"id": s.id, "tool": s.tool, "group": s.group, "purpose": s.purpose, "depends_on": s.depends_on}
                for s in self.steps]


# ----------------------------------------------------------------------------- SQL builders


def sql_lit(v: Any) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)):
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"


def _ts(v: Any) -> str:
    s = v.isoformat() if hasattr(v, "isoformat") else str(v)
    return "TIMESTAMP " + sql_lit(s.replace("T", " ")[:19])


def _dt(v: Any) -> datetime | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


def widen_window(window: dict[str, Any] | None, *, days_before: int = 7, as_of: Any = None) -> dict[str, Any]:
    end = _dt((window or {}).get("end")) or _dt(as_of) or datetime.utcnow()
    start = _dt((window or {}).get("start")) or end
    return {"start": (start - timedelta(days=days_before)).isoformat(), "end": end.isoformat(),
            "label": f"{days_before} days before the original window", "widened": True}


def _dim_filter(sem: Any, table: str, alias: str, dims: dict[str, list[str]]) -> list[str]:
    """Predicates restricting ``table`` to the given site/line/equipment/product ids, through
    reference columns of the canonical schema (one hop via equipment / line when needed)."""
    cols = sem.canonical.tables[table].columns
    preds: list[str] = []
    for dim, ids in dims.items():
        if not ids:
            continue
        lst = ", ".join(sql_lit(i) for i in ids)
        col = f"{dim}_id"
        if col in cols:
            preds.append(f"{alias}.{col} IN ({lst})")
        elif dim == "line" and "equipment_id" in cols:
            preds.append(f"{alias}.equipment_id IN (SELECT equipment_id FROM main.equipment WHERE line_id IN ({lst}))")
        elif dim == "site" and "line_id" in cols:
            preds.append(f"{alias}.line_id IN (SELECT line_id FROM main.line WHERE site_id IN ({lst}))")
        elif dim == "site" and "equipment_id" in cols:
            preds.append(f"{alias}.equipment_id IN (SELECT e.equipment_id FROM main.equipment e JOIN main.line l "
                         f"ON e.line_id = l.line_id WHERE l.site_id IN ({lst}))")
        elif dim == "equipment" and "line_id" in cols:
            preds.append(f"{alias}.line_id IN (SELECT line_id FROM main.equipment WHERE equipment_id IN ({lst}))")
        elif dim == "product" and "batch_id" in cols:
            preds.append(f"{alias}.batch_id IN (SELECT batch_id FROM main.product_batch WHERE product_id IN ({lst}))")
    return preds


def _time_pred(sem: Any, table: str, alias: str, window: dict[str, Any] | None) -> list[str]:
    if not window or not (window.get("start") or window.get("end")):
        return []
    tmp = sem.temporal.get(table)
    start_col = tmp.start if tmp else sem.time_column(table)
    if not start_col:
        return []
    end_col = tmp.end if tmp and tmp.kind == "interval" else None
    preds = []
    if window.get("end"):
        preds.append(f"{alias}.{start_col} < {_ts(window['end'])}")
    if window.get("start"):
        if end_col:
            preds.append(f"coalesce({alias}.{end_col}, {alias}.{start_col}) >= {_ts(window['start'])}")
        else:
            preds.append(f"{alias}.{start_col} >= {_ts(window['start'])}")
    return preds


def events_sql(sem: Any, table: str, window: dict[str, Any] | None, dims: dict[str, list[str]], limit: int = 50,
               extra: list[str] | None = None) -> str | None:
    """Events of ``table`` overlapping ``window`` (unplanned first, longest first when known).
    ``extra``: additional predicates on alias ``t`` (glossary value terms of the semantic layer)."""
    if table not in sem.canonical.tables:
        return None
    t = sem.canonical.tables[table]
    cols = [c for c in t.columns]
    # _total: the full number of matching rows (the listing itself is capped by LIMIT)
    sel = ", ".join(f"t.{c}" for c in cols) + ", t._record_id, t._source_file, t._source_sheet, t._source_row, count(*) OVER () AS _total"
    where = ["coalesce(t._is_duplicate, false) = false"] + _time_pred(sem, table, "t", window) \
        + _dim_filter(sem, table, "t", dims) + [f"({p})" for p in extra or []]
    tmp = sem.temporal.get(table)
    order: list[str] = []
    if "category" in t.columns and t.columns["category"].allowed and "unplanned" in t.columns["category"].allowed:
        order.append("CASE WHEN t.category = 'unplanned' THEN 0 ELSE 1 END")
    if tmp and tmp.duration_column:
        order.append(f"t.{tmp.duration_column} DESC NULLS LAST")
    start_col = tmp.start if tmp else t.time_column
    if start_col:
        order.append(f"t.{start_col} DESC")
    return (f"SELECT {sel} FROM main.{table} t WHERE " + " AND ".join(where)
            + (" ORDER BY " + ", ".join(order) if order else "") + f" LIMIT {int(limit)}")


def list_sql(sem: Any, table: str, window: dict[str, Any] | None, dims: dict[str, list[str]], limit: int = 50,
             extra: list[str] | None = None) -> str | None:
    return events_sql(sem, table, window, dims, limit, extra)


def ranking_sql(sem: Any, table: str, dim: str, window: dict[str, Any] | None, dims: dict[str, list[str]],
                limit: int = 20, extra: list[str] | None = None) -> str | None:
    """Count (and total duration when defined) of ``table`` rows per ``dim`` id."""
    if table not in sem.canonical.tables:
        return None
    t = sem.canonical.tables[table]
    col = f"{dim}_id"
    if col not in t.columns:
        return None
    tmp = sem.temporal.get(table)
    where = ["coalesce(t._is_duplicate, false) = false", f"t.{col} IS NOT NULL"] + _time_pred(sem, table, "t", window) \
        + _dim_filter(sem, table, "t", dims) + [f"({p})" for p in extra or []]
    agg = "count(*) AS events"
    order = "events DESC"
    if tmp and tmp.duration_column:
        agg += f", sum(t.{tmp.duration_column}) AS total_{tmp.duration_column}"
        order = f"total_{tmp.duration_column} DESC NULLS LAST, events DESC"
    return f"SELECT t.{col}, {agg} FROM main.{table} t WHERE " + " AND ".join(where) + f" GROUP BY t.{col} ORDER BY {order} LIMIT {int(limit)}"


def linked_records_sql(sem: Any, table: str, key_col: str, ids: list[str], limit: int = 20) -> str | None:
    if table not in sem.canonical.tables or not ids:
        return None
    t = sem.canonical.tables[table]
    if key_col not in t.columns:
        return None
    cols = ", ".join(f"t.{c}" for c in t.columns)
    lst = ", ".join(sql_lit(i) for i in ids[:50])
    return (f"SELECT {cols}, t._record_id, t._source_file, t._source_sheet, t._source_row FROM main.{table} t "
            f"WHERE coalesce(t._is_duplicate, false) = false AND t.{key_col} IN ({lst}) LIMIT {int(limit)}")


def exceedance_sql(sem: Any, equipment_ids: list[str], start: Any, end: Any, limit: int = 20) -> str | None:
    """Readings outside each sensor's documented normal band on the given equipment in [start, end)."""
    tabs = sem.canonical.tables
    if "sensor_reading" not in tabs or "sensor" not in tabs or not equipment_ids:
        return None
    s_cols = tabs["sensor"].columns
    if not {"normal_min", "normal_max", "equipment_id"} <= set(s_cols):
        return None
    lst = ", ".join(sql_lit(i) for i in equipment_ids)
    return (
        "SELECT s.sensor_id, s.equipment_id, s.measure, s.unit, s.normal_min, s.normal_max, "
        "min(r.ts) AS first_exceedance, max(r.ts) AS last_exceedance, count(*) AS readings_outside_band, "
        "max(r.value) AS max_value, min(r.value) AS min_value "
        "FROM main.sensor_reading r JOIN main.sensor s ON r.sensor_id = s.sensor_id "
        f"WHERE s.equipment_id IN ({lst}) AND coalesce(r._is_duplicate, false) = false "
        f"AND r.ts >= {_ts(start)} AND r.ts < {_ts(end)} "
        "AND ((s.normal_max IS NOT NULL AND r.value > s.normal_max) OR (s.normal_min IS NOT NULL AND r.value < s.normal_min)) "
        "GROUP BY s.sensor_id, s.equipment_id, s.measure, s.unit, s.normal_min, s.normal_max "
        f"ORDER BY first_exceedance LIMIT {int(limit)}"
    )


# ----------------------------------------------------------------------------- templates

#: glossary tables that describe events an investigation starts from (in preference order)
_EVENT_TABLES = ("downtime_event", "failure", "maintenance_work_order", "quality_inspection", "sales_order",
                 "production_run", "sensor_reading")


class _Builder:
    def __init__(self, u: Understanding, available: set[str]):
        self.u = u
        self.available = available
        self.steps: list[PlanStep] = []
        self.notes: list[str] = []
        self.unavailable: list[str] = []

    def add(self, tool: str, params: dict[str, Any] | None = None, *, group: int = 0, purpose: str = "",
            interpret: str | None = None, section: str = "what_happened", bind: bool = False,
            depends_on: list[str] | None = None) -> PlanStep | None:
        if tool not in self.available:
            if tool not in self.unavailable:
                self.unavailable.append(tool)
            return None
        st = PlanStep(id=f"s{len(self.steps) + 1}", tool=tool, params=params or {}, group=group, purpose=purpose,
                      interpret=interpret, section=section, bind=bind, depends_on=depends_on or [])
        self.steps.append(st)
        return st

    def plan(self) -> Plan:
        return Plan(intent=self.u.intent, steps=self.steps, notes=self.notes, unavailable=self.unavailable)


def _event_table(u: Understanding, default: str = "downtime_event") -> str:
    for t in _EVENT_TABLES:
        if t in u.tables:
            return t
    return default


def _kpi_time(p: dict[str, Any], u: Understanding, win: dict[str, Any] | None) -> None:
    """KPI windows: the original expression when the user gave one (the KPI engine localises it to the
    scope's time zone), else the UTC window."""
    tw = u.time_window or {}
    if tw.get("text") and u.time_explicit and "time_window" not in u.carried_over:
        p["time_expression"] = tw["text"]
    elif win:
        p["start"], p["end"], p["timezone"] = win.get("start"), win.get("end"), "UTC"


def _window(u: Understanding) -> dict[str, Any] | None:
    return {k: u.time_window[k] for k in ("start", "end") if u.time_window and u.time_window.get(k)} or None


def make_plan(u: Understanding, sem: Any, available: set[str]) -> Plan:
    """Intent template -> plan. ``available`` = registered tool names."""
    b = _Builder(u, available)
    dims = u.dims()
    win = _window(u)
    entity = u.resolved[0] if u.resolved else None
    intent = u.intent

    if intent in ("out_of_scope", "clarify"):
        return b.plan()

    if intent in ("kpi_query", "comparison") and u.measure:
        mp = dict(u.measure)
        mp["window"] = dict(u.time_window) if u.time_window else None
        mp["compare"] = dict(u.compare) if u.compare else None
        mp["entity_filters"] = list(u.resolved)
        vf = list(u.value_filters.get(mp["table"], []))
        labels = []
        for tid in u.glossary_terms:
            term = next((g for g in getattr(sem, "glossary", []) if g.id == tid), None)
            if term is not None and term.kind == "value" and any(tg.table == mp["table"] for tg in term.maps_to):
                words = (term.az if u.language == "az" else term.en) or term.en or [tid]
                labels.append(words[0])
        mp["filter_labels"] = labels
        if mp.get("agg") == "share":
            mp["share_filters"] = vf
        else:
            mp["filters"] = vf
        if u.time_grain:
            mp["time_grain"] = u.time_grain
        mp["lang"] = u.language
        b.add("measure_calculate", mp, purpose=f"derived measure {mp.get('measure')}", interpret="measure",
              section="what_happened")
        return b.plan()

    if intent == "kpi_query" or (intent == "comparison" and u.metrics):
        metrics = u.metrics or []
        if u.compare and metrics:
            # change question about a governed KPI: both periods by the KPI engine, compared like-for-like
            b.add("measure_calculate", {"metric": metrics[0], "window": dict(u.time_window or {}) or None,
                                        "compare": dict(u.compare), "entity_filters": list(u.resolved), "lang": u.language},
                  purpose=f"compare {metrics[0]} with the previous period", interpret="measure", section="what_happened")
            if not (u.group_by or u.time_grain):
                return b.plan()
            metrics = metrics[:1]
        if not metrics:
            b.notes.append("no governed metric recognised")
        for m in metrics[:3]:
            p: dict[str, Any] = {"metric": m, **{k: v for k, v in dims.items()}}
            _kpi_time(p, u, win)
            if u.group_by:
                p["group_by"] = u.group_by
            if u.time_grain:
                p["time_grain"] = u.time_grain
            b.add("kpi_calculate", p, purpose=f"compute {m}", interpret="kpi", section="what_happened")
        if not metrics:
            _lookup(b, u, sem, dims, win)
        return b.plan()

    if intent == "root_cause":
        table = _event_table(u)
        sql = events_sql(sem, table, win, dims)
        b.add("sql_query", {"sql": sql, "purpose": f"{table} events in the investigation window"},
              purpose="find the events to explain", interpret="events", section="what_happened")
        if table == "downtime_event":
            p = {"metric": "unplanned_downtime", **dims}
            _kpi_time(p, u, win)
            b.add("kpi_calculate", p, purpose="total unplanned downtime in scope", interpret="kpi", section="what_happened")
        # group 1: explain the focus event
        b.add("sql_query", {"sql": "$linked_failure_sql", "purpose": "failure records linked to the focus event"},
              group=1, purpose="documented failure / cause", interpret="linked_failure", section="why")
        b.add("sql_query", {"sql": "$linked_wo_sql", "purpose": "work orders linked to the focus event"},
              group=1, purpose="maintenance records", interpret="linked_wo", section="why")
        has_rca = "root_cause_analysis" in b.available
        has_bi = "business_impact" in b.available
        b.add("root_cause_analysis", {}, bind=True, group=1, purpose="statistical / temporal root-cause analysis",
              interpret="generic", section="why")
        if not has_rca:  # deterministic fallbacks when the RCA engine is not deployed
            b.add("sql_query", {"sql": "$exceedance_sql", "purpose": "sensor readings outside the normal band before the event"},
                  group=1, purpose="precursor signals (temporal precedence)", interpret="exceedances", section="why")
            b.add("anomaly_detect", {}, bind=True, group=1, purpose="anomalies before the event", interpret="generic",
                  section="why")
        b.add("event_timeline", {"entity": "$focus_entity", "start": "$lookback_start", "end": "$focus_end_plus"},
              group=1, purpose="timeline around the focus event", interpret="timeline", section="what_happened")
        b.add("failure_propagation", {"entity": "$focus_entity", "start": "$focus_start", "end": "$focus_end"},
              group=1, purpose="downstream exposure", interpret="propagation", section="affected")
        b.add("business_impact", {}, bind=True, group=1, purpose="business impact (realized vs exposure)",
              interpret="generic", section="impact")
        if not has_bi:
            _impact_kpis(b, group=1)
        b.add("document_search", {"query": "$doc_query", "entity": "$focus_entity", "k": 4},
              group=1, purpose="incident reports / manuals / logs about the focus entity", interpret="documents", section="why")
        return b.plan()

    if intent == "impact":
        if entity or u.tables:
            table = _event_table(u)
            if not entity:
                b.add("sql_query", {"sql": events_sql(sem, table, win, dims), "purpose": f"{table} events in scope"},
                      purpose="find the triggering events", interpret="events")
            else:
                b.notes.append(f"impact seeded at {entity}")
        b.add("business_impact", {}, bind=True, group=1, purpose="business impact (realized vs exposure)",
              interpret="generic", section="impact")
        b.add("failure_propagation", {"entity": "$focus_entity", "start": "$focus_start", "end": "$focus_end"},
              group=1, purpose="downstream exposure", interpret="propagation", section="affected")
        if "business_impact" not in b.available:
            _impact_kpis(b, group=1)
        return b.plan()

    if intent == "timeline":
        if entity:
            b.add("event_timeline", {"entity": entity, **(win or {})}, purpose="events around the entity",
                  interpret="timeline")
        else:
            table = _event_table(u)
            b.add("sql_query", {"sql": events_sql(sem, table, win, dims), "purpose": f"{table} events in the window"},
                  purpose="events in the window", interpret="events")
            b.add("event_timeline", {"entity": "$focus_entity", "start": "$lookback_start", "end": "$focus_end_plus"},
                  group=1, purpose="timeline of the main event", interpret="timeline")
        return b.plan()

    if intent == "relationship":
        if len(u.resolved) >= 2:
            b.add("graph_path", {"source": u.resolved[0], "target": u.resolved[1], **(win or {})},
                  purpose="relationship paths", interpret="graph_generic", section="what_happened")
        elif entity and entity.startswith("Equipment:"):
            b.add("asset_dependencies", {"equipment": entity, "direction": "both", **(win or {})},
                  purpose="upstream / downstream dependencies", interpret="dependencies")
        elif entity:
            b.add("graph_neighborhood", {"entity": entity, "hops": 2, **(win or {})}, purpose="related entities",
                  interpret="graph_generic")
        else:
            b.notes.append("relationship question without a resolved entity")
        return b.plan()

    if intent == "document_question":
        q = u.question
        if u.followup and "entities" in u.carried_over and u.resolved:
            # "what documents are there about this?" has no content words of its own: search for the carried-over entities
            q = f"{q} " + " ".join(nid.split(":", 1)[-1] for nid in u.resolved[:3])
        p = {"query": q, "k": 6}
        if entity:
            p["entity"] = entity
        b.add("document_search", p, purpose="find the relevant passages", interpret="documents", section="what_happened")
        return b.plan()

    if intent == "anomaly":
        st = b.add("anomaly_detect", {}, bind=True, purpose="statistical anomaly detection", interpret="generic")
        if st is None:
            eq = dims.get("equipment") or []
            if eq and win:
                b.add("sql_query", {"sql": exceedance_sql(sem, eq, win["start"], win["end"]),
                                    "purpose": "readings outside the documented normal band"},
                      purpose="band exceedances (fallback)", interpret="exceedances")
            elif eq:
                b.add("sql_query", {"sql": "$exceedance_window_sql", "purpose": "readings outside the documented normal band"},
                      purpose="band exceedances (fallback)", interpret="exceedances")
        return b.plan()

    if intent == "comparison":
        table = _event_table(u, default="downtime_event")
        dim = (u.group_by or ["line"])[0]
        sql = ranking_sql(sem, table, dim, win, dims, extra=u.value_filters.get(table))
        if sql:
            b.add("sql_query", {"sql": sql, "purpose": f"{table} by {dim}"}, purpose="ranking", interpret="ranking")
        return b.plan()

    if intent == "data_quality":
        b.add("schema_discover", {"include_quality": True, "question": u.question}, purpose="data-quality scores",
              interpret="quality")
        return b.plan()

    _lookup(b, u, sem, dims, win)
    return b.plan()


def _impact_kpis(b: _Builder, group: int) -> None:
    """Deterministic impact fallback: lost units and downtime cost of the focus stop (KPI engine)."""
    for metric, purpose in (("lost_units", "production lost during the stop"),
                            ("downtime_cost", "downtime cost (only with explicit cost parameters)")):
        b.add("kpi_calculate", {"metric": metric, "line": "$focus_lines", "start": "$focus_start", "end": "$focus_end",
                                "timezone": "UTC"}, group=group, purpose=purpose, interpret="kpi", section="impact")


def _lookup(b: _Builder, u: Understanding, sem: Any, dims: dict[str, list[str]], win: dict[str, Any] | None) -> None:
    entity = u.resolved[0] if u.resolved else None
    tables = [t for t in u.tables if t in sem.canonical.tables]
    event_tables = [t for t in tables if t in sem.temporal]
    if event_tables:
        t = event_tables[0]
        b.add("sql_query", {"sql": list_sql(sem, t, win, dims, extra=u.value_filters.get(t)), "purpose": f"{t} records in scope"},
              purpose=f"list {t}", interpret="events")
    elif tables and u.value_filters.get(tables[0]):
        # a specific record set was asked for (e.g. one business parameter): read exactly those rows
        t = tables[0]
        b.add("sql_query", {"sql": list_sql(sem, t, None, {}, extra=u.value_filters.get(t)), "purpose": f"{t} records"},
              purpose=f"list {t}", interpret="events")
    elif entity:
        b.add("graph_neighborhood", {"entity": entity, "hops": 1}, purpose="entity details and relations",
              interpret="graph_generic")
    elif tables:
        t = tables[0]
        b.add("sql_query", {"sql": list_sql(sem, t, None, dims, extra=u.value_filters.get(t)), "purpose": f"{t} records"},
              purpose=f"list {t}",
              interpret="events")
    else:
        b.add("schema_discover", {"question": u.question}, purpose="what data is available", interpret="quality")
