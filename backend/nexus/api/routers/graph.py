"""Knowledge Graph Explorer: search, node details, neighborhood, paths, dependencies, failure
propagation, timelines and the asset-flow overview. Graph-query results carry their evidence
(edges with provenance and record locators) next to a React-Flow-ready ``ui`` payload."""
from __future__ import annotations

from collections import Counter
from typing import Any

from fastapi import APIRouter, Depends, Query

from ..deps import AppState, get_state
from ..errors import ApiError

router = APIRouter(prefix="/graph", tags=["knowledge-graph"])


def _node_q() -> Any:
    return Query(..., min_length=1, max_length=300, description="node id ('Equipment:X'), entity id, label or alias")



def _graph(state: AppState, version: str | None = None) -> Any:
    ctx = state.context(version)
    assert ctx is not None
    g = ctx.graph
    if g is None:
        raise ApiError(503, "graph_unavailable", "the knowledge graph of this warehouse version is not available",
                       detail=ctx.load_errors.get("graph"))
    return ctx, g


def _result(res: Any, g: Any, ui: bool = True) -> dict[str, Any]:
    from nexus.graph.export import result_to_ui

    out = {"query": res.query, "status": res.status, "summary": res.summary, "data": res.data,
           "evidence": [e.model_dump(mode="json") for e in res.evidence], "truncated": res.truncated,
           "warnings": res.warnings, "coverage": res.coverage}
    if ui and res.status == "ok":
        out["ui"] = result_to_ui(g, res)
    return out


def _window(start: str | None, end: str | None) -> tuple[str | None, str | None] | None:
    return (start, end) if (start or end) else None


def _rels(rels: str | None) -> list[str] | None:
    if not rels:
        return None
    out = [r.strip().upper() for r in rels.split(",") if r.strip()]
    for r in out:
        if not r.replace("_", "").isalnum() or len(r) > 40:
            raise ApiError(400, "invalid_rels", f"invalid relation name {r!r}")
    return out or None


