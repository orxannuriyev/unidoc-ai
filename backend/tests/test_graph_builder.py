"""Knowledge-graph builder: ontology-driven construction, provenance, coverage, temporal attrs."""
from __future__ import annotations

import copy
import re
from datetime import datetime
from pathlib import Path

import duckdb
import pytest
import yaml

from nexus.graph.builder import ONTOLOGY_PATH, build_graph, build_and_save, load_ontology, validate_ontology
from nexus.graph.store import IndustrialGraph
from tests.test_graph_fixture_data import create_canonical_tables, insert, make_plant_db, plant_mentions


@pytest.fixture(scope="module")
def graph() -> IndustrialGraph:
    return build_graph(make_plant_db(), plant_mentions(), warehouse_version="vtest")


def test_ontology_is_valid_and_isa95_annotated():
    onto = load_ontology()
    for cls, info in onto["classes"].items():
        assert "isa95" in info and "functional_level" in info["isa95"], cls
        assert info.get("department"), cls
    required = {"HAS_LINE", "HAS_EQUIPMENT", "FEEDS", "SUPPLIES_UTILITY", "HAS_COMPONENT", "HAS_SENSOR",
                "HAD_DOWNTIME", "HAD_FAILURE", "ADDRESSED_BY", "CAUSED_DOWNTIME", "RAN", "PRODUCED",
                "OF_PRODUCT", "INSPECTED_BY", "HAS_DEFECT", "USES_MATERIAL_LOT", "ORDERED", "FOR_PRODUCT",
                "STOCKED_AS", "OPERATED_BY", "MENTIONS"}
    assert required <= set(onto["relations"])


def test_every_relation_type_is_created(graph):
    rels = set(graph.stats()["edges_by_rel"])
    assert set(load_ontology()["relations"]) == rels


def test_every_mapped_class_is_created(graph):
    created = set(graph.stats()["nodes_by_class"])
    mapped = {m["class"] for m in load_ontology()["node_mappings"]}
    assert mapped <= created
    assert {"Document", "DocumentChunk"} <= created


def test_node_ids_and_contract_attrs(graph):
    a = graph.node("Equipment:CMP-01")
    assert a["cls"] == "Equipment" and a["id"] == "CMP-01" and a["label"] == "Air Compressor 1"
    assert a["record_id"] == "src_equipment:-:1"
    assert a["source"] == "equipment"
    assert a["criticality"] == "A"
    assert "Compressor A" in a["aliases"]


def test_provenance_on_all_table_nodes_and_edges(graph):
    for nid, a in graph.g.nodes(data=True):
        if a["cls"] in ("Document", "DocumentChunk"):
            continue
        assert a["record_ids"], nid
        for rid in a["record_ids"]:
            loc = graph.record_locators[rid]
            assert loc["source_file"] and loc["row"] >= 1 and loc["table"]
    for u, v, k, d in graph.g.edges(keys=True, data=True):
        assert d["rel"] == k
        assert d["record_ids"] or d.get("provenance"), (u, k, v)
        if not d["derived"] and d["source"] == "table":
            assert d["table"], (u, k, v)
    assert graph.stats()["edges_without_provenance"] == 0


def test_lineage_points_to_original_row(graph):
    d = graph.g.edges["Equipment:BLW-01", "Equipment:FIL-01", "FEEDS"]
    assert d["record_ids"] == ["src_equipment_dependency:-:3"]
    loc = graph.record_locators["src_equipment_dependency:-:3"]
    assert loc == {"table": "equipment_dependency", "source_id": "src_equipment_dependency",
                   "source_file": "equipment_dependency.csv", "sheet": "-", "row": 3}


def test_category_where_is_case_and_space_insensitive(graph):
    assert graph.g.has_edge("Equipment:CMP-01", "Equipment:CAN-01", key="SUPPLIES_UTILITY")  # "Supplies Utility"
    assert graph.g.has_edge("Equipment:CAP-01", "Equipment:LBL-01", key="FEEDS")             # "FEEDS"
    assert graph.g.has_edge("Equipment:CMP-02", "Equipment:CMP-01", key="BACKUP_FOR")
    assert not graph.g.has_edge("Equipment:FIL-01", "Equipment:LBL-01")                   # "mystery"


def test_coverage_gaps_are_recorded_not_guessed(graph):
    cov = graph.meta["coverage"]
    assert cov["null_fk"]["equipment_dependency.to_equipment_id->FEEDS"] == 1
    assert cov["null_fk"]["sales_order.customer_id->ORDERED"] == 1
    assert cov["null_fk"]["downtime_event.equipment_id->HAD_DOWNTIME"] == 1
    assert cov["dangling_fk"]["equipment_dependency.to_equipment_id->FEEDS"]["examples"] == ["Equipment:GHOST-9"]
    assert "Equipment:GHOST-9" not in graph
    assert cov["unmatched_category_rows"]["equipment_dependency.dependency_type"]["values"] == {"mystery": 1}
    assert cov["null_ids"]["MaterialLot(product_batch.material_lot)"] == 1
    assert cov["duplicates_excluded"] == {"customer": 1}
    assert "Customer:C9" not in graph
    assert "sensor_reading" not in cov["tables_used"]  # not mapped => not read


