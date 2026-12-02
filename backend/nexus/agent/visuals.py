"""Adaptive visualization selection.

Every candidate presentation is built only from structured results the investigation already produced
(charts from analytics tools, timeline events, impact steps, graph edges and record previews in the evidence
ledger). Each candidate is scored on two things:

* data shape — how much structure the result actually carries (number of periods, categories, events,
  graph nodes, record rows; whether the x axis is temporal);
* question fit — what the question asks for, taken from the router's understanding (intent, time grain,
  group-by dimension, resolved entities), not from keywords in the visualization code.

The best candidate above a threshold becomes the primary visual shown inside the answer; the others are kept as
secondary (shown under details). Simple factual answers (one number, no structure) get no visual.
"""
from __future__ import annotations

import re
from typing import Any

from nexus.core.evidence import Answer, Visual

PRIMARY_MIN = 0.55
MAX_VISUALS = 5

# question fit by intent for each presentation kind (0..1); a kind missing from a row fits weakly (0.3)
_FIT: dict[str, dict[str, float]] = {
    "timeline": {"timeline": 1.0, "root_cause": 0.9, "impact": 0.55, "anomaly": 0.6},
    "impact_chain": {"impact": 1.0, "root_cause": 0.75, "relationship": 0.5},
    "line": {"kpi_query": 0.65, "anomaly": 0.9, "comparison": 0.45, "lookup": 0.4},
    "bar": {"comparison": 1.0, "kpi_query": 0.7, "root_cause": 0.45, "impact": 0.45, "lookup": 0.4},
    "waterfall": {"impact": 0.7, "root_cause": 0.4},
    "gantt": {"timeline": 0.6, "root_cause": 0.5},
    "graph": {"relationship": 1.0, "impact": 0.5, "root_cause": 0.35},
    "table": {"lookup": 0.95, "data_quality": 0.8, "comparison": 0.35, "document_question": 0.2},
}
_TEMPORAL_X = re.compile(r"^(period|ts|date|day|week|month|time|start|bucket_start)$", re.I)
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}")


def _fit(kind: str, intent: str | None) -> float:
    return _FIT.get(kind, {}).get(intent or "", 0.3)


def _sat(n: float, full: float) -> float:
    """Information score saturating at ``full`` items."""
    return max(0.0, min(1.0, n / full))


def _temporal(spec: Any) -> bool:
    x = spec.x or ""
    if _TEMPORAL_X.match(x):
        return True
    vals = [r.get(x) for r in spec.data[:5] if isinstance(r, dict)]
    return bool(vals) and all(isinstance(v, str) and _ISO.match(v) for v in vals)


def _label(ctx: Any, nid: str) -> str:
    try:
        lab = ctx.graph.node(nid).get("label")
    except Exception:  # noqa: BLE001
        lab = None
    return str(lab or nid.split(":", 1)[-1])


def _graph_candidate(ans: Answer, ctx: Any) -> tuple[dict[str, Any], list[str]] | None:
    edges: list[dict[str, Any]] = []
    ev_ids: list[str] = []
    seen: set[tuple[str, str, str]] = set()
    for ev in ans.evidence:
        for e in ev.graph_edges or []:
            key = (str(e.get("src")), str(e.get("rel")), str(e.get("dst")))
            if None in key or key in seen:
                continue
            seen.add(key)
            edges.append({"src": key[0], "rel": key[1], "dst": key[2], "evidence_id": ev.id,
                          "record_ids": list(e.get("record_ids") or [])[:3], "derived": bool(e.get("derived"))})
            if ev.id not in ev_ids:
                ev_ids.append(ev.id)
    if len(edges) < 2:
        return None
    focus = set(ans.entities)
    edges = _neighbourhood(edges, focus)
    if len(edges) < 2:
        return None
    ev_ids = list(dict.fromkeys(e["evidence_id"] for e in edges))
    ids = list(dict.fromkeys([x for e in edges for x in (e["src"], e["dst"])]))
    nodes = [{"id": n, "label": _label(ctx, n), "cls": n.split(":", 1)[0], "focus": n in focus} for n in ids]
    return {"nodes": nodes, "edges": edges}, ev_ids


MAX_GRAPH_NODES = 16


def _neighbourhood(edges: list[dict[str, Any]], focus: set[str]) -> list[dict[str, Any]]:
    """Readable contextual subgraph: entities within two hops of the answer's subject, at most MAX_GRAPH_NODES."""
    adj: dict[str, list[dict[str, Any]]] = {}
    for e in edges:
        adj.setdefault(e["src"], []).append(e)
        adj.setdefault(e["dst"], []).append(e)
    start = [f for f in focus if f in adj] or [max(adj, key=lambda n: len(adj[n]))]
    keep: list[str] = list(dict.fromkeys(start))
    frontier = list(keep)
    for _ in range(2):
        nxt: list[str] = []
        for n in frontier:
            # verified (non-derived) links first
            for e in sorted(adj.get(n, []), key=lambda e: e["derived"]):
                other = e["dst"] if e["src"] == n else e["src"]
                if other not in keep and len(keep) < MAX_GRAPH_NODES:
                    keep.append(other)
                    nxt.append(other)
        frontier = nxt
    ks = set(keep)
    return [e for e in edges if e["src"] in ks and e["dst"] in ks]


