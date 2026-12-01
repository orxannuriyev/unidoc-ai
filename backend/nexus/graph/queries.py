"""Graph queries over the temporal industrial knowledge graph.

Every query returns a :class:`GraphQueryResult` with JSON-safe ``data`` plus one
or more ``EvidenceRef(kind=graph)`` whose ``graph_edges`` list each traversed edge
as ``{src, rel, dst, valid_from, valid_to, record_ids, ...}`` and whose
``record_ids`` / ``locators`` resolve to the original file / sheet / row. Result
sizes are always bounded; truncation is reported, never hidden.

Queries never compute business impact numbers: they surface the related entities
and the record values stored on them. Financial quantification lives in
``analytics/impact.py``.

The class and relation names used here are ontology vocabulary
(``semantic/ontology.yaml``); property names come from ontology ``roles`` — no
dataset-specific knowledge.
"""
from __future__ import annotations

import itertools
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import Any, Iterable, Literal

import networkx as nx
from pydantic import BaseModel, Field

from ..core.evidence import EvidenceKind, EvidenceRef, SourceLocator, ToolResult
from .store import IndustrialGraph, TimeWindow, is_date_only, iso, json_safe, to_datetime

# ---------------------------------------------------------------------------
# ontology vocabulary
# ---------------------------------------------------------------------------
C_EQUIPMENT, C_COMPONENT, C_SENSOR, C_LINE = "Equipment", "Component", "Sensor", "ProductionLine"
C_FAILURE, C_DOWNTIME, C_WO, C_RUN = "Failure", "DowntimeEvent", "MaintenanceWorkOrder", "ProductionRun"
C_PRODUCT, C_BATCH, C_LOT, C_INSPECTION = "Product", "ProductBatch", "MaterialLot", "QualityInspection"
C_DEFECT, C_INVENTORY, C_ORDER, C_CUSTOMER = "Defect", "InventoryPosition", "SalesOrder", "Customer"
C_CHUNK = "DocumentChunk"

FLOW_RELS = ("FEEDS", "SUPPLIES_UTILITY")

# ---------------------------------------------------------------------------
# bounds
# ---------------------------------------------------------------------------
MAX_HOPS = 4
HARD_MAX_NODES = 2000
EVIDENCE_MAX_EDGES = 400
EVIDENCE_MAX_RECORD_IDS = 600
EVIDENCE_MAX_LOCATORS = 60
EVIDENCE_PREVIEW = 25

WindowLike = TimeWindow | tuple | dict | None


class GraphQueryResult(BaseModel):
    """Uniform result of every graph query."""

    query: str
    status: Literal["ok", "empty", "not_found", "ambiguous", "error"] = "ok"
    summary: str = ""
    data: dict[str, Any] = Field(default_factory=dict)
    evidence: list[EvidenceRef] = Field(default_factory=list)
    truncated: bool = False
    warnings: list[str] = Field(default_factory=list)
    coverage: dict[str, Any] = Field(default_factory=dict)

    def all_edges(self) -> list[dict[str, Any]]:
        seen, out = set(), []
        for ev in self.evidence:
            for e in ev.graph_edges:
                k = (e["src"], e["rel"], e["dst"])
                if k not in seen:
                    seen.add(k)
                    out.append(e)
        return out

    def to_tool_result(self, tool: str | None = None) -> ToolResult:
        status = {"ok": "ok", "empty": "insufficient", "not_found": "insufficient",
                  "ambiguous": "insufficient", "error": "error"}[self.status]
        return ToolResult(tool=tool or f"graph_{self.query}", status=status, summary=self.summary,
                          data=self.data, evidence=list(self.evidence), warnings=list(self.warnings),
                          coverage={**self.coverage, "truncated": self.truncated})


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def as_window(window: WindowLike = None, start: Any = None, end: Any = None) -> TimeWindow | None:
    """Accept TimeWindow | (start, end) | {"start","end"} | separate start/end."""
    if isinstance(window, TimeWindow):
        return None if window.unbounded else window
    if isinstance(window, (tuple, list)) and len(window) == 2:
        start, end = window
    elif isinstance(window, dict):
        start, end = window.get("start"), window.get("end")
    if start is None and end is None:
        return None
    return TimeWindow.of(start, end)


def _active(attrs: dict[str, Any], w: TimeWindow | None) -> bool:
    return w is None or w.overlaps(attrs.get("valid_from"), attrs.get("valid_to"))


class _Evidence:
    """Collects traversed edges/nodes and renders an EvidenceRef."""

    def __init__(self, g: IndustrialGraph) -> None:
        self.g = g
        self.edges: dict[tuple[str, str, str], dict[str, Any]] = {}
        self.nodes: dict[str, None] = {}

    def edge(self, src: str, rel: str, dst: str, data: dict | None = None) -> None:
        k = (src, rel, dst)
        if k not in self.edges:
            self.edges[k] = self.g.edge_dict(src, rel, dst, data)
        self.nodes.setdefault(src)
        self.nodes.setdefault(dst)

    def node(self, nid: str) -> None:
        self.nodes.setdefault(nid)

    def __bool__(self) -> bool:
        return bool(self.edges or self.nodes)

    def ref(self, eid: str, title: str, tool: str) -> EvidenceRef:
        edges = list(self.edges.values())
        rids: dict[str, None] = {}
        for e in edges:
            for r in e["record_ids"]:
                rids.setdefault(r)
        for n in self.nodes:
            for r in self.g.node(n).get("record_ids", []):
                rids.setdefault(r)
        rid_list = list(rids)[:EVIDENCE_MAX_RECORD_IDS]
        locators = [SourceLocator(source_id=_s(l.get("source_id")), source_file=_s(l.get("source_file")),
                                  sheet=_s(l.get("sheet")), row=_i(l.get("row")), record_id=l["record_id"])
                    for l in self.g.locators_for(rid_list, EVIDENCE_MAX_LOCATORS)]
        for e in edges:  # document provenance (file + page)
            for p in e.get("provenance") or []:
                if p.get("chunk_id") and len(locators) < EVIDENCE_MAX_LOCATORS:
                    locators.append(SourceLocator(source_file=_s(p.get("source_file")), page=_i(p.get("page")),
                                                  section=_s(p.get("section"))))
        tables = sorted({t for e in edges for t in e.get("tables", []) if t})
        return EvidenceRef(
            id=eid, kind=EvidenceKind.graph, title=title, table=",".join(tables) or None,
            record_ids=rid_list, locators=locators, row_count=len(edges),
            preview=[self.g.node_summary(n, max_props=8) for n in itertools.islice(self.nodes, EVIDENCE_PREVIEW)],
            graph_edges=edges[:EVIDENCE_MAX_EDGES], warehouse_version=self.g.warehouse_version, tool=tool,
        )