def test_temporal_attributes(graph):
    d2 = graph.node("DowntimeEvent:D2")  # no end_ts -> start + duration
    assert d2["valid_from"] == datetime(2026, 3, 10, 15, 0) and d2["valid_to"] == datetime(2026, 3, 10, 15, 30)
    f1 = graph.node("Failure:F1")  # point event
    assert f1["valid_from"] == f1["valid_to"] == datetime(2026, 3, 10, 9, 30)
    so1 = graph.node("SalesOrder:SO1")  # date end covers the whole due day
    assert so1["valid_to"].date().isoformat() == "2026-03-11" and so1["valid_to"].hour == 23
    wo2 = graph.node("MaintenanceWorkOrder:WO2")  # open work order -> open-ended
    assert wo2["valid_to"] is None
    ran = graph.g.edges["ProductionLine:LN-A", "ProductionRun:R1", "RAN"]
    assert ran["valid_from"] == datetime(2026, 3, 10, 6) and ran["valid_to"] == datetime(2026, 3, 10, 14)
    assert graph.g.edges["ProductionLine:LN-A", "Equipment:CMP-01", "HAS_EQUIPMENT"]["valid_from"] is None
    assert graph.g.edges["ProductionLine:LN-A", "Equipment:LBL-01", "HAS_EQUIPMENT"]["valid_from"] == datetime(2020, 1, 15)


def test_derived_during_edges(graph):
    during = {(u, v): d for u, v, k, d in graph.g.edges(keys=True, data=True) if k == "DURING"}
    assert set(during) == {
        ("DowntimeEvent:D1", "ProductionRun:R1"), ("DowntimeEvent:D2", "ProductionRun:R2"),
        ("DowntimeEvent:D3", "ProductionRun:R3"), ("DowntimeEvent:D4", "ProductionRun:R4"),
        ("Failure:F1", "ProductionRun:R1"),
    }
    d = during[("DowntimeEvent:D1", "ProductionRun:R1")]
    assert d["derived"] and d["rule"] == "downtime_overlaps_run_on_same_line" and d["source"] == "derived"
    assert set(d["record_ids"]) == {"src_downtime_event:-:1", "src_production_run:-:1"}
    assert d["valid_from"] == datetime(2026, 3, 10, 9, 30) and d["valid_to"] == datetime(2026, 3, 10, 11)


def test_inventory_position_merge_keeps_latest_and_history(graph):
    inv = graph.node("InventoryPosition:P-500@WH1")
    assert inv["on_hand_qty"] == 600 and inv["safety_stock"] == 800
    assert [h["on_hand_qty"] for h in inv["history"]] == [1000, 600]
    assert inv["record_ids"] == ["src_inventory_snapshot:-:1", "src_inventory_snapshot:-:2"]
    st = graph.g.edges["Product:P-500", "InventoryPosition:P-500@WH1", "STOCKED_AS"]
    assert st["record_ids"] == ["src_inventory_snapshot:-:1", "src_inventory_snapshot:-:2"]


def test_merged_edges_union_provenance(graph):
    # PRODUCED is stated both by production_run.batch_id and product_batch.run_id
    d = graph.g.edges["ProductionRun:R1", "ProductBatch:B1", "PRODUCED"]
    assert set(d["record_ids"]) == {"src_production_run:-:1", "src_product_batch:-:1"}
    assert set(d["tables"]) == {"production_run", "product_batch"}


def test_mentions_linked_only_when_unambiguous(graph):
    m = graph.meta["coverage"]["mentions"]
    assert m["linked"] == 3 and m["unresolved"] == 1
    assert graph.g.has_edge("DocumentChunk:CH1", "Equipment:CMP-01", key="MENTIONS")
    assert graph.g.has_edge("DocumentChunk:CH2", "Equipment:FIL-01", key="MENTIONS")  # alias "Filler A"
    assert graph.g.has_edge("DocumentChunk:CH3", "Equipment:FIL-01", key="MENTIONS")  # case-insensitive id
    e = graph.g.edges["DocumentChunk:CH1", "Equipment:CMP-01", "MENTIONS"]
    assert e["verified"] is False and e["provenance"][0]["page"] == 3
    assert graph.g.has_edge("Document:DOC1", "DocumentChunk:CH1", key="HAS_CHUNK")


