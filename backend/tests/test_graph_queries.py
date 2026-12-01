"""Graph queries: neighborhood, paths, dependency closure, impact propagation, timeline,
genealogy, cross-department summary — correctness, provenance, temporal filtering, bounds."""
from __future__ import annotations

from datetime import datetime

import pytest

from nexus.core.evidence import EvidenceKind
from nexus.graph import queries as Q
from nexus.graph.builder import build_graph
from nexus.graph.store import IndustrialGraph, TimeWindow
from tests.test_graph_fixture_data import make_plant_db, plant_mentions


@pytest.fixture(scope="module")
def graph() -> IndustrialGraph:
    return build_graph(make_plant_db(), plant_mentions(), warehouse_version="vq")


def _ids(nodes):
    return [n["node_id"] for n in nodes]


def _assert_evidence(res: Q.GraphQueryResult):
    assert res.evidence, res.summary
    for ev in res.evidence:
        assert ev.kind == EvidenceKind.graph
        assert ev.warehouse_version == "vq"
        for e in ev.graph_edges:
            assert {"src", "rel", "dst", "valid_from", "valid_to", "record_ids"} <= set(e)
            assert e["record_ids"] or e.get("provenance")
        assert ev.record_ids
        assert all(loc.source_file or loc.page for loc in ev.locators)


# ------------------------------------------------------------------ neighborhood
def test_neighborhood_hops_and_filters(graph):
    r = Q.neighborhood(graph, "CMP-01", hops=1)
    ids = set(_ids(r.data["nodes"]))
    assert {"Equipment:BLW-01", "Equipment:CAN-01", "Failure:F1", "DowntimeEvent:D1", "Component:CMP-01-VLV",
            "Sensor:CMP-01-T", "ProductionLine:LN-A", "DocumentChunk:CH1"} <= ids
    _assert_evidence(r)
    r2 = Q.neighborhood(graph, "CMP-01", hops=3, rels=["FEEDS", "SUPPLIES_UTILITY"], direction="out")
    assert set(_ids(r2.data["nodes"])) == {"Equipment:CMP-01", "Equipment:BLW-01", "Equipment:CAN-01",
                                           "Equipment:FIL-01", "Equipment:CAP-01"}
    r3 = Q.neighborhood(graph, "CMP-01", hops=2, classes=["Equipment"])
    assert all(n["cls"] == "Equipment" for n in r3.data["nodes"])


def test_neighborhood_time_window(graph):
    r = Q.neighborhood(graph, "LN-A", hops=1, rels=["RAN"], window=("2026-03-12", "2026-03-12"))
    assert set(_ids(r.data["nodes"])) == {"ProductionLine:LN-A", "ProductionRun:R4"}
    for e in r.data["edges"]:
        assert e["valid_from"] >= "2026-03-12"


def test_neighborhood_bounds(graph):
    r = Q.neighborhood(graph, "CMP-01", hops=4, max_nodes=5)
    assert len(r.data["nodes"]) == 5 and r.truncated
    r2 = Q.neighborhood(graph, "LN-A", hops=1, max_neighbors_per_node=2)
    assert len(r2.data["nodes"]) == 3 and r2.truncated
    r3 = Q.neighborhood(graph, "CMP-01", hops=99)
    assert r3.data["hops"] == Q.MAX_HOPS


def test_unknown_and_ambiguous_entities(graph):
    r = Q.neighborhood(graph, "no such thing")
    assert r.status == "not_found" and not r.evidence
    tr = r.to_tool_result()
    assert tr.status == "insufficient"


# ------------------------------------------------------------------ paths
def test_find_paths(graph):
    r = Q.find_paths(graph, "Customer:C2", "CMP-01", max_hops=6, max_paths=3)
    assert r.status == "ok"
    p = r.data["paths"][0]
    assert p["nodes"][0]["node_id"] == "Customer:C2" and p["nodes"][-1]["node_id"] == "Equipment:CMP-01"
    assert p["length"] == len(p["hops"]) <= 6
    assert all(h["direction"] in ("forward", "backward") for h in p["hops"])
    lengths = [x["length"] for x in r.data["paths"]]
    assert lengths == sorted(lengths) and len(lengths) <= 3
    _assert_evidence(r)
    assert Q.find_paths(graph, "Customer:C2", "CMP-01", max_hops=3).status == "empty"