def _s(v: Any) -> str | None:
    return None if v is None else str(v)


def _i(v: Any) -> int | None:
    try:
        return None if v is None else int(v)
    except (TypeError, ValueError):
        return None


def _resolve(g: IndustrialGraph, query: str, entity: str, cls: str | Iterable[str] | None = None
             ) -> tuple[str | None, GraphQueryResult | None]:
    res = g.resolve(entity, cls)
    if res.status == "resolved":
        return res.node_id, None
    cands = [c.to_dict() for c in res.candidates[:10]]
    msg = (f"'{entity}' is ambiguous ({len(cands)} candidates); not auto-selected"
           if res.status == "ambiguous" else f"no graph entity matches '{entity}'")
    return None, GraphQueryResult(query=query, status=res.status, summary=msg,
                                  data={"entity": entity, "candidates": cands})


def _brief(g: IndustrialGraph, nid: str, **extra: Any) -> dict[str, Any]:
    out = g.node_summary(nid, max_props=10)
    out.update(extra)
    return out


def _clamp(v: int, lo: int, hi: int) -> int:
    return max(lo, min(int(v), hi))


def _edges_both(g: IndustrialGraph, nid: str, rels: set[str] | None, direction: str):
    """Yield (src, rel, dst, data, other) around a node in deterministic order."""
    items = []
    if direction in ("out", "both"):
        items += [(u, k, v, d, v) for u, k, v, d in g.out_edges(nid) if rels is None or k in rels]
    if direction in ("in", "both"):
        items += [(u, k, v, d, u) for u, k, v, d in g.in_edges(nid) if rels is None or k in rels]
    items.sort(key=lambda t: (t[1], t[4]))
    return items


def _class_rank(g: IndustrialGraph, cls: str) -> int:
    return int(g.class_info(cls).get("layout_rank", 99))


# ---------------------------------------------------------------------------
# 1. neighborhood
# ---------------------------------------------------------------------------


def neighborhood(
    g: IndustrialGraph,
    entity: str,
    *,
    hops: int = 2,
    rels: Iterable[str] | None = None,
    classes: Iterable[str] | None = None,
    window: WindowLike = None,
    direction: Literal["out", "in", "both"] = "both",
    include_derived: bool = True,
    max_nodes: int = 200,
    max_neighbors_per_node: int = 60,
) -> GraphQueryResult:
    """Entity-centric k-hop subgraph with relation, class and time-window filters.

    Nodes outside ``classes`` are neither returned nor expanded (the seed always is).
    Edges and nodes not valid in ``window`` are skipped.
    """
    q = "neighborhood"
    seed, err = _resolve(g, q, entity)
    if err:
        return err
    hops = _clamp(hops, 0, MAX_HOPS)
    max_nodes = _clamp(max_nodes, 1, HARD_MAX_NODES)
    w = as_window(window)
    rset = set(rels) if rels else None
    cset = set(classes) if classes else None
    depth: dict[str, int] = {seed: 0}
    ev = _Evidence(g)
    ev.node(seed)
    truncated = False
    warnings: list[str] = []
    frontier = [seed]
    for h in range(1, hops + 1):
        nxt: list[str] = []
        for n in frontier:
            fanout = 0
            for u, k, v, d, other in _edges_both(g, n, rset, direction):
                if not include_derived and d.get("derived"):
                    continue
                if not _active(d, w):
                    continue
                oa = g.node(other)
                if cset and oa.get("cls") not in cset:
                    continue
                if not _active(oa, w):
                    continue
                if other not in depth:
                    if len(depth) >= max_nodes:
                        truncated = True
                        continue
                    if fanout >= max_neighbors_per_node:
                        truncated = True
                        warnings.append(f"{n}: neighbor fan-out capped at {max_neighbors_per_node}")
                        break
                    fanout += 1
                    depth[other] = h
                    nxt.append(other)
                ev.edge(u, k, v, d)
        frontier = nxt
        if not frontier:
            break
    nodes = [_brief(g, n, hop=depth[n]) for n in sorted(depth, key=lambda x: (depth[x], x))]
    edges = list(ev.edges.values())
    summary = f"{len(nodes) - 1} entities within {hops} hop(s) of {seed} via {len(edges)} relation(s)"
    return GraphQueryResult(
        query=q, status="ok" if len(nodes) > 1 else "empty", summary=summary,
        data={"seed": seed, "hops": hops, "window": w.to_dict() if w else None, "nodes": nodes, "edges": edges},
        evidence=[ev.ref("E1", f"Neighborhood of {g.node(seed).get('label')} ({hops} hops)", q)],
        truncated=truncated, warnings=sorted(set(warnings))[:10],
    )


# ---------------------------------------------------------------------------
# 2. paths
# ---------------------------------------------------------------------------


def _bidirectional_balls(g: IndustrialGraph, a: str, b: str, max_hops: int, allowed, max_explore: int
                        ) -> tuple[set[str], bool]:
    """Grow BFS balls around ``a`` and ``b`` (always expanding the cheaper frontier,
    measured by total degree) until their radii sum to ``max_hops``. Every simple path
    of length <= max_hops then lies inside the union of both balls. Nodes whose
    distance lower bound d(a,x) + d(x,b) exceeds ``max_hops`` are pruned (a node outside
    a complete ball of radius r is at distance >= r + 1). Returns the candidate node set
    and whether the exploration budget stopped growth early (results may be partial)."""
    seen: dict[str, dict[str, int]] = {a: {a: 0}, b: {b: 0}}
    frontier = {a: [a], b: [b]}
    radius = {a: 0, b: 0}
    explored = 2
    capped = False

    def neighbors(n: str) -> Iterable[str]:
        for _, k, v, d in g.out_edges(n):
            if allowed(k, d, v):
                yield v
        for u, k, _, d in g.in_edges(n):
            if allowed(k, d, u):
                yield u

    while radius[a] + radius[b] < max_hops:
        live = [s for s in (a, b) if frontier[s]]
        if not live:
            break
        side = min(live, key=lambda s: (sum(g.g.degree(n) for n in frontier[s]), s != a))
        nxt = []
        for n in frontier[side]:
            for o in neighbors(n):
                if o not in seen[side]:
                    if explored >= max_explore:
                        capped = True
                        break
                    seen[side][o] = radius[side] + 1
                    nxt.append(o)
                    explored += 1
            if capped:
                break
        frontier[side] = nxt
        radius[side] += 1
        if capped:
            break
    da, db = seen[a], seen[b]
    keep = {x for x in set(da) | set(db)
            if da.get(x, radius[a] + 1) + db.get(x, radius[b] + 1) <= max_hops}
    return keep | {a, b}, capped


