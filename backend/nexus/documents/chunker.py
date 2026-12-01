"""Heading-aware, page-faithful chunking with a contextual prefix.

Rules
-----
* A heading opens a new chunk once the current chunk holds at least
  ``min_tokens_before_heading_split`` tokens; tiny sections are merged forward (their heading
  line stays inside the chunk text and the chunk ``section`` becomes the common heading path).
* Chunks NEVER cross a page boundary of a paged document, so every chunk cites exactly one page.
* Target size ``target_tokens`` (~350), hard cap ``max_tokens`` (450). Oversized paragraphs are
  split on sentence boundaries, oversized tables by rows (the header row is repeated in every part).
* When a chunk is closed only because it is full, the next chunk (same page + section) starts with
  a small overlap (last sentences, <= ``overlap_tokens``) taken from the original text.
* ``context_prefix`` = document title + doc type + section path. It is used for indexing only
  ("contextual retrieval" — cheap, LLM-free variant); ``text`` is the verbatim original used for
  citations.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .parser import Block, Chunk, ParsedDocument, rows_to_markdown
from .textnorm import detect_lang, estimate_tokens

_SENT_SPLIT_RE = re.compile(r"(?<=[.!?;])\s+(?=[\"'(\[]?[A-ZƏÖÜÇŞĞİ0-9])|\n+")


@dataclass(frozen=True)
class ChunkConfig:
    target_tokens: int = 350
    max_tokens: int = 450
    overlap_tokens: int = 40
    min_tokens_before_heading_split: int = 60
    min_chunk_tokens: int = 1          # fragments below this are dropped (1 => never drop content)
    detect_injection: bool = True


DOC_TYPE_LABEL = {
    "incident_report": "incident report",
    "manual": "technical manual",
    "sop": "standard operating procedure",
    "maintenance_note": "maintenance note",
    "shift_log": "shift log",
    "other": "document",
}


def make_context_prefix(title: str, doc_type: str, section: str, page: int | None = None) -> str:
    parts = [f"Document: {title}", f"Type: {DOC_TYPE_LABEL.get(doc_type, doc_type)}"]
    if section:
        parts.append(f"Section: {section}")
    return " | ".join(parts)


def _split_sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENT_SPLIT_RE.split(text) if s and s.strip()]


def _split_long_sentence(sent: str, max_tokens: int) -> list[str]:
    words = sent.split(" ")
    out: list[str] = []
    cur: list[str] = []
    for w in words:
        if cur and estimate_tokens(" ".join(cur + [w])) > max_tokens:
            out.append(" ".join(cur))
            cur = []
        cur.append(w)
    if cur:
        out.append(" ".join(cur))
    return out


def _tail_overlap(text: str, overlap_tokens: int) -> str:
    """Last whole sentences of ``text`` totalling <= overlap_tokens (may be empty)."""
    if overlap_tokens <= 0:
        return ""
    sents = _split_sentences(text)
    tail: list[str] = []
    total = 0
    for s in reversed(sents):
        t = estimate_tokens(s)
        if total + t > overlap_tokens:
            break
        tail.insert(0, s)
        total += t
    return " ".join(tail)


def _split_text_block(text: str, cfg: ChunkConfig) -> list[str]:
    """Split an oversized paragraph into ~target-size pieces on sentence boundaries, with overlap."""
    sents: list[str] = []
    for s in _split_sentences(text):
        sents.extend(_split_long_sentence(s, cfg.max_tokens) if estimate_tokens(s) > cfg.max_tokens else [s])
    pieces: list[str] = []
    cur: list[str] = []
    cur_t = 0
    for s in sents:
        t = estimate_tokens(s)
        if cur and cur_t + t > cfg.target_tokens:
            pieces.append(" ".join(cur))
            ov = _tail_overlap(" ".join(cur), cfg.overlap_tokens)
            cur = [ov] if ov and estimate_tokens(ov) + t <= cfg.max_tokens else []
            cur_t = estimate_tokens(ov) if cur else 0
        cur.append(s)
        cur_t += t
    if cur:
        pieces.append(" ".join(cur))
    return pieces


def _split_table_block(block: Block, cfg: ChunkConfig) -> list[str]:
    rows = block.rows or []
    if len(rows) < 2:
        return _split_text_block(block.text, cfg)
    header, body = rows[0], rows[1:]
    pieces: list[str] = []
    cur: list[list[str]] = []
    for r in body:
        candidate = rows_to_markdown([header] + cur + [r])
        if cur and estimate_tokens(candidate) > cfg.max_tokens:
            pieces.append(rows_to_markdown([header] + cur))
            cur = []
        cur.append(r)
    if cur:
        pieces.append(rows_to_markdown([header] + cur))
    return pieces


def _common_prefix(paths: list[tuple[str, ...]]) -> tuple[str, ...]:
    if not paths:
        return ()
    out: list[str] = []
    for parts in zip(*paths):
        if all(p == parts[0] for p in parts):
            out.append(parts[0])
        else:
            break
    return tuple(out)


class _Builder:
    def __init__(self, doc: ParsedDocument, cfg: ChunkConfig):
        self.doc = doc
        self.cfg = cfg
        self.chunks: list[Chunk] = []
        self.parts: list[tuple[str, str, tuple[str, ...]]] = []   # (kind, text, section path)
        self.tokens = 0
        self.page: int | None = None

    def add(self, kind: str, text: str, path: tuple[str, ...], page: int | None) -> None:
        if not self.parts:
            self.page = page
        self.parts.append((kind, text, path))
        self.tokens += estimate_tokens(text)

    def has_content(self) -> bool:
        return any(k != "heading" for k, _, _ in self.parts)

    def flush(self) -> str:
        """Emit the current chunk; returns its text (for overlap)."""
        if not self.has_content():
            self.parts.clear()
            self.tokens = 0
            return ""
        text = "\n\n".join(t for _, t, _ in self.parts).strip()
        content_paths = [p for k, _, p in self.parts if k != "heading"]
        section_path = _common_prefix(content_paths)
        kinds = {k for k, _, _ in self.parts if k != "heading"}
        kind = "table" if kinds == {"table"} else ("mixed" if "table" in kinds else "text")
        n_tok = estimate_tokens(text)
        if n_tok >= self.cfg.min_chunk_tokens or kind == "table":
            self._emit(text, " > ".join(section_path), kind, n_tok)
        self.parts.clear()
        self.tokens = 0
        return text

    def _emit(self, text: str, section: str, kind: str, n_tok: int) -> None:
        d = self.doc
        ordinal = len(self.chunks)
        score, patterns, suspicious = 0.0, [], False
        if self.cfg.detect_injection:
            from nexus.agent.safety import SUSPICIOUS_THRESHOLD, detect_injection

            score, patterns = detect_injection(text)
            suspicious = score >= SUSPICIOUS_THRESHOLD
        self.chunks.append(Chunk(
            chunk_id=f"{d.doc_id}:{ordinal:04d}",
            doc_id=d.doc_id,
            source_id=d.source_id,
            source_file=d.source_file,
            page=self.page,
            section=section,
            lang=detect_lang(text, default=d.lang),
            text=text,
            doc_type=d.doc_type,
            suspicious=suspicious,
            doc_title=d.title,
            ordinal=ordinal,
            kind=kind,  # type: ignore[arg-type]
            context_prefix=make_context_prefix(d.title, d.doc_type, section, self.page),
            n_tokens=n_tok,
            injection_score=score,
            injection_patterns=patterns,
        ))


def chunk_document(doc: ParsedDocument, cfg: ChunkConfig | None = None) -> list[Chunk]:
    cfg = cfg or ChunkConfig()
    b = _Builder(doc, cfg)
    stack: list[tuple[int, str]] = []

    def path() -> tuple[str, ...]:
        return tuple(t for _, t in stack)

    for blk in doc.blocks:
        # never cross a page boundary
        if b.parts and blk.page != b.page:
            b.flush()
        if blk.kind == "heading":
            level = blk.level if blk.level is not None else 1
            while stack and stack[-1][0] >= level:
                stack.pop()
            if b.has_content() and b.tokens >= cfg.min_tokens_before_heading_split:
                b.flush()
            stack.append((level, blk.text.strip()))
            b.add("heading", blk.text.strip(), path(), blk.page)
            continue

        cur_path = path()
        n = estimate_tokens(blk.text)
        if n > cfg.max_tokens:
            # oversized block: flush what we have (keeping pending headings), emit pieces
            if b.has_content():
                b.flush()
            pieces = _split_table_block(blk, cfg) if blk.kind == "table" else _split_text_block(blk.text, cfg)
            for i, piece in enumerate(pieces):
                b.add("table" if blk.kind == "table" else "paragraph", piece, cur_path, blk.page)
                if i < len(pieces) - 1:
                    b.flush()
            continue
        if b.has_content() and b.tokens + n > cfg.max_tokens:
            prev_text = b.flush()
            prev_path = cur_path
            if blk.kind not in ("table",) and prev_text:
                ov = _tail_overlap(prev_text.split("\n\n")[-1], cfg.overlap_tokens)
                if ov and estimate_tokens(ov) + n <= cfg.max_tokens and not ov.startswith("|"):
                    b.add("overlap", ov, prev_path, blk.page)
        b.add(blk.kind, blk.text, cur_path, blk.page)
    b.flush()
    return b.chunks