def _table_candidate(ans: Answer) -> tuple[dict[str, Any], list[str], str] | None:
    """Largest record preview of the investigation (rows exactly as queried, each linked to its source)."""
    best = None
    for ev in ans.evidence:
        rows = [r for r in ev.preview if isinstance(r, dict)]
        if len(rows) < 2 or ev.kind.value not in ("sql", "record"):
            continue
        cols = [c for c in rows[0] if not str(c).startswith("_")]
        if len(cols) < 2:
            continue
        if best is None or len(rows) > len(best[1]):
            best = (ev, rows, cols)
    if best is None:
        return None
    ev, rows, cols = best
    locs = ev.locators or []
    out_rows = []
    for i, r in enumerate(rows[:50]):
        rid = r.get("_record_id") or (locs[i].record_id if i < len(locs) else None) or (ev.record_ids[i] if i < len(ev.record_ids) else None)
        out_rows.append({"cells": {c: r.get(c) for c in cols[:10]}, "record_id": rid})
    return {"columns": cols[:10], "rows": out_rows, "row_count": ev.row_count, "table": ev.table}, [ev.id], ev.title


def select_visuals(u: Any, ans: Answer, ctx: Any = None) -> list[Visual]:
    if ans.abstained:
        return []
    intent = ans.intent or getattr(u, "intent", None)
    grain = getattr(u, "time_grain", None)
    grouped = bool(getattr(u, "group_by", None))
    cands: list[Visual] = []

    def add(kind: str, title: str, info: float, reason: str, **kw: Any) -> None:
        fit = _fit(kind, intent)
        cands.append(Visual(id="", kind=kind, title=title, score=round(0.6 * fit + 0.4 * info, 3), reason=reason, **kw))

    # analytics charts (already computed by tools from SQL / KPI results)
    for i, spec in enumerate(ans.charts):
        n = len(spec.data)
        if spec.type in ("line", "area") or (spec.type == "bar" and _temporal(spec) and n >= 4):
            if n < 3:
                continue
            kind = "line"
            info = _sat(n, 8)
            reason = f"{n} periods over time"
            if grain:
                info = max(info, 0.9)
                reason += f" (asked per {grain})"
            add(kind, spec.title, info, reason, chart_index=i, evidence_ids=spec.evidence_ids)
        elif spec.type in ("bar", "stacked_bar"):
            if n < 2:
                continue
            info = _sat(n, 5) * (1.0 if grouped or intent == "comparison" else 0.8)
            add("bar", spec.title, info, f"{n} categories compared", chart_index=i, evidence_ids=spec.evidence_ids)
        elif spec.type == "waterfall" and n >= 2:
            add("waterfall", spec.title, _sat(n, 4), "loss broken into steps", chart_index=i, evidence_ids=spec.evidence_ids)
        elif spec.type == "gantt" and n >= 2:
            add("gantt", spec.title, _sat(n, 6) * 0.8, f"{n} events on a time axis", chart_index=i, evidence_ids=spec.evidence_ids)

    if len(ans.timeline) >= 2:
        n = len(ans.timeline)
        ids = list(dict.fromkeys(e for ev in ans.timeline for e in ev.evidence_ids))
        add("timeline", "Timeline", _sat(n, 6), f"{n} dated events in sequence", evidence_ids=ids[:20])
    if len(ans.impact_chain) >= 2:
        n = len(ans.impact_chain)
        ids = list(dict.fromkeys(e for st in ans.impact_chain for e in st.evidence_ids))
        add("impact_chain", "Impact chain", _sat(n, 5), f"{n} linked consequences", evidence_ids=ids[:20])
    g = _graph_candidate(ans, ctx)
    if g:
        data, ids = g
        n = len(data["nodes"])
        add("graph", "Connections", _sat(n, 6), f"{n} connected entities", data=data, evidence_ids=ids)
    tb = _table_candidate(ans)
    if tb:
        data, ids, title = tb
        n = len(data["rows"])
        # a list answer is a table; for analytical intents the table is supporting detail
        add("table", title, _sat(n, 5) * (1.0 if intent in ("lookup", "data_quality") else 0.6), f"{n} source records",
            data=data, evidence_ids=ids)

    if not cands:
        return []
    cands.sort(key=lambda v: v.score, reverse=True)
    out: list[Visual] = []
    seen_charts: set[int] = set()
    for v in cands:
        if v.chart_index is not None:
            if v.chart_index in seen_charts:
                continue
            seen_charts.add(v.chart_index)
        out.append(v)
        if len(out) >= MAX_VISUALS:
            break
    for i, v in enumerate(out):
        v.id = f"V{i + 1}"
    if out[0].score >= PRIMARY_MIN:
        out[0].role = "primary"
    return out