def find_paths(
    g: IndustrialGraph,
    source: str,
    target: str,
    *,
    max_hops: int = 4,
    max_paths: int = 5,
    rels: Iterable[str] | None = None,
    window: WindowLike = None,
    include_derived: bool = True,
    max_explore: int = 60000,
) -> GraphQueryResult:
    """Bounded shortest simple paths between two entities (edge direction ignored for
    reachability, but each hop reports the true edge direction)."""
    q = "paths"
    a, err = _resolve(g, q, source)
    if err:
        return err
    b, err = _resolve(g, q, target)
    if err:
        return err
    max_hops = _clamp(max_hops, 1, 6)
    max_paths = _clamp(max_paths, 1, 20)
    if a == b:
        return GraphQueryResult(query=q, status="empty", summary="source and target are the same entity",
                                data={"source": a, "target": b, "paths": []})
    w = as_window(window)
    rset = set(rels) if rels else None

    def allowed(k: str, d: dict, other: str) -> bool:
        return ((rset is None or k in rset) and (include_derived or not d.get("derived"))
                and _active(d, w) and _active(g.node(other), w))

    keep, capped = _bidirectional_balls(g, a, b, max_hops, allowed, max_explore)
    H = nx.Graph()
    H.add_nodes_from((a, b))
    pair_edges: dict[frozenset, list[tuple[str, str, str, dict]]] = defaultdict(list)
    for n in keep:
        for u, k, v, d in g.out_edges(n):
            if v in keep and allowed(k, d, v):
                H.add_edge(u, v)
                pair_edges[frozenset((u, v))].append((u, k, v, d))
    # exact pruning on the (now small) candidate graph: d(a,x) + d(x,b) <= max_hops
    da = nx.single_source_shortest_path_length(H, a, cutoff=max_hops)
    db = nx.single_source_shortest_path_length(H, b, cutoff=max_hops) if b in da else {}
    H = H.subgraph([n for n in da if n in db and da[n] + db[n] <= max_hops]).copy()
    H.add_nodes_from((a, b))
    ev = _Evidence(g)
    paths_out = []
    try:
        for path in nx.shortest_simple_paths(H, a, b):
            if len(path) - 1 > max_hops or len(paths_out) >= max_paths:
                break
            hops_out = []
            for x, y in zip(path, path[1:]):
                cands = sorted(pair_edges[frozenset((x, y))], key=lambda t: (t[3].get("derived", False), t[1]))
                u, k, v, d = cands[0]
                ev.edge(u, k, v, d)
                hops_out.append({"src": u, "rel": k, "dst": v, "direction": "forward" if u == x else "backward",
                                 "alt_rels": [c[1] for c in cands[1:]]})
            paths_out.append({"length": len(path) - 1, "nodes": [_brief(g, n) for n in path], "hops": hops_out})
    except nx.NetworkXNoPath:
        pass
    summary = (f"{len(paths_out)} path(s) between {a} and {b} (<= {max_hops} hops)" if paths_out
               else f"no path of <= {max_hops} hops between {a} and {b}")
    return GraphQueryResult(
        query=q, status="ok" if paths_out else "empty", summary=summary,
        data={"source": a, "target": b, "window": w.to_dict() if w else None, "paths": paths_out},
        evidence=[ev.ref("E1", f"Paths {g.node(a).get('label')} -> {g.node(b).get('label')}", q)] if ev else [],
        truncated=capped,
        warnings=["exploration budget reached; longer/alternative paths may be missing"] if capped else [],
    )


# ---------------------------------------------------------------------------
# 3. asset dependency closure
# ---------------------------------------------------------------------------


def _closure(g: IndustrialGraph, seeds: list[str], direction: str, rels: tuple[str, ...], max_depth: int,
             w: TimeWindow | None, max_nodes: int, ev: _Evidence) -> tuple[dict[str, dict[str, Any]], bool]:
    """BFS over flow relations. Returns {node: {depth, via:[edge...]}}."""
    info: dict[str, dict[str, Any]] = {s: {"depth": 0, "via": []} for s in seeds}
    frontier = list(seeds)
    truncated = False
    for depth in range(1, max_depth + 1):
        nxt = []
        for n in frontier:
            items = []
            if direction in ("downstream", "both"):
                items += [(u, k, v, d, v) for u, k, v, d in g.out_edges(n, rels)]
            if direction in ("upstream", "both"):
                items += [(u, k, v, d, u) for u, k, v, d in g.in_edges(n, rels)]
            for u, k, v, d, other in sorted(items, key=lambda t: (t[1], t[4])):
                if not _active(d, w):
                    continue
                if other not in info:
                    if len(info) >= max_nodes:
                        truncated = True
                        continue
                    info[other] = {"depth": depth, "via": []}
                    nxt.append(other)
                if info[other]["depth"] == depth:
                    info[other]["via"].append({"src": u, "rel": k, "dst": v})
                ev.edge(u, k, v, d)
        frontier = nxt
        if not frontier:
            break
    return info, truncated


def _lines_of(g: IndustrialGraph, eq: str, w: TimeWindow | None) -> list[tuple[str, dict]]:
    return [(u, d) for u, k, _, d in g.in_edges(eq, ["HAS_EQUIPMENT"]) if _active(d, w)]