def test_find_paths_relation_filter(graph):
    r = Q.find_paths(graph, "CMP-01", "LBL-01", rels=["FEEDS", "SUPPLIES_UTILITY"])
    assert [h["rel"] for h in r.data["paths"][0]["hops"]] == ["SUPPLIES_UTILITY", "FEEDS", "FEEDS", "FEEDS"]


# ------------------------------------------------------------------ dependency closure
def test_dependency_closure_downstream_and_upstream(graph):
    r = Q.dependency_closure(graph, "CMP-01")
    depth = {n["node_id"]: n["depth"] for n in r.data["nodes"]}
    assert depth == {"Equipment:CMP-01": 0, "Equipment:BLW-01": 1, "Equipment:CAN-01": 1,
                     "Equipment:FIL-01": 2, "Equipment:CAP-01": 3, "Equipment:LBL-01": 4}
    assert {l["line"] for l in r.data["lines"]} == {"ProductionLine:LN-A", "ProductionLine:LN-B"}
    _assert_evidence(r)
    up = Q.dependency_closure(graph, "CAP-01", direction="upstream")
    assert _ids(up.data["nodes"]) == ["Equipment:CAP-01", "Equipment:FIL-01", "Equipment:BLW-01", "Equipment:CMP-01"]
    lim = Q.dependency_closure(graph, "CMP-01", max_depth=1)
    assert lim.data["max_depth_reached"] == 1 and len(lim.data["nodes"]) == 3


# ------------------------------------------------------------------ impact propagation
def test_impact_propagation_chain_from_failure(graph):
    r = Q.impact_propagation(graph, "F1")
    assert r.status == "ok"
    assert r.data["window"] == {"start": "2026-03-10T09:30:00", "end": "2026-03-10T11:00:00"}  # failure + caused downtime
    layers = {l["name"]: l for l in r.data["layers"]}
    assert [l["name"] for l in r.data["layers"]] == ["source", "dependent_equipment", "production_lines",
                                                     "production_runs", "products", "inventory_positions",
                                                     "sales_orders", "customers"]
    assert "Equipment:CMP-01" in _ids(layers["source"]["nodes"])
    assert set(_ids(layers["dependent_equipment"]["nodes"])) == {
        "Equipment:CMP-01", "Equipment:BLW-01", "Equipment:CAN-01", "Equipment:FIL-01", "Equipment:CAP-01", "Equipment:LBL-01"}
    assert set(_ids(layers["production_lines"]["nodes"])) == {"ProductionLine:LN-A", "ProductionLine:LN-B"}
    assert set(_ids(layers["production_runs"]["nodes"])) == {"ProductionRun:R1", "ProductionRun:R3"}  # R2/R4 outside window
    assert set(_ids(layers["products"]["nodes"])) == {"Product:P-500", "Product:P-CAN"}
    assert {b["node_id"] for b in layers["products"]["batches"]} == {"ProductBatch:B1", "ProductBatch:B3"}
    inv = {n["node_id"]: n for n in layers["inventory_positions"]["nodes"]}
    assert inv["InventoryPosition:P-500@WH1"]["below_safety_stock"] is True
    # SO2 shipped before the event, SO5 cancelled; SO4 has no customer
    assert _ids(layers["sales_orders"]["nodes"]) == ["SalesOrder:SO1", "SalesOrder:SO3", "SalesOrder:SO4"]
    assert layers["sales_orders"]["excluded"] == {"shipped_before_window": 1, "inactive_status": 1}
    assert {c["node_id"]: c["orders"] for c in layers["customers"]["nodes"]} == {
        "Customer:C1": ["SalesOrder:SO1"], "Customer:C2": ["SalesOrder:SO3"]}
    # one evidence item per non-empty layer, each with provenance-linked edges
    assert [l["evidence_id"] for l in r.data["layers"]] == [f"E{i}" for i in range(1, 9)]
    _assert_evidence(r)
    rels = {e["rel"] for e in r.all_edges()}
    assert {"HAD_FAILURE", "CAUSED_DOWNTIME", "SUPPLIES_UTILITY", "FEEDS", "HAS_EQUIPMENT", "RAN",
            "OF_PRODUCT", "STOCKED_AS", "FOR_PRODUCT", "ORDERED"} <= rels


