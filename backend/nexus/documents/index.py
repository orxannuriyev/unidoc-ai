"""HybridIndex: BM25 (multilingual tokenizer) + dense cosine + Reciprocal Rank Fusion,
metadata filters, glossary query expansion (AZ <-> EN), optional cross-encoder rerank and a
corrective-retrieval helper.

Retrieval pipeline for ``search(query, k, filters)``::

    filters ─► candidate mask
    query ─► tokenize (+ glossary expansion) ─► BM25 ranks ┐
    query ─► embed ─► cosine vs chunk windows (max) ─► ranks ┼─► RRF ─► [rerank top-N] ─► Hits
                                                            ┘
Design choices (see eval_retrieval.py for measured numbers):

* Tokenizer: Azerbaijani-aware lowercasing, diacritic folding (``mühərrik`` == ``muherrik``),
  identifier handling (``PMP-204`` -> ``pmp204``, ``pmp``, ``204``; ``CMP07`` matches ``CMP-07``),
  AZ decimal comma (``7,4`` == ``7.4``), light suffix stripping for Azerbaijani agglutination
  (``nasosunun`` -> ``nasos``) and English inflection (``bearings`` -> ``bear``). The surface form
  is always indexed together with the stem so exact matches still score higher.
* Contextual retrieval: chunks are indexed as ``context_prefix + text`` (title, doc type, section
  path), citations use the original ``text``.
* Small-context embedding models (MiniLM: 128 word pieces) get multi-window chunk embeddings;
  a chunk's dense score is the max over its windows.
* RRF (k=60) fuses ranks, so BM25 and cosine scores never need calibration against each other.
* Index files: ``manifest.json``, ``chunks.jsonl``, ``dense.npy`` + ``dense_owner.npy``,
  ``glossary.json`` (optional). Everything is rebuilt per warehouse version.
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Literal, Protocol, Sequence

import numpy as np
from pydantic import BaseModel, Field

from nexus.core.evidence import EvidenceKind, EvidenceRef, SourceLocator

from .embeddings import EmbeddingProvider, EmbeddingUnavailable, NoEmbeddings, provider_from_spec
from .glossary import Glossary
from .parser import Chunk
from .textnorm import AZ_STRONG_CHARS, AZ_WEAK_CHARS, STOPWORDS, detect_lang, estimate_tokens, fold, repair_confusables

log = logging.getLogger(__name__)

INDEX_FORMAT_VERSION = 1
TOKENIZER_VERSION = 1
RRF_K = 60

# ---------------------------------------------------------------------------
# multilingual tokenizer
# ---------------------------------------------------------------------------
# Azerbaijani (agglutinative) stemming = fixed-prefix truncation ("F5"): for Turkish, truncating
# words to their first 5 letters performs on par with lemmatiser-based stemming in IR experiments
# (Can et al., JASIST 2008) and needs no lexicon. Suffix stripping without a lexicon was tried
# first and is ambiguous (nasos+u vs naso+su). Applied to folded tokens, so ı/i, ə/e etc. agree.
AZ_PREFIX_LEN = 5

_TOKEN_RE = re.compile(r"[^\W_]+(?:[-_./][^\W_]+)*", re.UNICODE)
_DEC_COMMA_RE = re.compile(r"(?<=\d),(?=\d)")


def az_stem(tok: str) -> str:
    """Azerbaijani light stem: first ``AZ_PREFIX_LEN`` letters of a folded token (F5 truncation)."""
    return tok[:AZ_PREFIX_LEN] if len(tok) > AZ_PREFIX_LEN else tok


def en_stem(tok: str) -> str:
    """Very light English stemming (plural, -ing, -ed, trailing -e)."""
    t = tok
    if len(t) > 4 and t.endswith("ies"):
        t = t[:-3] + "y"
    elif len(t) > 4 and t.endswith("sses"):
        t = t[:-2]
    elif len(t) > 3 and t.endswith("s") and not t.endswith(("ss", "us", "is")):
        t = t[:-1]
    if len(t) > 5 and t.endswith("ing"):
        t = t[:-3]
    elif len(t) > 4 and t.endswith("ed"):
        t = t[:-2]
    if len(t) > 4 and t.endswith("e"):
        t = t[:-1]
    if len(t) > 3 and t[-1] == t[-2] and t[-1] not in "aeiouls":
        t = t[:-1]
    return t


def tokenize(text: str, lang: str | None = None) -> list[str]:
    """Index/query tokens: folded surface forms + stems + identifier parts, stopwords removed.

    ``lang`` ('az'|'en'|'mixed'|None) selects which stemmer(s) run on ASCII-only words; words
    containing Azerbaijani letters are always AZ-stemmed.
    """
    if not text:
        return []
    original = _DEC_COMMA_RE.sub(".", repair_confusables(text))
    folded = fold(original)   # length preserving => spans map back to ``original``
    out: list[str] = []
    for m in _TOKEN_RE.finditer(folded):
        tok = m.group(0)
        if any(ch in "-_./" for ch in tok):
            parts = [p for p in re.split(r"[-_./]", tok) if p]
            if all(p.isdigit() for p in parts):           # number like 7.1 or a date
                out.append(tok)
                continue
            joined = "".join(parts)
            out.append(joined)
            for p in parts:
                if p not in STOPWORDS and (len(p) > 1 or p.isdigit()):
                    out.extend(_word_forms(p, original[m.start():m.end()], lang))
            continue
        if tok in STOPWORDS or (len(tok) == 1 and not tok.isdigit()):
            continue
        out.extend(_word_forms(tok, original[m.start():m.end()], lang))
    return out


def _word_forms(tok: str, orig: str, lang: str | None) -> list[str]:
    forms = [tok]
    if tok.isdigit() or any(ch.isdigit() for ch in tok):
        return forms
    has_az = any(c in AZ_STRONG_CHARS or c in AZ_WEAK_CHARS for c in orig.lower())
    stems: set[str] = set()
    if has_az or lang in ("az", "mixed", None):
        stems.add(az_stem(tok))
    if not has_az and lang in ("en", "mixed", None):
        stems.add(en_stem(tok))
    for s in stems:
        if s != tok and len(s) >= 3:
            forms.append(s)
    return forms


# ---------------------------------------------------------------------------
# models
# ---------------------------------------------------------------------------
class SearchFilters(BaseModel):
    """Metadata filters (all optional, AND-combined; list values are OR-ed)."""
    doc_type: str | list[str] | None = None
    lang: str | list[str] | None = None
    source_file: str | list[str] | None = None
    doc_id: str | list[str] | None = None
    source_id: str | list[str] | None = None
    page: int | None = None
    page_range: tuple[int, int] | None = None
    entity: str | list[str] | None = Field(default=None, description="graph node id 'Class:id' or bare id/alias mentioned in the chunk")
    exclude_suspicious: bool = False

    def is_empty(self) -> bool:
        return not any(v not in (None, False) for v in self.model_dump().values())


class Hit(BaseModel):
    chunk: Chunk
    score: float = Field(description="fused (RRF) score, or rerank score when reranked")
    rank: int = 0
    bm25_rank: int | None = None
    dense_rank: int | None = None
    bm25_score: float | None = None
    dense_score: float | None = None
    rerank_score: float | None = None
    matched_terms: list[str] = Field(default_factory=list)


class RetrievalAssessment(BaseModel):
    confident: bool
    action: Literal["ok", "expand_query", "relax_filters", "reformulate", "insufficient"] = "ok"
    reasons: list[str] = Field(default_factory=list)
    top_dense: float | None = None
    term_coverage: float = 0.0
    oov_rate: float = 0.0
    agreement: float | None = None


class RetrievalAttempt(BaseModel):
    query: str
    filters: dict[str, Any] = Field(default_factory=dict)
    expanded_terms: list[str] = Field(default_factory=list)
    n_hits: int = 0
    assessment: RetrievalAssessment | None = None
    elapsed_ms: float = 0.0


class RetrievalResult(BaseModel):
    query: str
    hits: list[Hit]
    assessment: RetrievalAssessment
    attempts: list[RetrievalAttempt] = Field(default_factory=list)
    insufficient: bool = False
    warnings: list[str] = Field(default_factory=list)


class Reranker(Protocol):
    name: str

    def score(self, query: str, texts: Sequence[str]) -> list[float]: ...


class FastEmbedReranker:
    """Cross-encoder reranker via fastembed (ONNX, CPU). Default: multilingual BGE-reranker-v2-m3 INT8."""

    def __init__(self, model: str = "BAAI/bge-reranker-v2-m3-int8", *, cache_dir: Path | None = None,
                 model_path: Path | None = None, max_chars: int = 1500, threads: int | None = None) -> None:
        self.name = model
        self.cache_dir = cache_dir
        self.model_path = model_path   # local directory with the ONNX + tokenizer files (offline use)
        self.max_chars = max_chars
        self.threads = threads
        self._m: Any = None

    def _load(self) -> Any:
        if self._m is None:
            from fastembed.rerank.cross_encoder import TextCrossEncoder

            kw: dict[str, Any] = {}
            if self.cache_dir:
                kw["cache_dir"] = str(self.cache_dir)
            if self.threads:
                kw["threads"] = self.threads
            if self.model_path:
                kw["specific_model_path"] = str(self.model_path)
            self._m = TextCrossEncoder(self.name, **kw)
        return self._m

    def score(self, query: str, texts: Sequence[str]) -> list[float]:
        m = self._load()
        return [float(s) for s in m.rerank(query, [t[: self.max_chars] for t in texts])]


# ---------------------------------------------------------------------------
# glossary expansion
# ---------------------------------------------------------------------------
@dataclass
class _GlossaryMatcher:
    entries: list[tuple[list[str], str, list[str]]] = field(default_factory=list)  # (stem seq, term, equivalents)

    @classmethod
    def build(cls, glossary: Glossary | None) -> "_GlossaryMatcher":
        m = cls()
        for term, eqs in (glossary or {}).items():
            seq = _stem_seq(term)
            if seq:
                m.entries.append((seq, term, list(eqs)))
        m.entries.sort(key=lambda e: -len(e[0]))
        return m

    def expand(self, query: str) -> list[str]:
        q = _stem_seq(query)
        if not q:
            return []
        added: list[str] = []
        used = [False] * len(q)
        for seq, _term, eqs in self.entries:
            n = len(seq)
            for i in range(len(q) - n + 1):
                if q[i:i + n] == seq and not all(used[i:i + n]):
                    for j in range(i, i + n):
                        used[j] = True
                    for e in eqs:
                        if e not in added:
                            added.append(e)
                    break
        return added


def _stem_seq(text: str) -> list[str]:
    """Canonical per-word key used to match glossary terms regardless of inflection/diacritics."""
    out = []
    for w in re.findall(r"[^\W\d_]+", fold(repair_confusables(text))):
        if w in STOPWORDS:
            continue
        out.append(az_stem(en_stem(w)) if len(w) > 3 else w)
    return out


# ---------------------------------------------------------------------------
# the index
# ---------------------------------------------------------------------------
def _as_list(v: Any) -> list[str] | None:
    if v is None:
        return None
    return [str(x) for x in (v if isinstance(v, (list, tuple, set)) else [v])]


def _window_texts(chunk: Chunk, max_tokens: int) -> list[str]:
    """Split a chunk into overlapping windows that fit the embedding model's input limit.

    ``estimate_tokens`` undercounts word pieces for Azerbaijani/multilingual tokenizers, so the
    window budget is 60% of the model limit, minus the short context header.
    """
    header = f"{chunk.doc_title} | {chunk.section}".strip(" |")[:160]
    budget = max(32, int(max_tokens * 0.6) - estimate_tokens(header))
    words = chunk.text.split()
    if estimate_tokens(chunk.text) <= budget:
        return [f"{header}\n{chunk.text}" if header else chunk.text]
    windows: list[str] = []
    i = 0
    while i < len(words):
        cur: list[str] = []
        j = i
        while j < len(words) and estimate_tokens(" ".join(cur + [words[j]])) <= budget:
            cur.append(words[j])
            j += 1
        if not cur:  # single giant token
            cur, j = [words[i]], i + 1
        windows.append(f"{header}\n{' '.join(cur)}" if header else " ".join(cur))
        if j >= len(words):
            break
        i = max(i + 1, j - max(1, len(cur) // 4))  # 25% overlap
    return windows


def _make_bm25(tokens: list[list[str]]) -> Any:
    """BM25 (k1=1.2, b=0.75) with the non-negative IDF ``ln(1 + (N - n + 0.5) / (n + 0.5))`` (Lucene).

    rank_bm25's Okapi IDF ``ln((N - n + 0.5) / (n + 0.5))`` is <= 0 for every term that occurs in at
    least half of the documents. On tiny corpora (one or two documents, e.g. a fresh upload) every
    query term then scores <= 0 and ``search`` returned no hits at all when dense embeddings were
    unavailable. The Lucene form keeps the same ordering by document frequency but is always > 0.
    """
    import math

    from rank_bm25 import BM25Okapi

    class _NonNegativeIdfBM25(BM25Okapi):
        def _calc_idf(self, nd: dict[str, int]) -> None:
            n_docs = self.corpus_size
            for word, freq in nd.items():
                self.idf[word] = math.log(1.0 + (n_docs - freq + 0.5) / (freq + 0.5))
            self.average_idf = sum(self.idf.values()) / len(self.idf) if self.idf else 0.0

    return _NonNegativeIdfBM25(tokens, k1=1.2, b=0.75)


class HybridIndex:
    """In-memory hybrid index over ``Chunk``s; persisted to a directory per warehouse version."""

    def __init__(
        self,
        chunks: Sequence[Chunk],
        *,
        embedder: EmbeddingProvider | None = None,
        dense: np.ndarray | None = None,
        dense_owner: np.ndarray | None = None,
        glossary: Glossary | None = None,
        reranker: Reranker | None = None,
        warnings: list[str] | None = None,
    ) -> None:
        self.chunks: list[Chunk] = list(chunks)
        self.embedder: EmbeddingProvider = embedder or NoEmbeddings()
        self.glossary: Glossary = dict(glossary or {})
        self._gloss = _GlossaryMatcher.build(self.glossary)
        self.reranker = reranker
        self.warnings: list[str] = list(warnings or [])
        self._tokens = [tokenize(c.index_text, c.lang) for c in self.chunks]
        self._token_sets = [set(t) for t in self._tokens]
        # rank_bm25 divides by the average document length: needs at least one non-empty document
        self._bm25 = _make_bm25(self._tokens) if any(self._tokens) else None
        self._dense = dense
        self._owner = dense_owner
        self._fold_text = [fold(repair_confusables(c.text)) for c in self.chunks]
        self._by_id = {c.chunk_id: i for i, c in enumerate(self.chunks)}

    # ---------------- construction ----------------
    @classmethod
    def build(cls, chunks: Sequence[Chunk], *, embedder: EmbeddingProvider | None = None,
              glossary: Glossary | None = None, reranker: Reranker | None = None) -> "HybridIndex":
        warnings: list[str] = []
        dense = owner = None
        emb = embedder or NoEmbeddings()
        if chunks and emb.available and not isinstance(emb, NoEmbeddings):
            texts: list[str] = []
            owners: list[int] = []
            for i, c in enumerate(chunks):
                for w in _window_texts(c, emb.max_input_tokens):
                    texts.append(w)
                    owners.append(i)
            try:
                dense = emb.embed_documents(texts)
                owner = np.asarray(owners, dtype=np.int32)
            except EmbeddingUnavailable as e:
                warnings.append(f"dense embeddings unavailable, BM25 only: {e}")
                emb = NoEmbeddings()
        elif not emb.available or isinstance(emb, NoEmbeddings):
            warnings.append("no embedding provider: BM25-only retrieval")
            emb = NoEmbeddings()
        return cls(chunks, embedder=emb, dense=dense, dense_owner=owner, glossary=glossary,
                   reranker=reranker, warnings=warnings)

    @property
    def has_dense(self) -> bool:
        return self._dense is not None and self._owner is not None and self.embedder.available

    def __len__(self) -> int:
        return len(self.chunks)

    def get(self, chunk_id: str) -> Chunk | None:
        i = self._by_id.get(chunk_id)
        return self.chunks[i] if i is not None else None

    # ---------------- persistence ----------------
    def save(self, out_dir: Path) -> Path:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        manifest = {
            "format_version": INDEX_FORMAT_VERSION,
            "tokenizer_version": TOKENIZER_VERSION,
            "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "n_chunks": len(self.chunks),
            "n_docs": len({c.doc_id for c in self.chunks}),
            "embedding": self.embedder.spec() if self.has_dense else None,
            "n_dense_windows": int(self._dense.shape[0]) if self._dense is not None else 0,
            "has_glossary": bool(self.glossary),
            "warnings": self.warnings,
        }
        _atomic_write(out / "chunks.jsonl", "".join(c.model_dump_json() + "\n" for c in self.chunks))
        if self.has_dense:
            assert self._dense is not None and self._owner is not None
            _atomic_npy(out / "dense.npy", self._dense.astype(np.float32))
            _atomic_npy(out / "dense_owner.npy", self._owner.astype(np.int32))
        else:
            for f in ("dense.npy", "dense_owner.npy"):
                (out / f).unlink(missing_ok=True)
        if self.glossary:
            _atomic_write(out / "glossary.json", json.dumps(self.glossary, ensure_ascii=False, indent=0))
        _atomic_write(out / "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))  # last = commit
        return out

    @classmethod
    def load(cls, out_dir: Path, *, embedder: EmbeddingProvider | None = None, settings: Any = None,
             glossary: Glossary | None = None, reranker: Reranker | None = None) -> "HybridIndex":
        d = Path(out_dir)
        manifest = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
        if manifest.get("format_version") != INDEX_FORMAT_VERSION:
            raise ValueError(f"unsupported index format {manifest.get('format_version')}")
        chunks = [Chunk.model_validate_json(line) for line in (d / "chunks.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
        warnings: list[str] = []
        spec = manifest.get("embedding")
        dense = owner = None
        emb: EmbeddingProvider = NoEmbeddings()
        if spec and (d / "dense.npy").exists():
            emb = embedder if embedder is not None else provider_from_spec(spec, settings)
            if emb.available and emb.provider == spec.get("provider") and emb.model == spec.get("model"):
                dense = np.load(d / "dense.npy")
                owner = np.load(d / "dense_owner.npy")
            else:
                warnings.append(f"index vectors were built with {spec}; provider {emb.model_id} is incompatible/unavailable -> BM25 only")
                emb = NoEmbeddings()
        if glossary is None and (d / "glossary.json").exists():
            glossary = json.loads((d / "glossary.json").read_text(encoding="utf-8"))
        return cls(chunks, embedder=emb, dense=dense, dense_owner=owner, glossary=glossary,
                   reranker=reranker, warnings=warnings)

    # ---------------- filtering ----------------
    def _mask(self, filters: SearchFilters | dict[str, Any] | None) -> np.ndarray:
        n = len(self.chunks)
        mask = np.ones(n, dtype=bool)
        if not filters:
            return mask
        f = filters if isinstance(filters, SearchFilters) else SearchFilters.model_validate(filters)
        doc_types = _as_list(f.doc_type)
        langs = _as_list(f.lang)
        files = [x.lower() for x in _as_list(f.source_file) or []]
        doc_ids = _as_list(f.doc_id)
        src_ids = _as_list(f.source_id)
        ents = _as_list(f.entity)
        ent_res = []
        for e in ents or []:
            bare = e.split(":", 1)[1] if ":" in e and not e.lower().startswith(("http:", "https:")) else e
            parts = [re.escape(p) for p in re.split(r"[\s\-_./]+", fold(bare)) if p]
            if parts:
                ent_res.append((e.lower(), bare.lower(), re.compile(r"(?<![\w])" + r"[\s\-_./]*".join(parts) + r"(?![\w])")))
        for i, c in enumerate(self.chunks):
            ok = True
            if doc_types and c.doc_type not in doc_types:
                ok = False
            elif langs and c.lang not in langs and not (c.lang == "mixed" and any(l in ("az", "en") for l in langs)):
                ok = False
            elif files and c.source_file.lower() not in files:
                ok = False
            elif doc_ids and c.doc_id not in doc_ids:
                ok = False
            elif src_ids and c.source_id not in src_ids:
                ok = False
            elif f.page is not None and c.page != f.page:
                ok = False
            elif f.page_range is not None and (c.page is None or not (f.page_range[0] <= c.page <= f.page_range[1])):
                ok = False
            elif f.exclude_suspicious and c.suspicious:
                ok = False
            elif ent_res:
                ments = {m.lower() for m in c.mentions} | {m.split(":", 1)[-1].lower() for m in c.mentions}
                ok = any(full in ments or bare in ments or rx.search(self._fold_text[i]) for full, bare, rx in ent_res)
            mask[i] = ok
        return mask

    # ---------------- search ----------------
    def expand_query(self, query: str) -> list[str]:
        return self._gloss.expand(query) if self.glossary else []

    def search(
        self,
        query: str,
        k: int = 8,
        filters: SearchFilters | dict[str, Any] | None = None,
        *,
        mode: Literal["hybrid", "bm25", "dense"] = "hybrid",
        expand: bool = True,
        rerank: bool | None = None,
        candidate_k: int = 50,
        rerank_k: int = 20,
        extra_terms: Sequence[str] = (),
        rrf_weights: tuple[float, float] = (1.0, 1.0),
    ) -> list[Hit]:
        """Top-``k`` hits. ``rerank=None`` uses the reranker if one is configured.

        ``rrf_weights`` = (bm25, dense) multipliers of the reciprocal-rank terms.
        ``extra_terms`` are added to the BM25 query (e.g. an LLM translation of the query).
        """
        if not self.chunks or not query.strip():
            return []
        mask = self._mask(filters)
        if not mask.any():
            return []
        qlang = detect_lang(query, default="en")
        expansions = list(extra_terms) + (self.expand_query(query) if expand else [])
        q_tokens = tokenize(query, "mixed" if qlang == "mixed" else None)
        exp_tokens = [t for e in expansions for t in tokenize(e, None)]
        bm25_rank: dict[int, int] = {}
        bm25_score: dict[int, float] = {}
        dense_rank: dict[int, int] = {}
        dense_score: dict[int, float] = {}

        if mode in ("hybrid", "bm25") and self._bm25 is not None:
            all_q = q_tokens + exp_tokens
            if all_q:
                scores = np.asarray(self._bm25.get_scores(all_q), dtype=np.float64)
                scores[~mask] = -np.inf
                order = np.argsort(-scores, kind="stable")
                r = 0
                for idx in order[:candidate_k]:
                    if not np.isfinite(scores[idx]) or scores[idx] <= 0:
                        break
                    r += 1
                    bm25_rank[int(idx)] = r
                    bm25_score[int(idx)] = float(scores[idx])

        if mode in ("hybrid", "dense") and self.has_dense:
            try:
                sims = self._chunk_sims(query)
                sims[~mask] = -np.inf
                order = np.argsort(-sims, kind="stable")
                for r, idx in enumerate(order[:candidate_k], start=1):
                    if not np.isfinite(sims[idx]):
                        break
                    dense_rank[int(idx)] = r
                    dense_score[int(idx)] = float(sims[idx])
            except EmbeddingUnavailable as e:
                self.warnings.append(f"query embedding failed: {e}")

        fused: dict[int, float] = {}
        wb, wd = rrf_weights
        for idx, r in bm25_rank.items():
            fused[idx] = fused.get(idx, 0.0) + wb / (RRF_K + r)
        for idx, r in dense_rank.items():
            fused[idx] = fused.get(idx, 0.0) + wd / (RRF_K + r)
        ranked = sorted(fused, key=lambda i: (-fused[i], bm25_rank.get(i, 10**6), i))[:candidate_k]

        q_set = set(q_tokens) | set(exp_tokens)
        hits = [
            Hit(
                chunk=self.chunks[i], score=round(fused[i], 6), bm25_rank=bm25_rank.get(i), dense_rank=dense_rank.get(i),
                bm25_score=round(bm25_score[i], 4) if i in bm25_score else None,
                dense_score=round(dense_score[i], 4) if i in dense_score else None,
                matched_terms=sorted(q_set & self._token_sets[i]),
            )
            for i in ranked
        ]
        use_rr = self.reranker is not None if rerank is None else (rerank and self.reranker is not None)
        if use_rr and hits:
            assert self.reranker is not None
            head = hits[:rerank_k]
            try:
                rs = self.reranker.score(query, [h.chunk.index_text for h in head])
                for h, s in zip(head, rs):
                    h.rerank_score = round(float(s), 4)
                    h.score = round(float(s), 6)
                head.sort(key=lambda h: -(h.rerank_score or -1e9))
                hits = head + hits[rerank_k:]
            except Exception as e:  # reranker failure must not break retrieval
                self.warnings.append(f"rerank failed: {type(e).__name__}: {e}")
        hits = hits[:k]
        for r, h in enumerate(hits, start=1):
            h.rank = r
        return hits

    def _chunk_sims(self, query: str) -> np.ndarray:
        assert self._dense is not None and self._owner is not None
        q = self.embedder.embed_query(query)
        win = self._dense @ q
        sims = np.full(len(self.chunks), -np.inf, dtype=np.float64)
        np.maximum.at(sims, self._owner, win.astype(np.float64))
        return sims

    # ---------------- corrective retrieval ----------------
    def query_signals(self, query: str, hits: Sequence[Hit]) -> dict[str, float]:
        """Lexical evidence signals for ``query`` against the corpus and the top hits.

        * ``oov`` — share of the query's content words that occur NOWHERE in the corpus (in any
          form, or via a glossary equivalent). High OOV means the key concepts are absent.
        * ``coverage`` — IDF-weighted share of query tokens present in the best of the top-3 hits
          (rare, specific terms count more than generic ones like "inspection"); computed for the
          original query and for its glossary translation, the larger one counts.
        """
        vocab = self._bm25.idf if self._bm25 is not None else {}
        max_idf = max(vocab.values(), default=1.0)
        n_words = n_oov = 0
        for w in re.findall(r"[^\W_]+(?:[-_./][^\W_]+)*", query):
            forms = tokenize(w)
            if not forms or all(f.isdigit() for f in forms):
                continue
            n_words += 1
            if any(f in vocab for f in forms):
                continue
            alt = [t for e in self.expand_query(w) for t in tokenize(e)]
            if not any(t in vocab for t in alt):
                n_oov += 1

        def cov_of(tokens: set[str]) -> float:
            if not tokens:
                return 0.0
            weights = {t: max(float(vocab.get(t, max_idf)), 0.05) for t in tokens}
            total = sum(weights.values()) or 1.0
            best = 0.0
            for h in hits[:3]:
                i = self._by_id.get(h.chunk.chunk_id)
                if i is not None:
                    best = max(best, sum(weights[t] for t in tokens & self._token_sets[i]) / total)
            return best

        qt = {t for t in tokenize(query) if not t.isdigit()}
        xt = {t for e in self.expand_query(query) for t in tokenize(e) if not t.isdigit()}
        ids = {t for t in qt if any(ch.isdigit() for ch in t)}   # identifiers stay required
        cov = max(cov_of(qt), cov_of(xt | ids) if xt else 0.0)
        return {"oov": n_oov / n_words if n_words else 0.0, "coverage": cov}

    def assess(self, query: str, hits: Sequence[Hit], *, weak_similarity: float | None = None,
               strong_similarity: float | None = None, min_coverage: float = 0.34,
               max_oov: float = 0.7) -> RetrievalAssessment:
        """Judge whether retrieval looks reliable enough to answer from (corrective-RAG gate).

        Not confident when (a) most query words are unknown to the corpus (OOV >= ``max_oov``) and
        no hit is semantically strong, or (b) the IDF-weighted term coverage of the top hits is low
        and the best dense similarity is weak. A strong dense match keeps cross-lingual queries
        (no shared words) confident. Thresholds were set on the small fixture eval
        (see eval_retrieval.py) and must be re-validated on real data / other embedding models.
        """
        if not hits:
            return RetrievalAssessment(confident=False, action="reformulate", reasons=["no hits"])
        sig = self.query_signals(query, hits)
        cov, oov = sig["coverage"], sig["oov"]
        top_dense = max((h.dense_score for h in hits[:5] if h.dense_score is not None), default=None)
        agreement = None
        if self.has_dense:
            top5 = hits[:5]
            both = sum(1 for h in top5 if h.bm25_rank is not None and h.bm25_rank <= 10 and h.dense_rank is not None and h.dense_rank <= 10)
            agreement = round(both / max(1, len(top5)), 3)
        weak = self.embedder.weak_similarity if weak_similarity is None else weak_similarity
        strong = getattr(self.embedder, "strong_similarity", 0.6) if strong_similarity is None else strong_similarity
        dense_weak = top_dense is None or top_dense < weak
        dense_strong = top_dense is not None and top_dense >= strong
        reasons: list[str] = []
        if oov >= max_oov:
            reasons.append(f"{oov:.0%} of query words do not occur in any document")
        if cov < min_coverage:
            reasons.append(f"low IDF-weighted term coverage ({cov:.2f})")
        if top_dense is not None and dense_weak:
            reasons.append(f"weak semantic similarity (top cosine {top_dense:.2f} < {weak:.2f})")
        if agreement == 0:
            reasons.append("BM25 and dense rankings disagree")
        not_confident = (oov >= max_oov and not dense_strong) or (cov < min_coverage and dense_weak)
        action: Any = "ok"
        if not_confident:
            action = "reformulate" if oov >= max_oov else "expand_query"
        return RetrievalAssessment(confident=not not_confident, action=action, reasons=reasons,
                                   top_dense=None if top_dense is None else round(top_dense, 4),
                                   term_coverage=round(cov, 3), oov_rate=round(oov, 3), agreement=agreement)

    def retrieve(
        self,
        query: str,
        k: int = 8,
        filters: SearchFilters | dict[str, Any] | None = None,
        *,
        reformulate: Callable[[str, RetrievalAssessment], str | None] | None = None,
        rerank: bool | None = None,
    ) -> RetrievalResult:
        """Corrective retrieval: search -> assess -> (relax filters | caller reformulation) -> fuse.

        ``reformulate`` is an optional callback (e.g. an LLM rewriting the query or translating it);
        it is called at most once. If confidence stays low, ``insufficient=True`` so the caller can
        abstain instead of answering from weak evidence.
        """
        attempts: list[RetrievalAttempt] = []
        fdict = (filters.model_dump(exclude_none=True) if isinstance(filters, SearchFilters) else dict(filters or {}))

        def run(q: str, f: dict[str, Any]) -> list[Hit]:
            t0 = time.perf_counter()
            hs = self.search(q, k=max(k, 10), filters=f or None, rerank=rerank)
            a = self.assess(q, hs)
            attempts.append(RetrievalAttempt(query=q, filters=f, expanded_terms=self.expand_query(q), n_hits=len(hs),
                                             assessment=a, elapsed_ms=round((time.perf_counter() - t0) * 1000, 1)))
            return hs

        pools: list[list[Hit]] = [run(query, fdict)]
        assessment = attempts[-1].assessment
        assert assessment is not None
        if not assessment.confident:
            relaxed = {kk: v for kk, v in fdict.items() if kk not in ("lang", "doc_type", "page", "page_range")}
            if relaxed != fdict:
                pools.append(run(query, relaxed))
                assessment = attempts[-1].assessment or assessment
        if assessment and not assessment.confident and reformulate is not None:
            try:
                q2 = reformulate(query, assessment)
            except Exception as e:  # LLM failure must not break retrieval
                q2 = None
                log.warning("reformulation failed: %s", e)
            if q2 and q2.strip() and q2.strip() != query.strip():
                pools.append(run(q2.strip(), fdict))
        hits = _fuse_pools(pools, k) if len(pools) > 1 else pools[0][:k]
        best = max((a.assessment for a in attempts if a.assessment), key=lambda a: (a.confident, a.term_coverage, a.top_dense or 0))
        return RetrievalResult(query=query, hits=hits, assessment=best, attempts=attempts,
                               insufficient=not best.confident, warnings=list(self.warnings))


def _fuse_pools(pools: list[list[Hit]], k: int) -> list[Hit]:
    score: dict[str, float] = {}
    keep: dict[str, Hit] = {}
    for pool in pools:
        for r, h in enumerate(pool, start=1):
            cid = h.chunk.chunk_id
            score[cid] = score.get(cid, 0.0) + 1.0 / (RRF_K + r)
            keep.setdefault(cid, h)
    out = sorted(keep.values(), key=lambda h: -score[h.chunk.chunk_id])[:k]
    for r, h in enumerate(out, start=1):
        h.rank = r
    return out


# ---------------------------------------------------------------------------
# build / load helpers + evidence
# ---------------------------------------------------------------------------
def build_index(
    chunks: Iterable[Chunk],
    out_dir: Path | None = None,
    *,
    embedder: EmbeddingProvider | None = None,
    settings: Any = None,
    glossary: Glossary | None = None,
    reranker: Reranker | None = None,
) -> HybridIndex:
    """Build (and, if ``out_dir`` is given, persist) a HybridIndex.

    ``embedder=None`` resolves the provider from settings (``NEXUS_EMBEDDING_PROVIDER``).
    """
    if embedder is None:
        from .embeddings import get_embedding_provider

        embedder = get_embedding_provider(settings)
    idx = HybridIndex.build(list(chunks), embedder=embedder, glossary=glossary, reranker=reranker)
    if out_dir is not None:
        idx.save(out_dir)
    return idx


def best_excerpt(text: str, query: str, max_chars: int = 480) -> str:
    """The passage of ``text`` (verbatim) that best covers the query terms, <= max_chars."""
    if len(text) <= max_chars:
        return text
    qt = set(tokenize(query))
    units = [u for u in re.split(r"(?<=[.!?])\s+|\n+", text) if u.strip()]
    if not units:
        return text[:max_chars]
    scores = [len(qt & set(tokenize(u))) for u in units]
    best_i = int(np.argmax(scores)) if qt else 0
    lo = hi = best_i
    out = units[best_i]
    while True:
        grew = False
        if hi + 1 < len(units) and len(out) + 1 + len(units[hi + 1]) <= max_chars:
            hi += 1
            out = out + " " + units[hi]
            grew = True
        if lo - 1 >= 0 and len(out) + 1 + len(units[lo - 1]) <= max_chars:
            lo -= 1
            out = units[lo] + " " + out
            grew = True
        if not grew:
            break
    if len(out) > max_chars:
        out = out[: max_chars - 1].rstrip() + "…"
    return out


def hit_to_evidence(hit: Hit, evidence_id: str = "E1", *, query: str | None = None,
                    warehouse_version: str | None = None, tool: str = "document_search") -> EvidenceRef:
    """EvidenceRef(kind=document) pointing at the original file / page / section of a hit."""
    c = hit.chunk
    title = c.citation()
    if c.suspicious:
        title += " [UNTRUSTED: contains instruction-like text]"
    return EvidenceRef(
        id=evidence_id,
        kind=EvidenceKind.document,
        title=title,
        locators=[SourceLocator(source_id=c.source_id, source_file=c.source_file, page=c.page, section=c.section or None)],
        excerpt=best_excerpt(c.text, query or ""),
        preview=[{
            "chunk_id": c.chunk_id, "doc_id": c.doc_id, "doc_title": c.doc_title, "doc_type": c.doc_type,
            "lang": c.lang, "score": hit.score, "bm25_rank": hit.bm25_rank, "dense_rank": hit.dense_rank,
            "rerank_score": hit.rerank_score, "suspicious": c.suspicious,
            "injection_patterns": c.injection_patterns,
        }],
        warehouse_version=warehouse_version,
        tool=tool,
        flags=["untrusted_instructions"] if c.suspicious else [],
    )


def _atomic_write(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def _atomic_npy(path: Path, arr: np.ndarray) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".npy")
    os.close(fd)
    np.save(tmp, arr)
    os.replace(tmp, path)


__all__ = [
    "HybridIndex", "Hit", "SearchFilters", "RetrievalAssessment", "RetrievalResult", "RetrievalAttempt",
    "Reranker", "FastEmbedReranker", "build_index", "hit_to_evidence", "best_excerpt", "tokenize",
    "az_stem", "en_stem", "RRF_K",
]