def dependency_closure(
    g: IndustrialGraph,
    equipment: str,
    *,
    direction: Literal["downstream", "upstream", "both"] = "downstream",
    rels: Iterable[str] = FLOW_RELS,
    max_depth: int = 10,
    window: WindowLike = None,
    max_nodes: int = 500,
) -> GraphQueryResult:
    """Transitive upstream / downstream asset dependencies (FEEDS, SUPPLIES_UTILITY)."""
    q = "dependency_closure"
    seed, err = _resolve(g, q, equipment, C_EQUIPMENT)
    if err:
        return err
    w = as_window(window)
    ev = _Evidence(g)
    ev.node(seed)
    info, truncated = _closure(g, [seed], direction, tuple(rels), _clamp(max_depth, 1, 25), w,
                               _clamp(max_nodes, 1, HARD_MAX_NODES), ev)
    nodes = []
    lines: dict[str, list[str]] = defaultdict(list)
    for n in sorted(info, key=lambda x: (info[x]["depth"], x)):
        ln = [u for u, _ in _lines_of(g, n, w)]
        for l in ln:
            lines[l].append(n)
        nodes.append(_brief(g, n, depth=info[n]["depth"], via=info[n]["via"], lines=ln))
    dependents = len(nodes) - 1
    return GraphQueryResult(
        query=q, status="ok" if dependents else "empty",
        summary=f"{dependents} {direction} dependent asset(s) of {seed} across {len(lines)} line(s)",
        data={"seed": seed, "direction": direction, "rels": list(rels), "nodes": nodes,
              "lines": [{"line": l, "label": g.node(l).get("label"), "equipment": sorted(v)} for l, v in sorted(lines.items())],
              "max_depth_reached": max((i["depth"] for i in info.values()), default=0)},
        evidence=[ev.ref("E1", f"{direction.capitalize()} dependencies of {g.node(seed).get('label')}", q)],
        truncated=truncated,
    )


# ---------------------------------------------------------------------------
# 4. failure / impact propagation
# ---------------------------------------------------------------------------


def _hull(intervals: Iterable[tuple[datetime | None, datetime | None]]) -> tuple[datetime | None, datetime | None]:
    starts = [s for s, _ in intervals if s is not None]
    ends = [e for s, e in intervals if e is not None] + starts
    return (min(starts) if starts else None, max(ends) if ends else None)


def _impact_seed(g: IndustrialGraph, nid: str, ev: _Evidence) -> tuple[list[str], list[str], tuple, list[str]]:
    """Resolve an entity/event to affected equipment / lines plus a time hint."""
    a = g.node(nid)
    cls = a.get("cls")
    eqs: set[str] = set()
    lines: set[str] = set()
    intervals = [(a.get("valid_from"), a.get("valid_to"))]
    notes: list[str] = []

    def eq_of_component(c: str) -> None:
        for u, k, v, d in g.in_edges(c, ["HAS_COMPONENT"]):
            ev.edge(u, k, v, d)
            eqs.add(u)

    if cls == C_EQUIPMENT:
        eqs.add(nid)
        intervals = []
    elif cls in (C_COMPONENT, C_SENSOR):
        for u, k, v, d in g.in_edges(nid, ["HAS_COMPONENT", "HAS_SENSOR"]):
            ev.edge(u, k, v, d)
            eqs.add(u)
        intervals = []
    elif cls == C_LINE:
        lines.add(nid)
        intervals = []
    elif cls in (C_FAILURE, C_DOWNTIME, C_WO):
        for u, k, v, d in g.in_edges(nid, ["HAD_FAILURE", "HAD_DOWNTIME", "HAS_WORK_ORDER"]):
            ev.edge(u, k, v, d)
            ucls = g.node(u).get("cls")
            if ucls == C_EQUIPMENT:
                eqs.add(u)
            elif ucls == C_COMPONENT:
                eq_of_component(u)
            elif ucls == C_LINE:
                lines.add(u)
        if cls == C_FAILURE:  # recorded consequences widen the window
            for u, k, v, d in g.out_edges(nid, ["CAUSED_DOWNTIME"]):
                ev.edge(u, k, v, d)
                va = g.node(v)
                intervals.append((va.get("valid_from"), va.get("valid_to")))
                for uu, kk, vv, dd in g.in_edges(v, ["HAD_DOWNTIME"]):
                    if g.node(uu).get("cls") == C_LINE:
                        ev.edge(uu, kk, vv, dd)
                        lines.add(uu)
        if not eqs and not lines:
            notes.append(f"{nid} is not linked to any equipment or line")
    else:
        notes.append(f"impact propagation is not defined for class {cls}")
    return sorted(eqs), sorted(lines), _hull(intervals) if intervals else (None, None), notes


def _inventory_view(g: IndustrialGraph, nid: str, w: TimeWindow | None) -> dict[str, Any]:
    on_hand_p = g.role(C_INVENTORY, "on_hand")
    safety_p = g.role(C_INVENTORY, "safety_stock")
    asof_p = g.role(C_INVENTORY, "as_of")
    a = g.node(nid)
    latest = {"as_of": iso(a.get(asof_p)), "on_hand": a.get(on_hand_p), "safety_stock": a.get(safety_p),
              "record_id": a.get("record_ids", [None])[-1]}
    at_start = None
    if w and w.start and a.get("history") and asof_p:
        prior = [h for h in a["history"] if (to_datetime(h.get(asof_p)) or datetime.max) <= w.start]
        if prior:
            h = prior[-1]
            at_start = {"as_of": iso(h.get(asof_p)), "on_hand": h.get(on_hand_p),
                        "safety_stock": h.get(safety_p), "record_id": h.get("record_id")}
    ref = at_start or latest
    below = None
    if isinstance(ref.get("on_hand"), (int, float)) and isinstance(ref.get("safety_stock"), (int, float)):
        below = ref["on_hand"] < ref["safety_stock"]
    return {"latest_snapshot": json_safe(latest), "snapshot_before_window": json_safe(at_start),
            "below_safety_stock": below,
            "basis": "snapshot_before_window" if at_start else "latest_snapshot"}


