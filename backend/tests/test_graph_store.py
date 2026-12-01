"""IndustrialGraph store: lookup / resolution, time helpers, merging semantics."""
from __future__ import annotations

from datetime import date, datetime

import pytest

from nexus.graph.builder import build_graph
from nexus.graph.store import IndustrialGraph, TimeWindow, compact_text, normalize_text, to_datetime
from tests.test_graph_fixture_data import make_plant_db, plant_mentions


@pytest.fixture(scope="module")
def graph() -> IndustrialGraph:
    return build_graph(make_plant_db(), plant_mentions())


def test_normalization_handles_azerbaijani_and_diacritics():
    assert normalize_text("Şüşə  Üfürmə") == "suse ufurme"
    assert normalize_text("KOMPRESSOR Ə-1") == "kompressor e-1"
    assert normalize_text("İstehsal xətti") == "istehsal xetti"
    assert compact_text("CMP_01") == compact_text("cmp-01") == "cmp01"


@pytest.mark.parametrize("query,expected", [
    ("Equipment:CMP-01", "Equipment:CMP-01"),
    ("equipment:cmp-01", "Equipment:CMP-01"),
    ("cmp-01", "Equipment:CMP-01"),
    ("CMP01", "Equipment:CMP-01"),
    ("air compressor 1", "Equipment:CMP-01"),
    ("kompressor e-1", "Equipment:CMP-01"),
    ("suse ufurme", "Equipment:BLW-01"),
    ("Doldurucu 1", "Equipment:FIL-01"),
    ("pet line a", "ProductionLine:LN-A"),
])
def test_lookup_variants(graph, query, expected):
    res = graph.resolve(query)
    assert res.status == "resolved", (query, res)
    assert res.node_id == expected


def test_lookup_class_filter(graph):
    assert graph.resolve("P-500", "Product").node_id == "Product:P-500"
    assert graph.resolve("P-500", "Customer").status == "not_found"


def test_ambiguous_label_is_not_auto_resolved(graph):
    # "Filler" is the label of FIL-01 and a token of "Can Filler"; label exact match is unique
    assert graph.resolve("Filler").node_id == "Equipment:FIL-01"
    g = IndustrialGraph()
    g.upsert_node("Equipment", "A1", label="Pump")
    g.upsert_node("Equipment", "B1", label="pump")
    res = g.resolve("PUMP")
    assert res.status == "ambiguous" and {c.node_id for c in res.candidates} == {"Equipment:A1", "Equipment:B1"}


def test_fuzzy_only_proposes(graph):
    res = graph.resolve("Air Compresor 1")  # typo
    assert res.status == "not_found"
    assert res.candidates and res.candidates[0].node_id == "Equipment:CMP-01" and res.candidates[0].matched_on == "fuzzy"


def test_time_helpers():
    assert to_datetime("2026-03-10") == datetime(2026, 3, 10)
    assert to_datetime(date(2026, 3, 10), end_of_day=True) == datetime(2026, 3, 10, 23, 59, 59, 999999)
    assert to_datetime("2026-03-10T09:30:00Z") == datetime(2026, 3, 10, 9, 30)
    assert to_datetime("not a date") is None
    w = TimeWindow.of("2026-03-10", "2026-03-10")
    assert w.end == datetime(2026, 3, 10, 23, 59, 59, 999999)
    assert w.overlaps(datetime(2026, 3, 10, 9), datetime(2026, 3, 10, 10))
    assert w.overlaps(None, None)
    assert not w.overlaps(datetime(2026, 3, 11), None)
    assert not w.overlaps(None, datetime(2026, 3, 9))
    with pytest.raises(ValueError):
        TimeWindow.of("2026-03-11", "2026-03-10")


def test_upsert_merge_semantics():
    g = IndustrialGraph()
    g.upsert_node("Equipment", "X", label="X1", props={"criticality": "A"}, record_ids=["r1"], source="t1")
    g.upsert_node("Equipment", "X", props={"criticality": "B", "model": "M"}, record_ids=["r2"], source="t2")
    a = g.node("Equipment:X")
    assert a["criticality"] == "A" and a["model"] == "M"          # first value kept, gap filled
    assert a["record_ids"] == ["r1", "r2"] and a["sources"] == ["t1", "t2"]
    assert g.stats()["prop_conflicts"] == {"Equipment.criticality": 1}
    g.upsert_node("Equipment", "Y", props={"id": "clash"})
    assert g.node("Equipment:Y")["p_id"] == "clash" and g.node("Equipment:Y")["id"] == "Y"
    g.upsert_edge("Equipment:X", "FEEDS", "Equipment:Y", record_ids=["e1"], valid_from=datetime(2026, 1, 1))
    g.upsert_edge("Equipment:X", "FEEDS", "Equipment:Y", record_ids=["e2"], valid_from=datetime(2025, 1, 1))
    e = g.g.edges["Equipment:X", "Equipment:Y", "FEEDS"]
    assert e["record_ids"] == ["e1", "e2"] and e["valid_from"] == datetime(2025, 1, 1)
    assert g.g.number_of_edges() == 1


def test_edge_dict_is_evidence_ready(graph):
    d = graph.edge_dict("ProductionLine:LN-A", "RAN", "ProductionRun:R1")
    assert d["src"] == "ProductionLine:LN-A" and d["rel"] == "RAN" and d["dst"] == "ProductionRun:R1"
    assert d["valid_from"] == "2026-03-10T06:00:00" and d["valid_to"] == "2026-03-10T14:00:00"
    assert d["record_ids"] == ["src_production_run:-:1"] and d["tables"] == ["production_run"]
