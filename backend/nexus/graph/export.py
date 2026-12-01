"""UI export of graph views as React Flow-ready JSON.

Output shape (colors are left to the frontend; ``data.cls`` / ``data.department``
are the styling hooks)::

    {"nodes": [{"id", "type": "entity", "position": {"x", "y"},
                "data": {"label", "cls", "entity_id", "department", "isa95", "props",
                         "record_ids", "seed", "rank"}}],
     "edges": [{"id", "source", "target", "label", "data": {"rel", "valid_from", "valid_to",
                "derived", "verified", "record_ids"}}],
     "layout": "...", "truncated": bool, "meta": {...}}

Layouts are deterministic (same graph + same request => identical coordinates):
* ``flow``      asset-flow view: longest-path layering over FEEDS / SUPPLIES_UTILITY
                (process order), one horizontal lane per production line;
* ``layered``   columns by hop distance from the seed(s);
* ``hierarchy`` columns by ontology ``layout_rank`` (enterprise -> ... -> customer).
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any, Iterable, Literal

import networkx as nx

from .queries import FLOW_RELS, GraphQueryResult, _active, as_window, neighborhood
from .store import IndustrialGraph, json_safe

X_GAP = 260
Y_GAP = 110
LANE_GAP = 80
UI_MAX_NODES = 300
UI_MAX_EDGES = 800
MAX_UI_PROPS = 8


def _ui_node(g: IndustrialGraph, nid: str, x: float, y: float, *, seed: bool = False, rank: int | None = None,
             extra: dict[str, Any] | None = None) -> dict[str, Any]:
    a = g.node(nid)
    cls = a.get("cls", "")
    info = g.class_info(cls)
    props_keys = list(info.get("display_props") or [])[:MAX_UI_PROPS]
    return {
        "id": nid,
        "type": "entity",
        "position": {"x": float(x), "y": float(y)},
        "data": {
            "label": a.get("label"), "cls": cls, "entity_id": a.get("id"),
            "department": info.get("department"), "isa95": info.get("isa95"),
            "props": {k: json_safe(a.get(k)) for k in props_keys if a.get(k) is not None},
            "record_ids": list(a.get("record_ids", []))[:10], "seed": seed, "rank": rank,
            "valid_from": json_safe(a.get("valid_from")), "valid_to": json_safe(a.get("valid_to")),
            **(extra or {}),
        },
    }


def _ui_edge(g: IndustrialGraph, src: str, rel: str, dst: str, data: dict | None = None) -> dict[str, Any]:
    e = g.edge_dict(src, rel, dst, data)
    return {
        "id": f"{src}|{rel}|{dst}", "source": src, "target": dst, "label": rel,
        "data": {"rel": rel, "valid_from": e["valid_from"], "valid_to": e["valid_to"], "derived": e["derived"],
                 "verified": e["verified"], "record_ids": e["record_ids"][:10], "rule": e.get("rule")},
    }


def _select_edges(g: IndustrialGraph, nodes: set[str], rels: set[str] | None, window, max_edges: int,
                  edge_keys: Iterable[tuple[str, str, str]] | None = None) -> tuple[list[tuple[str, str, str, dict]], bool]:
    out = []
    if edge_keys is not None:
        for u, k, v in edge_keys:
            if u in nodes and v in nodes and g.g.has_edge(u, v, key=k):
                out.append((u, k, v, g.g.edges[u, v, k]))
    else:
        for u in sorted(nodes):
            for _, k, v, d in g.out_edges(u):
                if v in nodes and (rels is None or k in rels) and _active(d, window):
                    out.append((u, k, v, d))
    out.sort(key=lambda t: (t[0], t[1], t[2]))
    return out[:max_edges], len(out) > max_edges


# ---------------------------------------------------------------------------
# generic subgraph export
# ---------------------------------------------------------------------------


def subgraph_to_ui(
    g: IndustrialGraph,
    node_ids: Iterable[str],
    *,
    seeds: Iterable[str] = (),
    edges: Iterable[tuple[str, str, str]] | None = None,
    rels: Iterable[str] | None = None,
    window: Any = None,
    layout: Literal["layered", "hierarchy", "none"] = "layered",
    max_nodes: int = UI_MAX_NODES,
    max_edges: int = UI_MAX_EDGES,
) -> dict[str, Any]:
    """Export an explicit node set (and optionally an explicit edge list) for React Flow.

    When the node set exceeds ``max_nodes`` the nodes nearest to the seeds are kept.
    """
    seeds = [s for s in seeds if s in g]
    wanted = [n for n in dict.fromkeys(node_ids) if n in g]
    w = as_window(window)
    # hop distance from seeds (undirected) for trimming and the layered layout
    dist: dict[str, int] = {}
    if seeds:
        sub = g.g.subgraph(wanted).to_undirected(as_view=True)
        for s in seeds:
            if s in sub:
                for n, d in nx.single_source_shortest_path_length(sub, s).items():
                    dist[n] = min(d, dist.get(n, d))
    far = (max(dist.values()) + 1) if dist else 0
    ordered = sorted(wanted, key=lambda n: (dist.get(n, far), n))
    truncated = len(ordered) > max_nodes
    kept = ordered[:max_nodes]
    keep_set = set(kept)
    sel, e_trunc = _select_edges(g, keep_set, set(rels) if rels else None, w, max_edges, edges)

    if layout == "hierarchy":
        col = {n: int(g.class_info(g.node(n).get("cls", "")).get("layout_rank", 99)) for n in kept}
    elif layout == "layered":
        col = {n: dist.get(n, far) for n in kept}
    else:
        col = {n: 0 for n in kept}
    by_col: dict[int, list[str]] = defaultdict(list)
    for n in kept:
        by_col[col[n]].append(n)
    ranks = sorted(by_col)
    nodes_out = []
    seed_set = set(seeds)
    for ci, c in enumerate(ranks):
        members = sorted(by_col[c], key=lambda n: (g.node(n).get("cls", ""), str(g.node(n).get("label")), n))
        for i, n in enumerate(members):
            x, y = (ci * X_GAP, i * Y_GAP) if layout != "none" else (0, 0)
            nodes_out.append(_ui_node(g, n, x, y, seed=n in seed_set, rank=c))
    return {
        "nodes": nodes_out,
        "edges": [_ui_edge(g, u, k, v, d) for u, k, v, d in sel],
        "layout": layout,
        "truncated": truncated or e_trunc,
        "meta": {"node_count": len(nodes_out), "edge_count": len(sel), "requested_nodes": len(wanted),
                 "warehouse_version": g.warehouse_version, "seeds": seeds},
    }


def result_to_ui(g: IndustrialGraph, result: GraphQueryResult, *, layout: Literal["layered", "hierarchy", "none"] = "layered",
                 max_nodes: int = UI_MAX_NODES, max_edges: int = UI_MAX_EDGES) -> dict[str, Any]:
    """Render the evidence subgraph of any graph query result."""
    edges = result.all_edges()
    nodes: dict[str, None] = {}
    seed = result.data.get("seed")
    if seed:
        nodes[seed] = None
    for e in edges:
        nodes.setdefault(e["src"])
        nodes.setdefault(e["dst"])
    return subgraph_to_ui(g, list(nodes), seeds=[seed] if seed else [], layout=layout,
                          edges=[(e["src"], e["rel"], e["dst"]) for e in edges],
                          max_nodes=max_nodes, max_edges=max_edges)


def neighborhood_view(g: IndustrialGraph, entity: str, *, hops: int = 2, rels: Iterable[str] | None = None,
                      classes: Iterable[str] | None = None, window: Any = None,
                      layout: Literal["layered", "hierarchy", "none"] = "layered",
                      max_nodes: int = 150, max_edges: int = 400) -> dict[str, Any]:
    """Explorer view: k-hop neighborhood around an entity (bounded)."""
    nb = neighborhood(g, entity, hops=hops, rels=rels, classes=classes, window=window, max_nodes=max_nodes)
    if nb.status in ("not_found", "ambiguous"):
        return {"nodes": [], "edges": [], "layout": layout, "truncated": False,
                "meta": {"status": nb.status, "summary": nb.summary, "candidates": nb.data.get("candidates", [])}}
    out = result_to_ui(g, nb, layout=layout, max_nodes=max_nodes, max_edges=max_edges)
    out["truncated"] = out["truncated"] or nb.truncated
    out["meta"]["status"] = nb.status
    return out


# ---------------------------------------------------------------------------
# asset-flow view
# ---------------------------------------------------------------------------


def _seq(g: IndustrialGraph, n: str) -> float:
    """Process-sequence value of an equipment node (ontology role), +inf if unknown."""
    role = g.role("Equipment", "sequence")
    v = g.node(n).get(role) if role else None
    return float(v) if isinstance(v, (int, float)) and v == v else float("inf")


def _flow_ranks(g: IndustrialGraph, nodes: list[str], edges: list[tuple[str, str, str, dict]]) -> dict[str, int]:
    """Longest-path layering (process order). Cycles are broken deterministically by
    removing, per detected cycle, the edge whose source has the highest (process step, id).
    Nodes without flow edges are ranked by their process step among isolated nodes."""

    def seq(n: str) -> float:
        return _seq(g, n)

    order = sorted(nodes, key=lambda n: (seq(n), n))
    D = nx.DiGraph()
    D.add_nodes_from(order)
    for u, _, v, _ in edges:
        if u != v:
            D.add_edge(u, v)
    # break cycles: remove edges closing a cycle, in deterministic order
    while True:
        try:
            cyc = nx.find_cycle(D)
        except nx.NetworkXNoCycle:
            break
        u, v = max(cyc, key=lambda e: (seq(e[0]), e[0], e[1]))[:2]
        D.remove_edge(u, v)
    rank: dict[str, int] = {}
    for n in nx.lexicographical_topological_sort(D, key=lambda n: (seq(n), n)):
        preds = list(D.predecessors(n))
        rank[n] = max((rank[p] + 1 for p in preds), default=0)
    isolated = [n for n in order if D.degree(n) == 0]
    if isolated:
        steps = sorted({seq(n) for n in isolated})
        offset = {s: i for i, s in enumerate(steps)}
        for n in isolated:
            rank[n] = offset[seq(n)] if seq(n) != float("inf") else len(steps)
    return rank


def asset_flow_view(
    g: IndustrialGraph,
    scope: str | None = None,
    *,
    rels: Iterable[str] = FLOW_RELS,
    include_external: bool = True,
    window: Any = None,
    max_nodes: int = UI_MAX_NODES,
) -> dict[str, Any]:
    """Process-order layout of equipment and their flow dependencies.

    ``scope`` may be a line, a site, an enterprise (equipment under it) or None (all
    equipment). With ``include_external`` the direct flow neighbors outside the scope
    (e.g. a shared utility on another line) are included and marked ``external``.
    """
    w = as_window(window)
    rels = tuple(rels)
    seeds: list[str] = []
    if scope is None:
        equipment = g.nodes_by_class("Equipment")
    else:
        res = g.resolve(scope)
        if res.status != "resolved":
            return {"nodes": [], "edges": [], "layout": "flow", "truncated": False,
                    "meta": {"status": res.status, "candidates": [c.to_dict() for c in res.candidates[:10]]}}
        root = res.node_id
        seeds = [root]
        structural = {r for r, i in g.ontology_relations.items() if i.get("kind") == "structural"}
        under = {root}
        frontier = [root]
        while frontier:
            nxt = []
            for n in frontier:
                for _, _, v, d in g.out_edges(n, structural):
                    if v not in under and _active(d, w):
                        under.add(v)
                        nxt.append(v)
            frontier = nxt
        equipment = sorted(n for n in under if g.node(n).get("cls") == "Equipment")
    eq_set = set(equipment)
    external: set[str] = set()
    if include_external:
        for n in equipment:
            for u, _, v, d in list(g.out_edges(n, rels)) + list(g.in_edges(n, rels)):
                other = v if u == n else u
                if other not in eq_set and _active(d, w):
                    external.add(other)
    all_nodes = sorted(eq_set | external)
    truncated = len(all_nodes) > max_nodes
    if truncated:
        all_nodes = sorted(equipment)[:max_nodes]
        external &= set(all_nodes)
    node_set = set(all_nodes)
    flow_edges, e_trunc = _select_edges(g, node_set, set(rels), w, UI_MAX_EDGES)
    rank = _flow_ranks(g, all_nodes, flow_edges)

    def line_of(n: str) -> str:
        ls = sorted(u for u, *_ in g.in_edges(n, ["HAS_EQUIPMENT"]))
        return ls[0] if ls else "~unassigned"

    lanes = sorted({line_of(n) for n in all_nodes})
    lane_y = 0.0
    nodes_out = []
    for lane in lanes:
        members = [n for n in all_nodes if line_of(n) == lane]
        by_rank: dict[int, list[str]] = defaultdict(list)
        for n in members:
            by_rank[rank[n]].append(n)
        height = max((len(v) for v in by_rank.values()), default=1)
        for r_, ns in sorted(by_rank.items()):
            for i, n in enumerate(sorted(ns, key=lambda x: (_seq(g, x), x))):
                nodes_out.append(_ui_node(g, n, r_ * X_GAP, lane_y + i * Y_GAP, seed=False, rank=r_,
                                          extra={"lane": lane if lane != "~unassigned" else None,
                                                 "external": n in external}))
        lane_y += height * Y_GAP + LANE_GAP
    return {
        "nodes": nodes_out,
        "edges": [_ui_edge(g, u, k, v, d) for u, k, v, d in flow_edges],
        "layout": "flow",
        "truncated": truncated or e_trunc,
        "meta": {"scope": seeds[0] if seeds else None, "lanes": [l for l in lanes if l != "~unassigned"],
                 "node_count": len(nodes_out), "edge_count": len(flow_edges), "external": sorted(external),
                 "warehouse_version": g.warehouse_version, "status": "ok" if nodes_out else "empty"},
    }


__all__ = ["subgraph_to_ui", "result_to_ui", "neighborhood_view", "asset_flow_view"]
