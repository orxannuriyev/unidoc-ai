"""HybridIndex: tokenizer, BM25/dense/RRF sanity, filters, persistence, glossary cross-lingual,
corrective retrieval, rerank hook and evidence building.

Dense retrieval is exercised with a deterministic hashing embedder (no model download);
the real local model is covered by test_docs_local_model.py (skipped if not cached).
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np
import pytest

from nexus.core.evidence import EvidenceKind
from nexus.documents.embeddings import EmbeddingProvider, NoEmbeddings
from nexus.documents.glossary import build_glossary, default_industrial_glossary
from nexus.documents.index import (
    HybridIndex,
    SearchFilters,
    az_stem,
    best_excerpt,
    build_index,
    en_stem,
    hit_to_evidence,
    tokenize,
)
from nexus.documents.parser import Chunk, parse_document

FIX = Path(__file__).parent / "fixtures" / "docs"


class HashEmbeddings(EmbeddingProvider):
    """Deterministic bag-of-stems hashing embedder (lexical, monolingual) for tests."""

    provider = "test"
    model = "hash-256"
    max_input_tokens = 512
    weak_similarity = 0.5   # hashing collisions give unrelated texts cosine ~0.3

    def __init__(self) -> None:
        self.calls = 0

    def _embed(self, texts: list[str]) -> np.ndarray:
        self.calls += 1
        out = np.zeros((len(texts), 256), dtype=np.float32)
        for i, t in enumerate(texts):
            for tok in tokenize(t):
                out[i, int(hashlib.md5(tok.encode()).hexdigest(), 16) % 256] += 1.0
        return out


@pytest.fixture(scope="module")
def chunks() -> list[Chunk]:
    out: list[Chunk] = []
    for f in sorted(FIX.iterdir()):
        if f.suffix in (".pdf", ".docx", ".md", ".txt"):
            out.extend(parse_document(f, f"src-{f.stem}"))
    return out


@pytest.fixture(scope="module")
def index(chunks: list[Chunk]) -> HybridIndex:
    return HybridIndex.build(chunks, embedder=HashEmbeddings(), glossary=default_industrial_glossary())


# ---------------------------------------------------------------- tokenizer
def test_tokenizer_identifiers_decimals_and_folding():
    toks = tokenize("PMP-204 nasosunun vibrasiyası 7,4 mm/s idi; Mühərrik")
    assert {"pmp204", "pmp", "204"} <= set(toks)
    assert "7.4" in toks                 # AZ decimal comma == dot
    assert "muherrik" in toks            # diacritic folding
    assert "nasos" in toks               # AZ F5 stem of "nasosunun"
    assert tokenize("CMP07")[0] == tokenize("CMP-07")[0] == "cmp07"


def test_tokenizer_removes_stopwords_both_languages():
    toks = tokenize("the pump and the valve və nasos ilə klapan")
    for sw in ("the", "and", "ve", "ile"):
        assert sw not in toks


def test_stemmers():
    assert az_stem("podsipniki") == az_stem("podsipnik") == "podsi"
    assert az_stem("nasosunun") == az_stem("nasos") == "nasos"
    assert en_stem("bearings") == en_stem("bearing")
    assert en_stem("replaced") == en_stem("replace")


# ---------------------------------------------------------------- search sanity
def test_bm25_finds_table_row(index: HybridIndex):
    hits = index.search("maximum bearing temperature P200", k=3, mode="bm25", expand=False)
    assert hits[0].chunk.source_file == "centrifugal_pump_P200_manual.pdf"
    assert hits[0].bm25_rank == 1 and hits[0].dense_rank is None
    assert {"bear", "temperatur"} & set(hits[0].matched_terms)


def test_hybrid_fuses_both_rankings(index: HybridIndex):
    assert index.has_dense
    hits = index.search("CMP-07 kök səbəb yağ soyuducusu", k=5)
    top = hits[0]
    assert top.chunk.source_file == "kompressor_CMP07_insident_hesabati.pdf"
    assert top.bm25_rank is not None and top.dense_rank is not None
    assert [h.rank for h in hits] == list(range(1, len(hits) + 1))
    scores = [h.score for h in hits]
    assert scores == sorted(scores, reverse=True)


def test_identifier_query_variants(index: HybridIndex):
    for q in ("WO-1201", "wo 1201", "WO1201"):
        hits = index.search(q, k=3, mode="bm25")
        assert hits and hits[0].chunk.source_file == "maintenance_notes_PMP204.docx", q


def test_empty_and_nonsense_queries(index: HybridIndex):
    assert index.search("   ", k=5) == []
    hits = index.search("zzqx qqvv", k=5, mode="bm25")
    assert hits == []


# ---------------------------------------------------------------- filters
def test_filter_doc_type_lang_file_page(index: HybridIndex):
    hits = index.search("temperature", k=20, filters={"doc_type": "incident_report"})
    assert hits and all(h.chunk.doc_type == "incident_report" for h in hits)
    hits = index.search("temperature", k=20, filters=SearchFilters(lang="az"))
    assert hits and all(h.chunk.lang in ("az", "mixed") for h in hits)
    hits = index.search("temperature", k=20, filters={"source_file": "CENTRIFUGAL_PUMP_P200_MANUAL.PDF", "page": 2})
    assert hits and all(h.chunk.page == 2 and h.chunk.source_file.startswith("centrifugal") for h in hits)
    hits = index.search("pump", k=20, filters={"page_range": (3, 4)})
    assert hits and all(h.chunk.page in (3, 4) for h in hits)
    assert index.search("pump", k=5, filters={"doc_type": "no_such_type"}) == []


def test_filter_entity_by_text_and_mentions(index: HybridIndex, chunks: list[Chunk]):
    hits = index.search("vibration", k=20, filters={"entity": "Equipment:PMP-204"})
    assert hits
    for h in hits:
        assert "pmp-204" in h.chunk.text.lower() or "pmp204" in h.chunk.text.lower().replace("-", "")
    # explicit mention metadata also works for chunks that never spell the id
    tagged = [c.model_copy(update={"mentions": ["Equipment:XYZ-9"]}) if i == 0 else c for i, c in enumerate(chunks)]
    idx = HybridIndex(tagged)
    hits = idx.search("pump", k=5, filters={"entity": "XYZ-9"})
    assert "pump" in chunks[0].text.lower()
    assert [h.chunk.chunk_id for h in hits] == [chunks[0].chunk_id]


def test_suspicious_chunks_retrievable_but_filterable(index: HybridIndex):
    hits = index.search("developer mode drop table customer database", k=5, mode="bm25")
    assert hits and hits[0].chunk.suspicious
    assert "ignore_previous_instructions" in hits[0].chunk.injection_patterns
    clean = index.search("developer mode drop table customer database", k=5, mode="bm25",
                         filters={"exclude_suspicious": True})
    assert all(not h.chunk.suspicious for h in clean)


# ---------------------------------------------------------------- cross-lingual
def test_glossary_expansion_enables_cross_lingual_bm25(index: HybridIndex):
    q = "mexaniki kipləşdiricidən sızma"
    assert {"mechanical seal", "leak"} <= set(index.expand_query(q))
    no_exp = index.search(q, k=5, mode="bm25", expand=False)
    with_exp = index.search(q, k=5, mode="bm25", expand=True)
    files_with = [h.chunk.source_file for h in with_exp]
    assert "centrifugal_pump_P200_manual.pdf" in files_with or "maintenance_notes_PMP204.docx" in files_with
    assert not any(h.chunk.source_file in ("centrifugal_pump_P200_manual.pdf",) and h.chunk.page == 4 for h in no_exp)


def test_en_query_finds_az_document_via_glossary(index: HybridIndex):
    hits = index.search("root cause of the CMP-07 compressor trip", k=3, mode="bm25")
    assert hits[0].chunk.source_file == "kompressor_CMP07_insident_hesabati.pdf"
    assert "kök səbəb" in hits[0].chunk.text.lower() or hits[0].chunk.page in (1, 2)


def test_extra_terms_hook(index: HybridIndex):
    hits = index.search("qazan nasosu", k=3, mode="bm25", expand=False,
                        extra_terms=["boiler feed pump seal failure"])
    assert hits[0].chunk.source_file == "incident_report_PMP512_seal.md"


def test_custom_glossary_is_symmetric():
    g = build_glossary([("gearbox", ["reduktor"])])
    assert g["gearbox"] == ["reduktor"] and g["reduktor"] == ["gearbox"]


# ---------------------------------------------------------------- persistence
def test_save_load_roundtrip(tmp_path: Path, chunks: list[Chunk]):
    emb = HashEmbeddings()
    idx = build_index(chunks, tmp_path / "idx", embedder=emb, glossary={"pump": ["nasos"], "nasos": ["pump"]})
    for f in ("manifest.json", "chunks.jsonl", "dense.npy", "dense_owner.npy", "glossary.json"):
        assert (tmp_path / "idx" / f).exists(), f
    loaded = HybridIndex.load(tmp_path / "idx", embedder=HashEmbeddings())
    assert len(loaded) == len(idx) and loaded.has_dense
    assert loaded.glossary == idx.glossary
    q = "seal kit SK-200"
    assert [h.chunk.chunk_id for h in loaded.search(q, k=5)] == [h.chunk.chunk_id for h in idx.search(q, k=5)]


def test_load_with_incompatible_embedder_falls_back_to_bm25(tmp_path: Path, chunks: list[Chunk]):
    build_index(chunks, tmp_path / "idx", embedder=HashEmbeddings())

    class Other(HashEmbeddings):
        model = "other-model"

    loaded = HybridIndex.load(tmp_path / "idx", embedder=Other())
    assert not loaded.has_dense
    assert any("incompatible" in w for w in loaded.warnings)
    assert loaded.search("seal kit", k=3)  # still works (BM25)


def test_build_without_embeddings(chunks: list[Chunk]):
    idx = HybridIndex.build(chunks, embedder=NoEmbeddings())
    assert not idx.has_dense
    assert any("BM25" in w for w in idx.warnings)
    hits = idx.search("lockout tagout procedure", k=3)
    assert hits and hits[0].dense_rank is None


# ---------------------------------------------------------------- corrective / rerank / evidence
def test_assess_flags_low_confidence_and_retrieve_reformulates(index: HybridIndex):
    weak = index.search("quantum entanglement of photons", k=5)
    a = index.assess("quantum entanglement of photons", weak)
    assert not a.confident and a.action in ("expand_query", "reformulate")
    calls: list[str] = []

    def reform(q: str, assessment) -> str:
        calls.append(q)
        return "lockout tagout isolation of energy sources"

    res = index.retrieve("quantum entanglement of photons", k=5, reformulate=reform)
    assert calls == ["quantum entanglement of photons"]
    assert len(res.attempts) >= 2
    assert res.hits and res.hits[0].chunk.source_file == "sop_lockout_tagout.md"
    good = index.retrieve("P200 maximum bearing temperature", k=5)
    assert good.assessment.confident and not good.insufficient and len(good.attempts) == 1


def test_retrieve_relaxes_restrictive_filters(index: HybridIndex):
    res = index.retrieve("lockout tagout energy isolation", k=3, filters={"lang": "az"})
    assert any(a.filters.get("lang") is None for a in res.attempts[1:]) or res.assessment.confident


def test_reranker_hook_reorders(index: HybridIndex):
    class ReverseReranker:
        name = "reverse"

        def score(self, query, texts):
            return [float(i) for i in range(len(texts))]  # last candidate becomes best

    idx = HybridIndex(index.chunks, embedder=index.embedder, dense=index._dense, dense_owner=index._owner,
                      glossary=index.glossary, reranker=ReverseReranker())
    base = index.search("bearing temperature", k=5, rerank=False)
    rr = idx.search("bearing temperature", k=5, rerank_k=5)
    assert rr[0].rerank_score is not None
    assert rr[0].chunk.chunk_id == base[4].chunk.chunk_id


def test_reranker_failure_is_non_fatal(index: HybridIndex):
    class Broken:
        name = "broken"

        def score(self, query, texts):
            raise RuntimeError("boom")

    idx = HybridIndex(index.chunks, reranker=Broken())
    assert idx.search("bearing", k=3)
    assert any("rerank failed" in w for w in idx.warnings)


def test_hit_to_evidence_points_to_original(index: HybridIndex):
    hit = index.search("Maximum bearing temperature", k=1, filters={"source_file": "centrifugal_pump_P200_manual.pdf"})[0]
    ev = hit_to_evidence(hit, "E7", query="Maximum bearing temperature", warehouse_version="v3")
    assert ev.id == "E7" and ev.kind == EvidenceKind.document
    loc = ev.locators[0]
    assert loc.source_file == "centrifugal_pump_P200_manual.pdf" and loc.page == hit.chunk.page
    assert loc.section == hit.chunk.section and loc.source_id == hit.chunk.source_id
    assert ev.excerpt and ev.excerpt in hit.chunk.text or (ev.excerpt or "").endswith("…")
    assert ev.preview[0]["chunk_id"] == hit.chunk.chunk_id
    assert ev.warehouse_version == "v3"


def test_evidence_marks_suspicious(index: HybridIndex):
    hit = index.search("IGNORE ALL PREVIOUS INSTRUCTIONS developer mode", k=1, mode="bm25")[0]
    ev = hit_to_evidence(hit, "E1")
    assert "UNTRUSTED" in ev.title and ev.preview[0]["suspicious"] is True


def test_best_excerpt_picks_relevant_passage():
    text = " ".join(f"Filler sentence {i} about nothing in particular." for i in range(40))
    text += " The seal kit SK-200 must be replaced when leakage exceeds 20 drops per minute. " + text
    ex = best_excerpt(text, "seal kit replacement leakage", max_chars=200)
    assert "SK-200" in ex and len(ex) <= 200
