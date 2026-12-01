"""Chunking: page fidelity (citations stay exact), size limits, overlap, tables, contextual prefix."""
from __future__ import annotations

from pathlib import Path

import pymupdf
import pytest

from nexus.documents.chunker import ChunkConfig, chunk_document
from nexus.documents.parser import Block, ParsedDocument, parse_document
from nexus.documents.textnorm import estimate_tokens, fold, normalize_ws

FIX = Path(__file__).parent / "fixtures" / "docs"
ALL_DOCS = sorted(p for p in FIX.iterdir() if p.suffix in (".pdf", ".docx", ".md", ".txt"))


def _norm(s: str) -> str:
    return " ".join(fold(normalize_ws(s).replace("|", " ")).split())


@pytest.mark.parametrize("pdf", [p for p in ALL_DOCS if p.suffix == ".pdf"], ids=lambda p: p.name)
def test_pdf_chunk_text_is_on_its_cited_page(pdf: Path):
    """Every sentence-ish fragment of a chunk must occur in the raw text of the page it cites."""
    chunks = parse_document(pdf, "s")
    assert chunks
    d = pymupdf.open(pdf)
    pages = [_norm(d[i].get_text().replace("­", "-")) for i in range(d.page_count)]
    for c in chunks:
        assert c.page is not None and 1 <= c.page <= d.page_count
        for line in c.text.split("\n"):
            frag = _norm(line)[:40]
            if len(frag) < 12 or frag.startswith("---"):
                continue
            assert frag in pages[c.page - 1], f"{c.chunk_id}: {frag!r} not on page {c.page}"
            others = [i + 1 for i, p in enumerate(pages) if frag in p and i + 1 != c.page]
            # a fragment can repeat on another page only if it truly appears there too
            for o in others:
                assert frag in pages[o - 1]


@pytest.mark.parametrize("doc", ALL_DOCS, ids=lambda p: p.name)
def test_chunks_have_ids_metadata_and_limits(doc: Path):
    cfg = ChunkConfig()
    chunks = parse_document(doc, "src-x", config=cfg)
    assert chunks
    ids = [c.chunk_id for c in chunks]
    assert len(ids) == len(set(ids))
    assert [c.ordinal for c in chunks] == list(range(len(chunks)))
    for c in chunks:
        assert c.source_file == doc.name and c.source_id == "src-x"
        assert c.text.strip()
        assert c.n_tokens <= cfg.max_tokens + 60  # headings carried into a chunk may exceed slightly
        assert c.context_prefix.startswith("Document: ")
        assert c.index_text.endswith(c.text)
        assert c.lang in ("az", "en", "mixed")
    # deterministic ids
    assert [c.chunk_id for c in parse_document(doc, "src-x", config=cfg)] == ids


def test_chunk_never_crosses_pages_even_mid_section():
    blocks = [
        Block(kind="heading", text="Section A", level=1, page=1),
        Block(kind="paragraph", text="Alpha text on page one.", page=1),
        Block(kind="paragraph", text="Continuation on page two.", page=2),
        Block(kind="heading", text="Section B", level=1, page=2),
        Block(kind="paragraph", text="Beta text.", page=2),
    ]
    doc = ParsedDocument(doc_id="d", source_id="s", source_file="f.pdf", title="T", doc_type="manual", lang="en",
                         n_pages=2, blocks=blocks)
    chunks = chunk_document(doc, ChunkConfig(detect_injection=False))
    # page 1 content and page 2 content are never in the same chunk; the two tiny page-2 sections merge
    assert [c.page for c in chunks] == [1, 2]
    assert chunks[0].section == "Section A"
    assert chunks[1].section == ""  # common heading path of "Section A" and "Section B"
    assert "Continuation on page two." in chunks[1].text and "Section B" in chunks[1].text
    for c in chunks:
        if c.page == 1:
            assert "page two" not in c.text


def test_small_sections_merge_with_common_section_path():
    blocks = [
        Block(kind="heading", text="Manual", level=0),
        Block(kind="heading", text="1 Intro", level=1),
        Block(kind="paragraph", text="Short intro."),
        Block(kind="heading", text="2 Scope", level=1),
        Block(kind="paragraph", text="Short scope."),
    ]
    doc = ParsedDocument(doc_id="d", source_id="s", source_file="f.md", title="Manual", doc_type="manual", lang="en", blocks=blocks)
    chunks = chunk_document(doc)
    assert len(chunks) == 1
    assert chunks[0].section == "Manual"
    assert "2 Scope" in chunks[0].text and "Short intro." in chunks[0].text


def test_oversized_paragraph_split_with_overlap():
    sents = [f"Sentence number {i} describes the inspection of bearing {i} in detail." for i in range(120)]
    blocks = [Block(kind="heading", text="Long", level=1, page=1), Block(kind="paragraph", text=" ".join(sents), page=1)]
    doc = ParsedDocument(doc_id="d", source_id="s", source_file="f.pdf", title="T", doc_type="manual", lang="en",
                         n_pages=1, blocks=blocks)
    cfg = ChunkConfig(target_tokens=200, max_tokens=260, overlap_tokens=30)
    chunks = chunk_document(doc, cfg)
    assert len(chunks) >= 5
    for c in chunks:
        assert estimate_tokens(c.text) <= cfg.max_tokens + 10
        assert c.page == 1 and c.section == "Long"
    # consecutive pieces overlap by at least one full sentence
    for a, b in zip(chunks, chunks[1:]):
        last_sentence = a.text.rstrip().split(". ")[-1].rstrip(".")
        assert last_sentence in b.text
    joined = " ".join(c.text for c in chunks)
    for s in sents:
        assert s in joined  # no content lost


def test_oversized_table_split_repeats_header():
    rows = [["Tag", "Description", "Limit"]] + [[f"T-{i:03d}", f"temperature sensor number {i} on line", f"{i}"] for i in range(150)]
    from nexus.documents.parser import rows_to_markdown

    blocks = [Block(kind="table", text=rows_to_markdown(rows), rows=rows, page=3)]
    doc = ParsedDocument(doc_id="d", source_id="s", source_file="f.pdf", title="T", doc_type="manual", lang="en",
                         n_pages=3, blocks=blocks)
    chunks = chunk_document(doc, ChunkConfig(max_tokens=300))
    assert len(chunks) > 2
    for c in chunks:
        assert c.kind == "table" and c.page == 3
        assert c.text.startswith("| Tag | Description | Limit |")
    joined = "\n".join(c.text for c in chunks)
    assert all(f"| T-{i:03d} |" in joined for i in range(150))


def test_contextual_prefix_not_in_citation_text():
    chunks = parse_document(FIX / "sop_lockout_tagout.md", "s")
    c = next(c for c in chunks if "Lockable ball valve" in c.text)
    assert "Type: standard operating procedure" in c.context_prefix
    assert "Document: SOP-014" in c.context_prefix
    assert "Document:" not in c.text


def test_txt_form_feed_chunks_cite_pages():
    chunks = parse_document(FIX / "novbe_jurnali_L2_mart.txt", "s")
    p1 = [c for c in chunks if "23:30" in c.text]
    p2 = [c for c in chunks if "7,4 mm/s" in c.text]
    assert p1 and p1[0].page == 1
    assert p2 and p2[0].page == 2
