"""End-to-end: build the DEMO dataset (data/demo/raw) into a temp data dir and check it against
data/demo/ground_truth — schema mapping, entity resolution, data-quality handling, documents,
knowledge graph, AppContext loading and every ground-truth fact the KPI / SQL layer can compute.

Run: cd backend && ../.venv/bin/python -m pytest -q tests/test_e2e_demo.py -s   (-s prints the report)
"""
from __future__ import annotations

import json

import pytest

from nexus.core.context import AppContext

from .e2e_facts import FactChecker, summarize
from .e2e_mapping import alias_accuracy, load_truth, mapping_accuracy
from .e2e_support import DATA_ROOT, build_dataset, document_checks, issue_checks, load_issues

VARIANT = "demo"
pytestmark = pytest.mark.skipif(not (DATA_ROOT / VARIANT / "raw").exists(), reason="demo dataset not generated")


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    s, report = build_dataset(VARIANT, tmp_path_factory.mktemp("e2e_demo"))
    ctx = AppContext(s)
    facts, conv, aliases = load_truth(DATA_ROOT / VARIANT)
    yield {"settings": s, "report": report, "ctx": ctx, "facts": facts, "conv": conv, "aliases": aliases}


def test_build_published_all_sources_ok(built):
    r = built["report"]
    assert r.published and built["ctx"].version == r.version
    bad = [(x.file_name, x.error) for x in r.sources if x.status != "ok"]
    assert not bad, bad
    assert r.hooks["graph"]["status"] == "ok", r.hooks
    assert r.hooks["doc_index"]["status"] == "ok", r.hooks
    print(f"\n[demo] build {r.duration_ms / 1000:.1f}s timings={r.timings_ms}")


def test_schema_mapping_matches_conventions(built):
    con = built["ctx"].connect()
    try:
        m = mapping_accuracy(con, built["conv"])
    finally:
        con.close()
    print(f"\n[demo] tables {m['tables']['correct']}/{m['tables']['total']} columns "
          f"{m['columns']['correct']}/{m['columns']['total']}; wrong={m['columns']['wrong']} fp={m['columns']['false_positive']}")
    assert m["tables"]["accuracy"] == 1.0, m["tables"]["wrong"]
    assert m["columns"]["accuracy"] >= 0.98, m["columns"]["wrong"]
    assert not m["columns"]["false_positive"]


def test_alias_resolution_matches_truth_and_never_merges_ambiguous(built):
    con = built["ctx"].connect()
    try:
        a = alias_accuracy(con, built["aliases"])
        amb = [x["alias"] for x in built["aliases"] if x["ambiguous"]]
        for alias in amb:   # ambiguous master aliases stay in the human review queue
            rows = con.execute("SELECT status, method FROM meta.entity_aliases WHERE lower(alias) = lower(?)",
                               [alias]).fetchall()
            assert rows and any(st == "pending" for st, _ in rows), (alias, rows)
            assert not any(st == "auto" and "context" not in m for st, m in rows), (alias, rows)
    finally:
        con.close()
    print(f"\n[demo] aliases {a['counts']} accuracy_seen={a['accuracy_seen']}")
    assert a["wrong_auto_merges"] == 0, a["details"]
    assert a["accuracy_seen"] >= 0.95, a["details"]


def test_injected_data_issues_handled(built):
    con = built["ctx"].connect()
    try:
        chk = issue_checks(con, load_issues(VARIANT))
        docs = document_checks(con, built["conv"])
    finally:
        con.close()
    print(f"\n[demo] issues {chk} documents {docs}")
    dup = chk["exact_duplicates_flagged"].split("/")
    assert dup[0] == dup[1]
    assert chk["sentinel_values_left"] == 0
    assert docs["documents_chunked"] == docs["documents"]
    assert docs["injection_docs_flagged"] == docs["injection_docs"]


def test_knowledge_graph_and_context_handles(built):
    ctx = built["ctx"]
    g, idx, sem = ctx.graph, ctx.doc_index, ctx.semantic
    assert g is not None and idx is not None and sem is not None, ctx.load_errors
    rels = {d["rel"] for _, _, d in g.g.edges(data=True)}
    expected = {"HAS_LINE", "HAS_EQUIPMENT", "FEEDS", "SUPPLIES_UTILITY", "HAS_COMPONENT", "HAS_SENSOR", "HAD_DOWNTIME",
                "HAD_FAILURE", "ADDRESSED_BY", "CAUSED_DOWNTIME", "RAN", "PRODUCED", "OF_PRODUCT", "INSPECTED_BY",
                "HAS_DEFECT", "USES_MATERIAL_LOT", "ORDERED", "FOR_PRODUCT", "STOCKED_AS", "OPERATED_BY", "MENTIONS"}
    assert expected <= rels, sorted(expected - rels)
    assert g.meta.get("warehouse_version") == ctx.version
    hits = idx.search("compressor vibration", k=3)
    assert hits and all(h.chunk.source_file for h in hits)


def test_ground_truth_facts(built):
    ctx = built["ctx"]
    ck = FactChecker(ctx.connect, as_of=built["facts"]["as_of"], doc_index=ctx.doc_index)
    checks = ck.run(built["facts"]["facts"])
    summ = summarize(checks)
    fails = [c.line() for c in checks if not c.ok and not c.skipped]
    print(f"\n[demo] facts matched {summ['matched']}/{summ['total']} mismatched {summ['mismatched']} "
          f"skipped {summ['skipped']}\n" + json.dumps(summ["by_kind"]) + ("\n" + "\n".join(fails) if fails else ""))
    assert summ["mismatched"] == 0, fails


def test_graph_has_a_node_for_every_event_row(built):
    """Rows without a business key (e.g. a downtime log without event ids) still become nodes."""
    from .e2e_support import graph_event_coverage

    ctx = built["ctx"]
    con = ctx.connect()
    try:
        cov = graph_event_coverage(con, ctx.graph)
    finally:
        con.close()
    print(f"\n[graph] event nodes vs rows {cov}")
    for cls, (nodes, rows) in cov.items():
        assert nodes == rows, (cls, nodes, rows)
    rels = {d["rel"] for _, _, d in ctx.graph.g.edges(data=True)}
    assert {"HAD_DOWNTIME", "CAUSED_DOWNTIME", "DURING"} <= rels
    derived = ctx.graph.meta["coverage"]["derived"]
    assert any(v.get("edges", 0) > 0 for k, v in derived.items() if "downtime" in k), derived
