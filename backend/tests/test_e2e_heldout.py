"""End-to-end generalization check on the HELD-OUT dataset (data/heldout/raw): different file
names / formats, Russian headers and values, numeric SAP-style equipment numbers, UTC+5 sites,
psi units, a footer row. No code path may special-case it; this test only measures.

The thresholds are regression guards set just below the measured values (see
ARCHITECTURE_DECISIONS.md, ADR on held-out evaluation); the printed report gives exact numbers.
Run: cd backend && ../.venv/bin/python -m pytest -q tests/test_e2e_heldout.py -s
"""
from __future__ import annotations

import json

import pytest

from nexus.core.context import AppContext
from nexus.ingest import pipeline

from .e2e_facts import FactChecker, summarize
from .e2e_mapping import alias_accuracy, load_truth, mapping_accuracy
from .e2e_support import DATA_ROOT, build_dataset, document_checks, issue_checks, load_issues

VARIANT = "heldout"
pytestmark = pytest.mark.skipif(not (DATA_ROOT / VARIANT / "raw").exists(), reason="held-out dataset not generated")


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    # graph hook only: the document index is exercised by the demo test (saves ~15 s)
    s, report = build_dataset(VARIANT, tmp_path_factory.mktemp("e2e_heldout"), hooks={"graph": pipeline._graph_hook})
    facts, conv, aliases = load_truth(DATA_ROOT / VARIANT)
    yield {"settings": s, "report": report, "ctx": AppContext(s), "facts": facts, "conv": conv, "aliases": aliases}


def test_build_published(built):
    r = built["report"]
    assert r.published and all(x.status == "ok" for x in r.sources)
    assert r.hooks["graph"]["status"] == "ok"
    print(f"\n[heldout] build {r.duration_ms / 1000:.1f}s")


def test_mapping_generalizes(built):
    con = built["ctx"].connect()
    try:
        m = mapping_accuracy(con, built["conv"])
    finally:
        con.close()
    print(f"\n[heldout] tables {m['tables']['correct']}/{m['tables']['total']} columns "
          f"{m['columns']['correct']}/{m['columns']['total']}; wrong={m['columns']['wrong']}")
    assert m["tables"]["accuracy"] == 1.0, m["tables"]["wrong"]
    assert m["columns"]["accuracy"] >= 0.97, m["columns"]["wrong"]


def test_alias_resolution_safe(built):
    con = built["ctx"].connect()
    try:
        a = alias_accuracy(con, built["aliases"])
    finally:
        con.close()
    print(f"\n[heldout] aliases {a['counts']} accuracy_seen={a['accuracy_seen']}\n" + "\n".join(a["details"]))
    assert a["wrong_auto_merges"] == 0, a["details"]
    assert a["accuracy_seen"] >= 0.9


def test_issues_and_documents(built):
    con = built["ctx"].connect()
    try:
        chk = issue_checks(con, load_issues(VARIANT))
        docs = document_checks(con, built["conv"])
    finally:
        con.close()
    print(f"\n[heldout] issues {chk} documents {docs}")
    dup = chk["exact_duplicates_flagged"].split("/")
    assert dup[0] == dup[1]
    assert chk["sentinel_values_left"] == 0
    assert chk.get("footer_rows_excluded", 1) >= 1
    assert docs["documents_chunked"] == docs["documents"]
    assert docs["injection_docs_flagged"] == docs["injection_docs"]


def test_ground_truth_facts(built):
    ctx = built["ctx"]
    ck = FactChecker(ctx.connect, as_of=built["facts"]["as_of"])
    checks = ck.run(built["facts"]["facts"])
    summ = summarize(checks)
    fails = [c.line() for c in checks if not c.ok and not c.skipped]
    print(f"\n[heldout] facts matched {summ['matched']}/{summ['total']} mismatched {summ['mismatched']} "
          f"skipped {summ['skipped']}\n" + json.dumps(summ["by_kind"]) + ("\n" + "\n".join(fails) if fails else ""))
    assert summ["matched"] / max(1, summ["total"] - summ["skipped"]) >= 0.99, fails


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
