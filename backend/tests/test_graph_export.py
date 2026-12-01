"""React Flow export: shape, deterministic layouts, process-order flow view, size caps."""
from __future__ import annotations

import json

import pytest

from nexus.graph import export as X
from nexus.graph import queries as Q
from nexus.graph.builder import build_graph
from nexus.graph.store import IndustrialGraph
from tests.test_graph_fixture_data import make_plant_db, plant_mentions


@pytest.fixture(scope="module")
def graph() -> IndustrialGraph:
    return build_graph(make_plant_db(), plant_mentions())


def _check_shape(view):
    json.dumps(view)  # JSON-serializable
    ids = {n["id"] for n in view["nodes"]}
    for n in view["nodes"]:
        assert set(n) >= {"id", "type", "position", "data"}
        assert {"x", "y"} == set(n["position"])
        assert n["data"]["cls"] and "label" in n["data"]
    for e in view["edges"]:
        assert e["source"] in ids and e["target"] in ids
        assert e["label"] == e["data"]["rel"]
    assert len({e["id"] for e in view["edges"]}) == len(view["edges"])


def test_asset_flow_view_process_order(graph):
    v = X.asset_flow_view(graph, "LN-A")
    _check_shape(v)
    pos = {n["id"]: n["position"] for n in v["nodes"]}
    chain = ["Equipment:CMP-01", "Equipment:BLW-01", "Equipment:FIL-01", "Equipment:CAP-01", "Equipment:LBL-01"]
    xs = [pos[c]["x"] for c in chain]
    assert xs == sorted(xs) and len(set(xs)) == len(xs)  # strictly increasing along material flow
    ext = {n["id"]: n["data"]["external"] for n in v["nodes"]}
    assert ext["Equipment:CAN-01"] is True and ext["Equipment:FIL-01"] is False
    lanes = {n["id"]: n["data"]["lane"] for n in v["nodes"]}
    assert lanes["Equipment:CAN-01"] == "ProductionLine:LN-B"
    assert pos["Equipment:CAN-01"]["y"] > max(pos[c]["y"] for c in chain)  # separate lane
    assert {e["label"] for e in v["edges"]} == {"FEEDS", "SUPPLIES_UTILITY"}


def test_asset_flow_view_is_deterministic(graph):
    assert X.asset_flow_view(graph, "PLT1") == X.asset_flow_view(graph, "PLT1")
    assert X.asset_flow_view(graph, None)["meta"]["node_count"] == 7


def test_asset_flow_view_unknown_scope(graph):
    v = X.asset_flow_view(graph, "nope")
    assert v["nodes"] == [] and v["meta"]["status"] == "not_found"


def test_flow_layout_breaks_cycles(graph):
    g = IndustrialGraph(meta={"ontology": graph.meta["ontology"]})
    for i in ("A", "B", "C"):
        g.upsert_node("Equipment", i)
    g.upsert_edge("Equipment:A", "FEEDS", "Equipment:B", record_ids=["1"])
    g.upsert_edge("Equipment:B", "FEEDS", "Equipment:C", record_ids=["2"])
    g.upsert_edge("Equipment:C", "FEEDS", "Equipment:A", record_ids=["3"])
    v = X.asset_flow_view(g)
    assert len(v["nodes"]) == 3 and len({n["position"]["x"] for n in v["nodes"]}) == 3


def test_neighborhood_view_and_caps(graph):
    v = X.neighborhood_view(graph, "FIL-01", hops=2)
    _check_shape(v)
    seeds = [n for n in v["nodes"] if n["data"]["seed"]]
    assert [s["id"] for s in seeds] == ["Equipment:FIL-01"] and seeds[0]["position"]["x"] == 0
    capped = X.neighborhood_view(graph, "LN-A", hops=3, max_nodes=6, max_edges=4)
    assert len(capped["nodes"]) <= 6 and len(capped["edges"]) <= 4 and capped["truncated"]
    _check_shape(capped)


def test_result_to_ui_hierarchy(graph):
    res = Q.impact_propagation(graph, "F1")
    v = X.result_to_ui(graph, res, layout="hierarchy")
    _check_shape(v)
    x = {n["id"]: n["position"]["x"] for n in v["nodes"]}
    assert x["Equipment:CMP-01"] < x["ProductionRun:R1"] < x["Customer:C1"]  # ontology layout ranks
    assert len(v["edges"]) == len(res.all_edges())


def test_subgraph_to_ui_trims_far_nodes_first(graph):
    nodes = ["Equipment:CMP-01", "Equipment:BLW-01", "Equipment:FIL-01", "Equipment:CAP-01", "Equipment:LBL-01"]
    v = X.subgraph_to_ui(graph, nodes, seeds=["Equipment:CMP-01"], max_nodes=3)
    assert {n["id"] for n in v["nodes"]} == {"Equipment:CMP-01", "Equipment:BLW-01", "Equipment:FIL-01"}
    assert v["truncated"]