def impact_propagation(
    g: IndustrialGraph,
    entity: str,
    *,
    window: WindowLike = None,
    start: Any = None,
    end: Any = None,
    max_depth: int = 10,
    order_horizon_days: float | None = None,
    max_per_layer: int = 100,
) -> GraphQueryResult:
    """Layered failure / impact propagation chain.

    seed (equipment event) -> dependent equipment (FEEDS/SUPPLIES_UTILITY, transitive)
    -> production lines -> runs in window -> batches & products -> inventory positions
    -> open sales orders due in/after the window -> customers.

    The chain expresses *structural / temporal exposure* derived from recorded
    relations; it is not proof of realized loss. When the seed is an event and no
    window is given, the window is the event interval (for a failure: hull of the
    failure time and the downtimes it is recorded to have caused).
    """
    q = "impact_propagation"
    seed, err = _resolve(g, q, entity)
    if err:
        return err
    max_per_layer = _clamp(max_per_layer, 1, 1000)
    warnings: list[str] = []
    truncated = False
    evs: list[tuple[str, _Evidence]] = []

    ev0 = _Evidence(g)
    ev0.node(seed)
    eq_seeds, line_seeds, hint, notes = _impact_seed(g, seed, ev0)
    warnings += notes
    w = as_window(window, start, end)
    if w is None and (hint[0] or hint[1]):
        w = TimeWindow(hint[0], hint[1])
    if w is None:
        warnings.append("no time window: all runs/orders linked to affected lines are candidates (bounded)")
    layers: list[dict[str, Any]] = []

    def add_layer(name: str, nodes: list[dict[str, Any]], ev: _Evidence, title: str, extra: dict | None = None) -> None:
        nonlocal truncated
        if len(nodes) > max_per_layer:
            truncated = True
            warnings.append(f"layer '{name}' capped at {max_per_layer} of {len(nodes)}")
            nodes = nodes[:max_per_layer]
        eid = f"E{len(evs) + 1}" if ev else None
        if ev:
            evs.append((eid, ev))
        layers.append({"layer": len(layers), "name": name, "count": len(nodes), "nodes": nodes,
                       "evidence_id": eid, "_title": title, **(extra or {})})

    add_layer("source", [_brief(g, seed)] + [_brief(g, n, role="affected_asset") for n in eq_seeds if n != seed]
              + [_brief(g, n, role="affected_line") for n in line_seeds if n != seed], ev0, f"Source {seed}")

    # L1 dependent equipment
    ev1 = _Evidence(g)
    info, t1 = _closure(g, eq_seeds, "downstream", FLOW_RELS, _clamp(max_depth, 1, 25), w, HARD_MAX_NODES, ev1)
    truncated |= t1
    dep_nodes = [_brief(g, n, depth=info[n]["depth"], via=info[n]["via"])
                 for n in sorted(info, key=lambda x: (info[x]["depth"], x))]
    add_layer("dependent_equipment", dep_nodes, ev1, "Dependent equipment (FEEDS / SUPPLIES_UTILITY closure)")

    # L2 lines
    ev2 = _Evidence(g)
    line_via: dict[str, list[str]] = defaultdict(list)
    for l in line_seeds:
        line_via[l].append(seed)
    for eq in sorted(info):
        for l, d in _lines_of(g, eq, w):
            ev2.edge(l, "HAS_EQUIPMENT", eq, d)
            line_via[l].append(eq)
    lines = sorted(line_via)
    add_layer("production_lines", [_brief(g, l, via_equipment=sorted(set(line_via[l]))) for l in lines], ev2,
              "Lines containing affected equipment")

    # L3 runs
    ev3 = _Evidence(g)
    runs: dict[str, tuple[str, dict]] = {}
    for l in lines:
        for u, k, v, d in g.out_edges(l, ["RAN"]):
            if _active(d, w) and _active(g.node(v), w):
                runs[v] = (l, d)
    run_order = sorted(runs, key=lambda r: (g.node(r).get("valid_from") or datetime.min, r))
    if w is None:
        run_order = run_order[::-1]  # most recent first when unbounded
    n_runs = len(run_order)
    run_order = run_order[:max_per_layer]
    for r in run_order:
        ev3.edge(runs[r][0], "RAN", r, runs[r][1])
    add_layer("production_runs", [_brief(g, r, line=runs[r][0]) for r in run_order], ev3,
              "Production runs on affected lines in window", {"total": n_runs})
    if n_runs > max_per_layer:
        truncated = True
        warnings.append(f"layer 'production_runs' capped at {max_per_layer} of {n_runs}")

    # L4 batches + products
    ev4 = _Evidence(g)
    products: dict[str, set[str]] = defaultdict(set)
    batches: list[dict[str, Any]] = []
    for r in run_order[:max_per_layer]:
        for u, k, v, d in g.out_edges(r, ["OF_PRODUCT"]):
            ev4.edge(u, k, v, d)
            products[v].add(r)
        for u, k, v, d in g.out_edges(r, ["PRODUCED"]):
            ev4.edge(u, k, v, d)
            batches.append(_brief(g, v, run=r))
            for uu, kk, vv, dd in g.out_edges(v, ["OF_PRODUCT"]):
                ev4.edge(uu, kk, vv, dd)
                products[vv].add(r)
    add_layer("products", [_brief(g, p, via_runs=sorted(products[p])) for p in sorted(products)], ev4,
              "Products made by affected runs", {"batches": batches[:max_per_layer]})

    # L5 inventory positions
    ev5 = _Evidence(g)
    inv_nodes = []
    for p in sorted(products):
        for u, k, v, d in g.out_edges(p, ["STOCKED_AS"]):
            ev5.edge(u, k, v, d)
            inv_nodes.append(_brief(g, v, product=p, **_inventory_view(g, v, w)))
    add_layer("inventory_positions", inv_nodes, ev5, "Inventory positions of affected products")

    # L6 sales orders
    ev6 = _Evidence(g)
    due_p, ship_p, status_p = (g.role(C_ORDER, r) for r in ("due", "shipped", "status"))
    inactive = {str(s).casefold() for s in (g.role(C_ORDER, "inactive_status_values") or [])}
    horizon_end = (w.end + timedelta(days=order_horizon_days)) if (w and w.end and order_horizon_days is not None) else None
    excluded: Counter[str] = Counter()
    orders: list[tuple[tuple, str, dict]] = []
    for p in sorted(products):
        for u, k, v, d in g.in_edges(p, ["FOR_PRODUCT"]):
            oa = g.node(u)
            status = oa.get(status_p) if status_p else None
            if status is not None and str(status).casefold() in inactive:
                excluded["inactive_status"] += 1
                continue
            due_raw = oa.get(due_p) if due_p else None
            due = to_datetime(due_raw, end_of_day=is_date_only(due_raw))
            ship_raw = oa.get(ship_p) if ship_p else None
            shipped = to_datetime(ship_raw, end_of_day=is_date_only(ship_raw))
            if w and w.start and shipped is not None and shipped < w.start:
                excluded["shipped_before_window"] += 1
                continue
            if w and w.start and due is not None and due < w.start:
                excluded["due_before_window"] += 1
                continue
            if horizon_end and due is not None and due > horizon_end:
                excluded["due_after_horizon"] += 1
                continue
            flags = {"due_unknown": due is None, "shipped": shipped is not None}
            orders.append(((due or datetime.max, u), u, {"product": p, **flags}, (u, k, v, d)))
    orders.sort(key=lambda t: t[0])
    n_orders = len(orders)
    if n_orders > max_per_layer:
        truncated = True
        warnings.append(f"layer 'sales_orders' capped at {max_per_layer} of {n_orders} (earliest due first)")
    orders = orders[:max_per_layer]
    for *_, edge in orders:
        ev6.edge(*edge)
    order_ids = [o for _, o, _, _ in orders]
    add_layer("sales_orders", [_brief(g, o, **x) for _, o, x, _ in orders], ev6,
              "Sales orders for affected products due in/after window", {"excluded": dict(excluded), "total": n_orders})

    # L7 customers
    ev7 = _Evidence(g)
    cust: dict[str, list[str]] = defaultdict(list)
    for o in order_ids[:max_per_layer]:
        for u, k, v, d in g.in_edges(o, ["ORDERED"]):
            ev7.edge(u, k, v, d)
            cust[u].append(o)
    add_layer("customers", [_brief(g, c, orders=sorted(cust[c])) for c in sorted(cust)], ev7,
              "Customers of affected orders")

    evidence = [ev.ref(eid, next(l["_title"] for l in layers if l["evidence_id"] == eid), q) for eid, ev in evs]
    for l in layers:
        l.pop("_title", None)
    chain = [{"layer": l["layer"], "name": l["name"], "count": l["count"], "evidence_id": l["evidence_id"]} for l in layers]
    reach = [l["name"] for l in layers[1:] if l["count"]]
    summary = (f"Impact chain from {seed}: " + ", ".join(f"{l['count']} {l['name']}" for l in layers[1:])
               + (f" (window {iso(w.start)} .. {iso(w.end)})" if w else ""))
    return GraphQueryResult(
        query=q, status="ok" if len(reach) > 1 else "empty", summary=summary,
        data={"seed": seed, "window": w.to_dict() if w else None, "chain": chain, "layers": json_safe(layers),
              "interpretation": ("Structural/temporal exposure derived from recorded relations; "
                                 "not by itself evidence of realized loss. Quantification belongs to impact analytics.")},
        evidence=evidence, truncated=truncated, warnings=warnings,
    )


