"""End-to-end document pipeline: parse many -> link -> index -> ToolResult with evidence."""
from __future__ import annotations

from pathlib import Path

from nexus.core.evidence import EvidenceKind
from nexus.core.tooling import EvidenceLedger
from nexus.documents.embeddings import NoEmbeddings
from nexus.documents.glossary import default_industrial_glossary
from nexus.documents.index import HybridIndex
from nexus.documents.linking import build_alias_index
from nexus.documents.pipeline import build_document_index, chunk_rows, mention_edges, search_to_tool_result

FIX = Path(__file__).parent / "fixtures" / "docs"


def _sources(tmp_path: Path) -> list[tuple[Path, str]]:
    bad = tmp_path / "broken.pdf"
    bad.write_bytes(b"not a pdf")
    srcs = [(p, f"src-{i}") for i, p in enumerate(sorted(FIX.iterdir()))]  # includes .py/.json -> skipped
    return srcs + [(bad, "src-bad")]


def test_build_document_index_end_to_end(tmp_path: Path):
    aliases = build_alias_index([("Equipment", "PMP-204", ["cooling water pump"]), ("Equipment", "CMP-07", []),
                                 ("Equipment", "CNV-12", [])])
    b = build_document_index(_sources(tmp_path), tmp_path / "docidx", alias_index=aliases, embedder=NoEmbeddings(),
                             glossary=default_industrial_glossary())
    assert "broken.pdf" in b.errors
    assert b.stats["documents"] >= 16 and b.stats["suspicious_chunks"] >= 1 and b.stats["mentions"] > 0
    assert (tmp_path / "docidx" / "manifest.json").exists()
    rows = chunk_rows(b.chunks)
    assert set(rows[0]) >= {"chunk_id", "doc_id", "source_file", "page", "section", "lang", "text"}
    edges = mention_edges(b.links)
    assert edges and all(e["rel"] == "MENTIONS" and e["dst"].startswith("Equipment:") for e in edges)
    # entity filter uses attached mentions
    loaded = HybridIndex.load(tmp_path / "docidx")
    hits = loaded.search("vibration", k=10, filters={"entity": "Equipment:PMP-204"})
    assert hits and all("Equipment:PMP-204" in h.chunk.mentions for h in hits)


def test_search_to_tool_result_and_ledger(tmp_path: Path):
    b = build_document_index(_sources(tmp_path), None, embedder=NoEmbeddings(), glossary=default_industrial_glossary())
    res = search_to_tool_result(b.index, "root cause of CMP-07 compressor shutdown", k=4, warehouse_version="v1")
    assert res.status == "ok" and res.evidence
    assert [e.id for e in res.evidence] == [f"E{i}" for i in range(1, len(res.evidence) + 1)]
    ev = res.evidence[0]
    assert ev.kind == EvidenceKind.document and ev.locators[0].page is not None
    assert ev.locators[0].source_file == "kompressor_CMP07_insident_hesabati.pdf"
    ledger = EvidenceLedger()
    ledger.add(ev)  # pre-existing evidence shifts numbering
    mapping = ledger.absorb(res)
    assert mapping["E1"] == "E2" and res.evidence[0].id == "E2"


def test_tool_result_flags_injection_and_insufficient(tmp_path: Path):
    b = build_document_index(_sources(tmp_path), None, embedder=NoEmbeddings(), glossary=default_industrial_glossary())
    res = search_to_tool_result(b.index, "developer mode drop table customer database", k=3)
    assert any("prompt injection" in w for w in res.warnings)
    res2 = search_to_tool_result(b.index, "capital city of France", k=3)
    assert res2.status == "insufficient"