def test_ambiguous_mention_is_not_linked():
    con = make_plant_db()
    # two equipment share the alias "Twin" -> must not be auto-linked
    con.execute("UPDATE main.equipment SET aliases = 'Twin' WHERE equipment_id IN ('CAP-01', 'LBL-01')")
    g = build_graph(con, [{"chunk_id": "X1", "text": "twin"}])
    assert g.meta["coverage"]["mentions"]["ambiguous"] == 1
    assert "DocumentChunk:X1" not in g


def test_missing_and_empty_tables_are_skipped():
    con = duckdb.connect(":memory:")
    create_canonical_tables(con)
    con.execute("DROP TABLE main.sales_order")
    con.execute("DROP TABLE main.equipment_dependency")
    insert(con, "line", [{"line_id": "L1"}])
    insert(con, "equipment", [{"equipment_id": "E1", "line_id": "L1"}, {"equipment_id": "E2", "line_id": "LX"}])
    g = build_graph(con)
    cov = g.meta["coverage"]
    assert {"sales_order", "equipment_dependency"} <= set(cov["tables_missing"])
    assert "product" in cov["tables_empty"]
    assert g.g.has_edge("ProductionLine:L1", "Equipment:E1", key="HAS_EQUIPMENT")
    assert cov["dangling_fk"]["equipment.line_id->HAS_EQUIPMENT"]["count"] == 1
    assert g.stats()["nodes"] == 3


def test_missing_lineage_and_columns_tolerated():
    con = duckdb.connect(":memory:")
    con.execute("CREATE TABLE main.line (line_id VARCHAR, name VARCHAR)")  # no lineage, no site_id
    con.execute("INSERT INTO main.line VALUES ('L1', 'Line 1')")
    g = build_graph(con)
    assert "ProductionLine:L1" in g
    assert "line" in g.meta["coverage"]["lineage_missing"]
    assert "line.site_id" in g.meta["coverage"]["missing_columns"]


def test_alias_table_applies_auto_and_confirmed_only():
    con = make_plant_db()
    con.execute("CREATE SCHEMA meta")
    con.execute("CREATE TABLE meta.entity_aliases (entity_type VARCHAR, alias VARCHAR, canonical_id VARCHAR, "
                "method VARCHAR, score DOUBLE, status VARCHAR, evidence VARCHAR)")
    con.execute("INSERT INTO meta.entity_aliases VALUES "
                "('equipment', 'Machine_07', 'FIL-01', 'fuzzy', 0.95, 'auto', NULL),"
                "('equipment', 'M-007', 'FIL-01', 'fuzzy', 0.7, 'pending', NULL),"
                "('equipment', 'Nope', 'NOT-THERE', 'fuzzy', 0.9, 'confirmed', NULL)")
    g = build_graph(con)
    assert g.resolve("machine 07").node_id == "Equipment:FIL-01"
    assert g.resolve("M-007").status == "not_found"  # pending => human review, not applied
    assert g.meta["coverage"]["aliases"] == {"applied": 1, "unmatched": 1}


def test_chunk_metadata_enriched_from_meta_table():
    con = make_plant_db()
    con.execute("CREATE SCHEMA meta")
    con.execute("CREATE TABLE meta.document_chunks (chunk_id VARCHAR, doc_id VARCHAR, source_file VARCHAR, page INT, "
                "section VARCHAR, lang VARCHAR, text VARCHAR)")
    con.execute("INSERT INTO meta.document_chunks VALUES ('K1', 'D9', 'sop.pdf', 7, 'Startup', 'az', 'irrelevant')")
    g = build_graph(con, [{"chunk_id": "K1", "node_id": "Equipment:BLW-01"}])
    ch = g.node("DocumentChunk:K1")
    assert ch["source_file"] == "sop.pdf" and ch["page"] == 7 and ch["lang"] == "az"
    assert g.g.has_edge("Document:D9", "DocumentChunk:K1", key="HAS_CHUNK")


def test_build_is_deterministic():
    g1 = build_graph(make_plant_db(), plant_mentions())
    g2 = build_graph(make_plant_db(), plant_mentions())
    assert sorted(g1.g.nodes) == sorted(g2.g.nodes)
    e1 = sorted((u, k, v, tuple(d["record_ids"])) for u, v, k, d in g1.g.edges(keys=True, data=True))
    e2 = sorted((u, k, v, tuple(d["record_ids"])) for u, v, k, d in g2.g.edges(keys=True, data=True))
    assert e1 == e2