# ---------------------------------------------------------------------------
# 5. event timeline
# ---------------------------------------------------------------------------


def _structural_scope(g: IndustrialGraph, seed: str, depth: int, max_nodes: int, ev: _Evidence) -> list[str]:
    structural = {r for r, i in g.ontology_relations.items() if i.get("kind") == "structural"}
    scope = {seed: 0}
    frontier = [seed]
    for d in range(1, depth + 1):
        nxt = []
        for n in frontier:
            for u, k, v, data in sorted(g.out_edges(n, structural), key=lambda t: (t[1], t[2])):
                if v not in scope and len(scope) < max_nodes:
                    scope[v] = d
                    nxt.append(v)
                    ev.edge(u, k, v, data)
        frontier = nxt
    return list(scope)


def event_timeline(
    g: IndustrialGraph,
    entity: str,
    *,
    window: WindowLike = None,
    start: Any = None,
    end: Any = None,
    anomalies: list[dict[str, Any]] | None = None,
    structural_depth: int = 3,
    event_hops: int = 3,
    include_derived_links: bool = True,
    include_documents: bool = True,
    max_events: int = 300,
) -> GraphQueryResult:
    """Chronological events around an entity (and its structural sub-assets).

    Events are nodes of ontology classes with ``event: true`` (downtimes, failures,
    work orders, runs, batches, inspections, orders, ...), reached from the entity's
    structural scope through event relations (chained up to ``event_hops``).
    ``anomalies`` (from the analytics layer) are merged when they reference an entity
    in scope (``node_id`` / ``sensor_id`` / ``equipment_id``) or reference none.
    Documents mentioning in-scope entities are listed separately (untrusted, undated).
    """
    q = "event_timeline"
    seed, err = _resolve(g, q, entity)
    if err:
        return err
    w = as_window(window, start, end)
    max_events = _clamp(max_events, 1, 5000)
    ev = _Evidence(g)
    ev.node(seed)
    scope = _structural_scope(g, seed, _clamp(structural_depth, 0, 5), 500, ev)
    scope_set = set(scope)
    events: dict[str, int] = {}
    links: dict[str, list[dict[str, Any]]] = defaultdict(list)
    frontier = scope
    capped = False
    for hop in range(1, _clamp(event_hops, 1, 5) + 1):
        nxt = []
        for n in frontier:
            for u, k, v, d, other in _edges_both(g, n, None, "both"):
                if d.get("derived"):
                    continue  # derived links annotate, they do not expand scope
                oa = g.node(other)
                if not g.is_event_class(oa.get("cls", "")) or other in scope_set:
                    continue
                if not _active(d, w) or not _active(oa, w):
                    continue
                if other not in events:
                    if len(events) >= max_events * 3:
                        capped = True
                        continue
                    events[other] = hop
                    nxt.append(other)
                ev.edge(u, k, v, d)
                if len(links[other]) < 10:
                    links[other].append({"rel": k, "node_id": n, "direction": "in" if v == other else "out"})
        frontier = nxt
        if not frontier:
            break

    entries: list[dict[str, Any]] = []
    undated: list[dict[str, Any]] = []
    for n in events:
        a = g.node(n)
        e = _brief(g, n, kind=a.get("cls"), hop=events[n], links=links[n])
        e["ts"] = iso(a.get("valid_from"))
        e["end_ts"] = iso(a.get("valid_to")) if a.get("valid_to") != a.get("valid_from") else None
        if include_derived_links:
            during = []
            for u, k, v, d in itertools.chain(g.out_edges(n), g.in_edges(n)):
                if d.get("derived") and (u in events or v in events or u in scope_set or v in scope_set):
                    during.append({"src": u, "rel": k, "dst": v, "rule": d.get("rule")})
                    ev.edge(u, k, v, d)
            if during:
                e["derived_links"] = during[:10]
        (entries if a.get("valid_from") is not None else undated).append(e)

    anomaly_entries = []
    for i, an in enumerate(anomalies or []):
        ts = to_datetime(an.get("ts"))
        if ts is None:
            continue
        if w and not w.overlaps(ts, to_datetime(an.get("end_ts")) or ts):
            continue
        ref = an.get("node_id")
        if not ref:
            for cls, key in ((C_SENSOR, "sensor_id"), (C_EQUIPMENT, "equipment_id")):
                if an.get(key) is not None:
                    ref = f"{cls}:{an[key]}"
                    break
        if ref and ref not in scope_set and ref not in events:
            continue
        anomaly_entries.append({**json_safe(an), "kind": "Anomaly", "ts": iso(ts), "node_id": ref,
                                "unscoped": ref is None, "source": "caller"})

    def sort_key(e: dict[str, Any]) -> tuple:
        return (to_datetime(e["ts"]) or datetime.max, _class_rank(g, e.get("kind", "")), e.get("node_id") or "")

    timeline = sorted(entries + anomaly_entries, key=sort_key)
    truncated = capped or len(timeline) > max_events
    timeline = timeline[:max_events]

    docs = []
    if include_documents:
        targets = scope_set | set(events)
        seen_chunks: dict[str, dict[str, Any]] = {}
        for t in sorted(targets):
            for u, k, v, d in g.in_edges(t, ["MENTIONS"]):
                ev.edge(u, k, v, d)
                entry = seen_chunks.setdefault(u, {**_brief(g, u), "mentions": [], "untrusted": True})
                entry["mentions"].append(t)
        docs = list(seen_chunks.values())[:50]

    return GraphQueryResult(
        query=q, status="ok" if (timeline or docs) else "empty",
        summary=f"{len(timeline)} dated event(s) for {seed}" + (f" in window {iso(w.start)} .. {iso(w.end)}" if w else ""),
        data={"seed": seed, "scope": scope[:200], "window": w.to_dict() if w else None, "events": timeline,
              "undated": undated[:100], "documents": docs},
        evidence=[ev.ref("E1", f"Event timeline of {g.node(seed).get('label')}", q)],
        truncated=truncated,
        warnings=["event collection capped"] if capped else [],
    )