def test_impact_propagation_explicit_window_and_horizon(graph):
    r = Q.impact_propagation(graph, "FIL-01", window=("2026-03-12", "2026-03-12"), order_horizon_days=1)
    layers = {l["name"]: l for l in r.data["layers"]}
    assert set(_ids(layers["dependent_equipment"]["nodes"])) == {"Equipment:FIL-01", "Equipment:CAP-01", "Equipment:LBL-01"}
    assert _ids(layers["production_runs"]["nodes"]) == ["ProductionRun:R4"]
    assert _ids(layers["products"]["nodes"]) == ["Product:P-500"]
    # due >= 2026-03-12 and <= window end + 1 day; SO1 due 03-11 excluded, SO4 due 03-20 beyond horizon
    assert _ids(layers["sales_orders"]["nodes"]) == []
    assert layers["sales_orders"]["excluded"]["due_before_window"] == 1
    assert layers["sales_orders"]["excluded"]["due_after_horizon"] == 1


def test_impact_propagation_from_downtime_and_line(graph):
    r = Q.impact_propagation(graph, "D3")  # line-level downtime on LN-B (no equipment)
    layers = {l["name"]: l for l in r.data["layers"]}
    assert _ids(layers["production_lines"]["nodes"]) == ["ProductionLine:LN-B"]
    assert _ids(layers["production_runs"]["nodes"]) == ["ProductionRun:R3"]
    assert _ids(layers["customers"]["nodes"]) == ["Customer:C2"]


def test_impact_propagation_bounds_and_unsupported(graph):
    r = Q.impact_propagation(graph, "LN-A", max_per_layer=1)
    assert r.truncated and all(l["count"] <= 1 for l in r.data["layers"])
    assert any("no time window" in w for w in r.warnings)
    bad = Q.impact_propagation(graph, "Customer:C1")
    assert any("not defined" in w for w in bad.warnings) and bad.status == "empty"


# ------------------------------------------------------------------ timeline
def test_timeline_is_chronological_and_scoped(graph):
    r = Q.event_timeline(graph, "LN-A", window=("2026-03-10", "2026-03-10"))
    ts = [e["ts"] for e in r.data["events"]]
    assert ts == sorted(ts)
    ids = _ids(r.data["events"])
    assert {"ProductionRun:R1", "ProductionRun:R2", "DowntimeEvent:D1", "DowntimeEvent:D2", "Failure:F1",
            "MaintenanceWorkOrder:WO1", "ProductBatch:B1", "QualityInspection:QI1"} <= set(ids)
    assert "ProductionRun:R4" not in ids and "QualityInspection:QI2" not in ids  # outside window
    assert "ProductionRun:R3" not in ids  # other line
    assert ids.index("ProductionRun:R1") < ids.index("DowntimeEvent:D1") < ids.index("MaintenanceWorkOrder:WO1")
    d1 = next(e for e in r.data["events"] if e["node_id"] == "DowntimeEvent:D1")
    assert any(l["rel"] == "DURING" for l in d1["derived_links"])
    _assert_evidence(r)


def test_timeline_temporal_filtering_and_open_intervals(graph):
    r = Q.event_timeline(graph, "CMP-01", start="2026-03-10 11:30", end="2026-03-10 23:00")
    ids = _ids(r.data["events"])
    # D1 (09:30-11:00) and F1 (09:30) ended before the window; WO1 (until 12:00) and open WO2 overlap
    assert "DowntimeEvent:D1" not in ids and "Failure:F1" not in ids
    assert {"MaintenanceWorkOrder:WO1", "MaintenanceWorkOrder:WO2"} <= set(ids)
    full = Q.event_timeline(graph, "CMP-01")
    assert {"DowntimeEvent:D1", "Failure:F1", "MaintenanceWorkOrder:WO1", "MaintenanceWorkOrder:WO2"} <= set(_ids(full.data["events"]))


def test_timeline_merges_anomalies_and_documents(graph):
    anomalies = [
        {"ts": "2026-03-10 09:10:00", "sensor_id": "CMP-01-T", "method": "robust_z", "score": 5.2, "evidence_id": "E9"},
        {"ts": "2026-03-10 09:20:00", "sensor_id": "OTHER-SENSOR", "score": 4.0},   # out of scope
        {"ts": "garbage", "sensor_id": "CMP-01-T"},                                   # unparseable -> skipped
    ]
    r = Q.event_timeline(graph, "CMP-01", window=("2026-03-10", "2026-03-10"), anomalies=anomalies)
    kinds = [(e["kind"], e["ts"]) for e in r.data["events"]]
    assert ("Anomaly", "2026-03-10T09:10:00") in kinds
    assert kinds.index(("Anomaly", "2026-03-10T09:10:00")) < kinds.index(("Failure", "2026-03-10T09:30:00"))
    assert sum(1 for k, _ in kinds if k == "Anomaly") == 1
    docs = r.data["documents"]
    assert [d["node_id"] for d in docs] == ["DocumentChunk:CH1"] and docs[0]["untrusted"] is True
    assert any(loc.page == 3 for loc in r.evidence[0].locators)