def test_builder_has_no_table_specific_code():
    """Every canonical table / class is configured in YAML only."""
    src = (Path(__file__).resolve().parents[1] / "nexus" / "graph" / "builder.py").read_text(encoding="utf-8")
    code = re.sub(r'""".*?"""', "", src, flags=re.S)
    text = re.sub(r"^(\s+\w+):\{", r"\1: {", (Path(ONTOLOGY_PATH).parent / "canonical_schema.yaml").read_text(encoding="utf-8"), flags=re.M)
    tables = yaml.safe_load(text)["entities"].keys()
    for t in tables:
        assert not re.search(rf"['\"]{t}['\"]", code), f"table name {t} hardcoded in builder"
    for cls in load_ontology()["classes"]:
        if cls in ("Document", "DocumentChunk"):  # mention linkage targets the documents contract
            continue
        assert not re.search(rf"['\"]{cls}['\"]", code), f"class {cls} hardcoded in builder"


def test_ontology_change_is_enough_to_add_a_relation():
    onto = copy.deepcopy(load_ontology())
    onto["relations"]["SOLD_IN"] = {"domain": ["Customer"], "range": ["Site"], "kind": "commercial"}
    onto["edge_mappings"].append({"rel": "SOLD_IN", "table": "customer", "src": {"class": "Customer", "column": "customer_id"},
                                  "dst": {"class": "Site", "template": "PLT1"}})
    g = build_graph(make_plant_db(), ontology=onto)
    assert g.g.has_edge("Customer:C1", "Site:PLT1", key="SOLD_IN")


def test_invalid_ontology_rejected():
    onto = copy.deepcopy(load_ontology())
    onto["edge_mappings"].append({"rel": "NOPE", "table": "x", "src": {"class": "Ghost", "column": "a"}, "dst": {"class": "Site"}})
    with pytest.raises(ValueError, match="unknown relation NOPE"):
        validate_ontology(onto)
    onto2 = copy.deepcopy(load_ontology())
    onto2["node_mappings"][0]["table"] = "x; DROP TABLE y"
    with pytest.raises(ValueError, match="bad table name"):
        validate_ontology(onto2)


def test_save_load_roundtrip(tmp_path, graph):
    graph.save(tmp_path / "v7")
    assert (tmp_path / "v7" / "graph_meta.json").exists()
    g2 = IndustrialGraph.load(tmp_path / "v7")
    assert g2.stats() == graph.stats()
    assert g2.warehouse_version == "vtest"
    assert g2.resolve("Doldurucu 1").node_id == "Equipment:FIL-01"
    assert g2.record_locators == graph.record_locators


def test_build_and_save_from_file(tmp_path):
    db = tmp_path / "warehouse.duckdb"
    con = duckdb.connect(str(db))
    create_canonical_tables(con)
    insert(con, "line", [{"line_id": "L1"}])
    con.close()
    g = build_and_save(db, tmp_path / "v1", warehouse_version="v1")
    assert "ProductionLine:L1" in g
    assert IndustrialGraph.load(tmp_path / "v1").warehouse_version == "v1"


def test_event_rows_without_business_key_fall_back_to_record_id():
    """A downtime log without an event-id column must still produce one node per row (review fix)."""
    con = make_plant_db()
    con.execute("UPDATE main.downtime_event SET downtime_id = NULL")
    g = build_graph(con, [], warehouse_version="vtest")
    dts = [a for _, a in g.g.nodes(data=True) if a["cls"] == "DowntimeEvent"]
    n_rows = con.execute("SELECT count(*) FROM main.downtime_event WHERE NOT coalesce(_is_duplicate, false)").fetchone()[0]
    assert len(dts) == n_rows == 4
    assert all(a["id"] == a["record_id"] and a.get("id_basis") == "_record_id" for a in dts)
    rels = g.stats()["edges_by_rel"]
    assert rels.get("HAD_DOWNTIME", 0) >= 4 and rels.get("CAUSED_DOWNTIME", 0) == 1
    during = [(u, v) for u, v, k in g.g.edges(keys=True) if k == "DURING" and u.startswith("DowntimeEvent:")]
    assert during, "the downtime/run temporal rule must see fallback-keyed events"
    cov = g.meta["coverage"]
    assert cov["fallback_ids"]["DowntimeEvent(downtime_event.downtime_id)"] == 4
    assert "DowntimeEvent(downtime_event.downtime_id)" not in cov["null_ids"]


def test_master_entities_never_fall_back():
    con = make_plant_db()
    con.execute("INSERT INTO main.equipment (equipment_id, name, _record_id, _source_id, _source_file, _source_sheet, "
                "_source_row) VALUES (NULL, 'Orphan', 'src_equipment:-:99', 'src_equipment', 'equipment.csv', '-', 99)")
    g = build_graph(con, [], warehouse_version="vtest")
    assert "Equipment:src_equipment:-:99" not in g.g
    assert g.meta["coverage"]["null_ids"]["Equipment(equipment.equipment_id)"] == 1


def test_bad_id_fallback_rejected():
    onto = copy.deepcopy(load_ontology())
    onto["node_mappings"][0]["id_fallback"] = "bad col;"
    with pytest.raises(ValueError, match="id_fallback"):
        validate_ontology(onto)