# ---------------------------------------------------------------------------
# 6. production genealogy
# ---------------------------------------------------------------------------


def production_genealogy(
    g: IndustrialGraph,
    entity: str,
    *,
    window: WindowLike = None,
    max_batches: int = 50,
    max_orders: int = 50,
    max_siblings: int = 20,
) -> GraphQueryResult:
    """Batch <-> run <-> line <-> operator <-> material lot <-> inspections/defects,
    plus sales orders for the same product (product-level link only: the canonical
    model has no batch-to-order allocation, so orders are *candidates*)."""
    q = "production_genealogy"
    seed, err = _resolve(g, q, entity)
    if err:
        return err
    w = as_window(window)
    ev = _Evidence(g)
    ev.node(seed)
    cls = g.node(seed).get("cls")
    warnings: list[str] = []

    def outs(n: str, rels: list[str]) -> list[tuple[str, str, str, dict]]:
        return sorted(g.out_edges(n, rels), key=lambda t: (t[1], t[2]))

    def ins(n: str, rels: list[str]) -> list[tuple[str, str, str, dict]]:
        return sorted(g.in_edges(n, rels), key=lambda t: (t[1], t[0]))

    def take(edges: list[tuple[str, str, str, dict]], end: Literal["src", "dst"]) -> list[str]:
        """Record edges as evidence and return the requested endpoint of each."""
        picked = []
        for u, k, v, d in edges:
            ev.edge(u, k, v, d)
            picked.append(u if end == "src" else v)
        return picked

    batches: list[str] = []
    if cls == C_BATCH:
        batches = [seed]
    elif cls == C_RUN:
        for u, k, v, d in outs(seed, ["PRODUCED"]):
            ev.edge(u, k, v, d)
            batches.append(v)
    elif cls == C_LOT:
        for u, k, v, d in ins(seed, ["USES_MATERIAL_LOT"]):
            ev.edge(u, k, v, d)
            batches.append(u)
    elif cls == C_INSPECTION:
        for u, k, v, d in ins(seed, ["INSPECTED_BY"]):
            ev.edge(u, k, v, d)
            batches.append(u)
    elif cls == C_DEFECT:
        for u, k, v, d in ins(seed, ["HAS_DEFECT"]):
            ev.edge(u, k, v, d)
            for uu, kk, vv, dd in ins(u, ["INSPECTED_BY"]):
                ev.edge(uu, kk, vv, dd)
                batches.append(uu)
    elif cls in (C_PRODUCT, C_LINE):
        rel = "OF_PRODUCT" if cls == C_PRODUCT else "PRODUCED_ON"
        cands = [(u, d) for u, k, v, d in ins(seed, [rel]) if g.node(u).get("cls") == C_BATCH
                 and _active(d, w) and _active(g.node(u), w)]
        cands.sort(key=lambda t: (g.node(t[0]).get("valid_from") or datetime.min, t[0]), reverse=True)
        for u, d in cands:
            ev.edge(u, rel, seed, d)
            batches.append(u)
    else:
        return GraphQueryResult(query=q, status="error", summary=f"genealogy is not defined for class {cls}",
                                data={"seed": seed})
    batches = list(dict.fromkeys(batches))
    truncated = len(batches) > max_batches
    batches = batches[:_clamp(max_batches, 1, 500)]

    out_batches = []
    products: set[str] = set()
    earliest: datetime | None = None
    for b in batches:
        ba = g.node(b)
        if ba.get("valid_from") and (earliest is None or ba["valid_from"] < earliest):
            earliest = ba["valid_from"]
        entry = _brief(g, b)
        runs = take(ins(b, ["PRODUCED"]), "src")
        lines = set()
        operators = set()
        during = []
        for r in runs:
            for u, k, v, d in ins(r, ["RAN"]):
                ev.edge(u, k, v, d)
                lines.add(u)
            for u, k, v, d in outs(r, ["OPERATED_BY"]):
                ev.edge(u, k, v, d)
                operators.add(v)
            for u, k, v, d in ins(r, ["DURING"]):
                ev.edge(u, k, v, d)
                during.append(_brief(g, u, rule=d.get("rule"), run=r))
        for u, k, v, d in outs(b, ["PRODUCED_ON"]):
            ev.edge(u, k, v, d)
            lines.add(v)
        prods = take(outs(b, ["OF_PRODUCT"]), "dst")
        products.update(prods)
        lots = take(outs(b, ["USES_MATERIAL_LOT"]), "dst")
        inspections = []
        for u, k, v, d in outs(b, ["INSPECTED_BY"]):
            ev.edge(u, k, v, d)
            defects = []
            for uu, kk, vv, dd in outs(v, ["HAS_DEFECT"]):
                ev.edge(uu, kk, vv, dd)
                defects.append(_brief(g, vv))
            inspections.append(_brief(g, v, defects=defects))
        siblings = []
        for lot in lots:
            for u, k, v, d in ins(lot, ["USES_MATERIAL_LOT"]):
                if u != b and len(siblings) < max_siblings:
                    ev.edge(u, k, v, d)
                    siblings.append({"batch": u, "material_lot": lot})
        entry.update({
            "runs": [_brief(g, r) for r in runs], "lines": [_brief(g, l) for l in sorted(lines)],
            "operators": [_brief(g, o) for o in sorted(operators)], "products": [_brief(g, p) for p in prods],
            "material_lots": [_brief(g, l) for l in lots], "inspections": inspections,
            "events_during_runs": during, "sibling_batches_same_material_lot": siblings,
        })
        out_batches.append(entry)

    due_p, ship_p = g.role(C_ORDER, "due"), g.role(C_ORDER, "shipped")
    orders: list[tuple[tuple, str]] = []
    for p in sorted(products):
        for u, k, v, d in ins(p, ["FOR_PRODUCT"]):
            oa = g.node(u)
            ship_raw = oa.get(ship_p) if ship_p else None
            shipped = to_datetime(ship_raw, end_of_day=is_date_only(ship_raw))
            if earliest and shipped is not None and shipped < earliest:
                continue  # shipped before these batches existed
            due_raw = oa.get(due_p) if due_p else None
            due = to_datetime(due_raw, end_of_day=is_date_only(due_raw))
            orders.append(((due or datetime.max, u), u, (u, k, v, d)))
    orders.sort(key=lambda t: t[0])
    if len(orders) > max_orders:
        truncated = True
        warnings.append(f"orders capped at {max_orders} of {len(orders)}")
    orders = orders[:max_orders]
    for _, _, edge in orders:
        ev.edge(*edge)
    order_ids = [o for _, o, _ in orders]
    customers: dict[str, list[str]] = defaultdict(list)
    for o in order_ids:
        for u, k, v, d in ins(o, ["ORDERED"]):
            ev.edge(u, k, v, d)
            customers[u].append(o)
    return GraphQueryResult(
        query=q, status="ok" if out_batches else "empty",
        summary=f"Genealogy of {seed}: {len(out_batches)} batch(es), {len(order_ids)} candidate order(s)",
        data={"seed": seed, "batches": out_batches,
              "candidate_orders": [_brief(g, o) for o in order_ids],
              "customers": [_brief(g, c, orders=v) for c, v in sorted(customers.items())],
              "order_link_basis": "same product (no batch-to-order allocation records); not shipped before the batch"},
        evidence=[ev.ref("E1", f"Production genealogy of {g.node(seed).get('label')}", q)],
        truncated=truncated, warnings=warnings,
    )