def test_timeline_bounds(graph):
    r = Q.event_timeline(graph, "PLT1", max_events=3)
    assert len(r.data["events"]) == 3 and r.truncated
    ts = [e["ts"] for e in r.data["events"]]
    assert ts == sorted(ts)


# ------------------------------------------------------------------ genealogy
def test_genealogy_from_batch(graph):
    r = Q.production_genealogy(graph, "B1")
    b = r.data["batches"][0]
    assert b["node_id"] == "ProductBatch:B1"
    assert _ids(b["runs"]) == ["ProductionRun:R1"]
    assert _ids(b["lines"]) == ["ProductionLine:LN-A"]
    assert _ids(b["operators"]) == ["Operator:OP1"]
    assert _ids(b["material_lots"]) == ["MaterialLot:ML-77"]
    assert _ids(b["inspections"]) == ["QualityInspection:QI1"]
    assert _ids(b["inspections"][0]["defects"]) == ["Defect:DF1"]
    assert {e["node_id"] for e in b["events_during_runs"]} == {"DowntimeEvent:D1", "Failure:F1"}
    assert b["sibling_batches_same_material_lot"] == [{"batch": "ProductBatch:B2", "material_lot": "MaterialLot:ML-77"}]
    # SO2 shipped 2026-03-01 before B1 existed -> excluded; cancelled orders are still listed as candidates
    assert "SalesOrder:SO2" not in _ids(r.data["candidate_orders"])
    assert "SalesOrder:SO1" in _ids(r.data["candidate_orders"])
    assert "no batch-to-order allocation" in r.data["order_link_basis"]
    _assert_evidence(r)


def test_genealogy_from_material_lot_and_defect(graph):
    r = Q.production_genealogy(graph, "ML-77")
    assert set(_ids(r.data["batches"])) == {"ProductBatch:B1", "ProductBatch:B2"}
    r2 = Q.production_genealogy(graph, "DF1")
    assert _ids(r2.data["batches"]) == ["ProductBatch:B1"]
    r3 = Q.production_genealogy(graph, "P-500", window=("2026-03-12", "2026-03-13"))
    assert _ids(r3.data["batches"]) == ["ProductBatch:B4"]
    r4 = Q.production_genealogy(graph, "P-500", max_batches=1)
    assert len(r4.data["batches"]) == 1 and r4.truncated


# ------------------------------------------------------------------ cross-department
def test_cross_department_summary(graph):
    r = Q.cross_department_summary(graph, "F1", hops=2)
    depts = {d["department"] for d in r.data["departments"]}
    assert {"maintenance", "production", "engineering"} <= depts
    links = {(l["from"], l["rel"], l["to"]) for l in r.data["cross_links"]}
    assert ("engineering", "HAD_FAILURE", "maintenance") in links
    assert ("maintenance", "CAUSED_DOWNTIME", "production") in links
    _assert_evidence(r)
    assert r.evidence[0].tool == "cross_department_summary"


def test_tool_result_conversion(graph):
    r = Q.dependency_closure(graph, "CMP-01")
    tr = r.to_tool_result("graph_dependencies")
    assert tr.status == "ok" and tr.tool == "graph_dependencies" and tr.evidence[0].id == "E1"
    assert tr.coverage["truncated"] is False


def test_window_helper():
    assert Q.as_window(None) is None
    assert Q.as_window(TimeWindow()) is None
    w = Q.as_window({"start": "2026-03-10", "end": None})
    assert w.start == datetime(2026, 3, 10) and w.end is None


def test_all_query_results_are_json_serializable(graph):
    results = [
        Q.neighborhood(graph, "CMP-01", hops=2),
        Q.find_paths(graph, "B1", "C1", max_hops=5),
        Q.find_paths(graph, "B1", "B1"),
        Q.dependency_closure(graph, "CMP-01", direction="both"),
        Q.impact_propagation(graph, "F1"),
        Q.event_timeline(graph, "LN-A", anomalies=[{"ts": "2026-03-10 09:00", "equipment_id": "CMP-01"}]),
        Q.production_genealogy(graph, "R1"),
        Q.cross_department_summary(graph, "P-500"),
    ]
    for r in results:
        r.model_dump_json()
        r.to_tool_result().model_dump_json()
    assert results[2].status == "empty"