@router.get("/search")
def search(q: str = Query(..., min_length=1, max_length=200), cls: str | None = Query(None, max_length=64),
           limit: int = Query(20, ge=1, le=100), state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Find nodes by id / label / alias (case-, diacritic- and separator-insensitive; fuzzy as a fallback)."""
    ctx, g = _graph(state)
    matches = g.lookup(q, cls, limit=limit)
    fuzzy = False
    if not matches:
        matches = g.lookup(q, cls, limit=limit, fuzzy=True)
        fuzzy = bool(matches)
    items = []
    for m in matches:
        d = m.to_dict() if hasattr(m, "to_dict") else dict(vars(m))
        d["node"] = g.node_summary(m.node_id, max_props=6)
        items.append(d)
    return {"warehouse_version": ctx.version, "query": q, "fuzzy": fuzzy, "items": items}


@router.get("/node/{node_id:path}")
def node(node_id: str, state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Node attributes, relation counts per direction and original-source locators."""
    if len(node_id) > 300:
        raise ApiError(400, "invalid_node", "node id too long")
    ctx, g = _graph(state)
    nid = node_id
    if nid not in g:
        res = g.resolve(node_id)
        if res.status != "resolved":
            raise ApiError(404 if res.status == "not_found" else 409, f"node_{res.status}",
                           f"node {node_id!r} is {res.status.replace('_', ' ')}",
                           detail={"candidates": [m.to_dict() if hasattr(m, "to_dict") else str(m)
                                                  for m in (res.candidates or [])][:10]})
        nid = res.node_id
    summary = g.node_summary(nid, max_props=40)
    out_rel = Counter(k for _, k, _, _ in g.out_edges(nid))
    in_rel = Counter(k for _, k, _, _ in g.in_edges(nid))
    attrs = g.g.nodes[nid]
    return {"warehouse_version": ctx.version, "node": summary, "aliases": list(attrs.get("aliases") or [])[:50],
            "out_edges": dict(out_rel), "in_edges": dict(in_rel), "degree": g.g.degree(nid),
            "locators": g.locators_for(summary.get("record_ids") or [], limit=20)}


@router.get("/neighborhood")
def neighborhood(node: str = _node_q(), depth: int = Query(2, ge=1, le=4), rels: str | None = Query(None, max_length=500),
                 classes: str | None = Query(None, max_length=500),
                 start: str | None = Query(None, alias="from", max_length=40),
                 end: str | None = Query(None, alias="to", max_length=40),
                 max_nodes: int = Query(150, ge=10, le=500), state: AppState = Depends(get_state)) -> dict[str, Any]:
    """k-hop neighborhood (relation / class / time-window filters) as a React Flow payload plus evidence."""
    from nexus.graph.queries import neighborhood as nb

    ctx, g = _graph(state)
    cls = [c.strip() for c in classes.split(",") if c.strip()] if classes else None
    res = nb(g, node, hops=depth, rels=_rels(rels), classes=cls, window=_window(start, end), max_nodes=max_nodes)
    return {"warehouse_version": ctx.version, **_result(res, g)}


@router.get("/path")
def path(a: str = _node_q(), b: str = _node_q(), max_hops: int = Query(4, ge=1, le=8),
         max_paths: int = Query(5, ge=1, le=20), rels: str | None = Query(None, max_length=500),
         state: AppState = Depends(get_state)) -> dict[str, Any]:
    from nexus.graph.queries import find_paths

    ctx, g = _graph(state)
    res = find_paths(g, a, b, max_hops=max_hops, max_paths=max_paths, rels=_rels(rels))
    return {"warehouse_version": ctx.version, **_result(res, g)}


@router.get("/dependencies")
def dependencies(node: str = _node_q(), direction: str = Query("both", pattern=r"^(upstream|downstream|both)$"),
                 max_depth: int = Query(10, ge=1, le=20), state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Transitive upstream / downstream asset dependencies (FEEDS, SUPPLIES_UTILITY)."""
    from nexus.graph.queries import dependency_closure

    ctx, g = _graph(state)
    res = dependency_closure(g, node, direction=direction, max_depth=max_depth)  # type: ignore[arg-type]
    return {"warehouse_version": ctx.version, **_result(res, g)}


@router.get("/propagation")
def propagation(node: str = _node_q(), start: str | None = Query(None, alias="from", max_length=40),
                end: str | None = Query(None, alias="to", max_length=40),
                order_horizon_days: float | None = Query(None, ge=0, le=365),
                state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Layered failure / impact propagation: equipment -> lines -> runs -> batches -> inventory -> orders -> customers.
    Structural / temporal exposure, not proven causation (see ``data`` caveats)."""
    from nexus.graph.queries import impact_propagation

    ctx, g = _graph(state)
    res = impact_propagation(g, node, start=start, end=end, order_horizon_days=order_horizon_days)
    return {"warehouse_version": ctx.version, **_result(res, g)}


@router.get("/timeline")
def timeline(node: str = _node_q(), start: str | None = Query(None, alias="from", max_length=40),
             end: str | None = Query(None, alias="to", max_length=40), max_events: int = Query(300, ge=1, le=2000),
             include_documents: bool = Query(True), state: AppState = Depends(get_state)) -> dict[str, Any]:
    from nexus.graph.queries import event_timeline

    ctx, g = _graph(state)
    res = event_timeline(g, node, start=start, end=end, max_events=max_events, include_documents=include_documents)
    return {"warehouse_version": ctx.version, **_result(res, g, ui=False)}


@router.get("/genealogy")
def genealogy(node: str = _node_q(), state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Batch <-> run <-> line <-> operator <-> material lot <-> inspections; orders are product-level candidates."""
    from nexus.graph.queries import production_genealogy

    ctx, g = _graph(state)
    res = production_genealogy(g, node)
    return {"warehouse_version": ctx.version, **_result(res, g)}


@router.get("/overview")
def overview(scope: str | None = Query(None, max_length=300, description="site / line / enterprise; default all"),
             include_external: bool = Query(True), state: AppState = Depends(get_state)) -> dict[str, Any]:
    """Asset-flow layout (process order) for the whole plant or one scope, plus the site -> line hierarchy."""
    from nexus.graph.export import asset_flow_view

    ctx, g = _graph(state)

    def build() -> dict[str, Any]:
        hierarchy = []
        for s in sorted(g.nodes_by_class("Site")):
            lines = sorted(dst for _, k, dst, _ in g.out_edges(s, ["HAS_LINE"]))
            hierarchy.append({"site": g.node_summary(s, max_props=6),
                              "lines": [{**g.node_summary(ln, max_props=6),
                                         "equipment": sum(1 for _ in g.out_edges(ln, ["HAS_EQUIPMENT"]))} for ln in lines]})
        st = g.stats()
        # live layer for the map: unplanned stop minutes / count per machine over the last 30 days of the data,
        # straight from the downtime records (duplicates excluded) — used for the heat colour on each machine
        heat: dict[str, dict[str, Any]] = {}
        try:
            from nexus.agent.tools import data_as_of  # noqa: PLC0415

            as_of = data_as_of(ctx)
            if as_of:
                con = ctx.connect()
                try:
                    rows = con.execute(
                        "SELECT equipment_id, count(*), sum(duration_min), max(start_ts) FROM main.downtime_event "
                        "WHERE equipment_id IS NOT NULL AND NOT coalesce(_is_duplicate, false) AND category = 'unplanned' "
                        "AND start_ts >= CAST(? AS TIMESTAMP) - INTERVAL 30 DAY AND start_ts < CAST(? AS TIMESTAMP) "
                        "GROUP BY 1", [str(as_of)[:19], str(as_of)[:19]]).fetchall()
                finally:
                    con.close()
                heat = {r[0]: {"stops": int(r[1]), "minutes": float(r[2] or 0), "last": str(r[3])} for r in rows}
        except Exception:  # noqa: BLE001 — the map still works without the live layer
            heat = {}
        return {"warehouse_version": ctx.version, "scope": scope, "heat": heat, "heat_window_days": 30,
                "stats": {k: st.get(k) for k in ("nodes", "edges", "nodes_by_class", "edges_by_rel", "derived_edges",
                                                 "unverified_edges")},
                "hierarchy": hierarchy, "flow": asset_flow_view(g, scope, include_external=include_external)}

    return state.cache.get_or_compute(("graph_overview", ctx.version, scope, include_external), build)