# ---------------------------------------------------------------------------
# 7. cross-department relationship summary
# ---------------------------------------------------------------------------


def cross_department_summary(
    g: IndustrialGraph,
    entity: str,
    *,
    hops: int = 2,
    window: WindowLike = None,
    max_nodes: int = 500,
) -> GraphQueryResult:
    """How an entity connects production, maintenance, quality, supply chain, sales
    and documentation: entity counts per department and cross-department links."""
    q = "cross_department_summary"
    nb = neighborhood(g, entity, hops=hops, window=window, max_nodes=max_nodes, max_neighbors_per_node=200)
    if nb.status in ("not_found", "ambiguous"):
        return nb.model_copy(update={"query": q})
    seed = nb.data["seed"]
    dept_of = lambda n: g.class_info(g.node(n).get("cls", "")).get("department", "other")  # noqa: E731
    by_dept: dict[str, dict[str, Any]] = {}
    for n in nb.data["nodes"]:
        d = dept_of(n["node_id"])
        e = by_dept.setdefault(d, {"department": d, "count": 0, "classes": Counter(), "examples": []})
        e["count"] += 1
        e["classes"][n["cls"]] += 1
        if len(e["examples"]) < 5:
            e["examples"].append({"node_id": n["node_id"], "label": n["label"], "hop": n["hop"]})
    links: Counter[tuple[str, str, str]] = Counter()
    for e in nb.data["edges"]:
        ds, dd = dept_of(e["src"]), dept_of(e["dst"])
        if ds != dd:
            links[(ds, e["rel"], dd)] += 1
    depts = sorted(by_dept.values(), key=lambda x: (-x["count"], x["department"]))
    for d in depts:
        d["classes"] = dict(sorted(d["classes"].items()))
    return GraphQueryResult(
        query=q, status="ok" if len(depts) > 1 else "empty",
        summary=f"{seed} connects {len(depts)} department(s) via {sum(links.values())} cross-department relation(s)",
        data={"seed": seed, "hops": nb.data["hops"], "departments": depts,
              "cross_links": [{"from": a, "rel": r, "to": b, "count": c}
                              for (a, r, b), c in sorted(links.items(), key=lambda t: (-t[1], t[0]))]},
        evidence=[nb.evidence[0].model_copy(update={"title": f"Cross-department relations of {g.node(seed).get('label')}",
                                                    "tool": q})],
        truncated=nb.truncated, warnings=nb.warnings,
    )


__all__ = [
    "GraphQueryResult", "as_window", "neighborhood", "find_paths", "dependency_closure",
    "impact_propagation", "event_timeline", "production_genealogy", "cross_department_summary",
]
