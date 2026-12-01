"""Retrieval evaluation: recall@k / hit@k / MRR + latency for BM25, dense, hybrid (RRF), with and
without glossary expansion and cross-encoder rerank.

Usage (from ``backend/``)::

    ../.venv/bin/python -m nexus.documents.eval_retrieval                      # fixture corpus
    ../.venv/bin/python -m nexus.documents.eval_retrieval --rerank             # + reranker config
    ../.venv/bin/python -m nexus.documents.eval_retrieval --corpus DIR --queries FILE.json --json out.json

Query file format: ``{"queries": [{"id", "cat", "query", "relevant": [{"file", "contains", "page"?}]}]}``.
A chunk is relevant when its file matches, its folded text contains the folded anchor and (if
given) its page matches. Labels are anchors, not chunk ids, so they survive chunking changes.
All numbers printed are measured on the given corpus; nothing is estimated.
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .embeddings import EmbeddingProvider, NoEmbeddings, make_provider
from .glossary import default_industrial_glossary, glossary_from_canonical_schema, merge_glossaries
from .index import FastEmbedReranker, HybridIndex
from .parser import SUPPORTED_EXTENSIONS, Chunk, parse_document
from .textnorm import fold, repair_confusables

_DEFAULT_CORPUS = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "docs"


@dataclass
class ConfigResult:
    name: str
    hit_at_k: float
    recall_at_k: float
    mrr: float
    by_cat: dict[str, dict[str, float]]
    latency_ms_mean: float
    latency_ms_p95: float
    failures: list[str] = field(default_factory=list)


def load_corpus(corpus: Path) -> list[Chunk]:
    chunks: list[Chunk] = []
    for f in sorted(corpus.iterdir()):
        if f.suffix.lower() in SUPPORTED_EXTENSIONS and f.is_file():
            chunks.extend(parse_document(f, source_id=f"src-{f.stem}"))
    return chunks


def relevant_ids(chunks: list[Chunk], rel: list[dict[str, Any]]) -> set[str]:
    out: set[str] = set()
    for r in rel:
        anchor = fold(repair_confusables(r["contains"]))
        for c in chunks:
            if c.source_file != r["file"]:
                continue
            if r.get("page") is not None and c.page != r["page"]:
                continue
            if anchor in fold(repair_confusables(c.text)):
                out.add(c.chunk_id)
    return out


def evaluate(index: HybridIndex, queries: list[dict[str, Any]], *, name: str, k: int = 5, **search_kw: Any) -> ConfigResult:
    hits_at_k: list[float] = []
    recalls: list[float] = []
    rr: list[float] = []
    lat: list[float] = []
    cats: dict[str, list[tuple[float, float]]] = {}
    failures: list[str] = []
    for q in queries:
        rel = q["_rel"]
        t0 = time.perf_counter()
        hits = index.search(q["query"], k=max(k, 10), **search_kw)
        lat.append((time.perf_counter() - t0) * 1000)
        ids = [h.chunk.chunk_id for h in hits]
        topk = set(ids[:k])
        hit = 1.0 if rel & topk else 0.0
        recall = len(rel & topk) / len(rel) if rel else 0.0
        first = next((i for i, cid in enumerate(ids[:10], start=1) if cid in rel), None)
        r = 1.0 / first if first else 0.0
        hits_at_k.append(hit)
        recalls.append(recall)
        rr.append(r)
        cats.setdefault(q.get("cat", "all"), []).append((hit, r))
        if not hit:
            failures.append(q["id"])
    lat_sorted = sorted(lat)
    p95 = lat_sorted[min(len(lat_sorted) - 1, int(round(0.95 * (len(lat_sorted) - 1))))] if lat_sorted else 0.0
    return ConfigResult(
        name=name,
        hit_at_k=round(statistics.mean(hits_at_k), 3),
        recall_at_k=round(statistics.mean(recalls), 3),
        mrr=round(statistics.mean(rr), 3),
        by_cat={c: {"hit": round(statistics.mean(h for h, _ in v), 3), "mrr": round(statistics.mean(m for _, m in v), 3), "n": len(v)}
                for c, v in sorted(cats.items())},
        latency_ms_mean=round(statistics.mean(lat), 1),
        latency_ms_p95=round(p95, 1),
        failures=failures,
    )


def evaluate_assessment(index: HybridIndex, queries: list[dict[str, Any]], negatives: list[str]) -> dict[str, Any]:
    """How well ``HybridIndex.assess`` separates answerable queries from unanswerable ones."""
    pos = [index.assess(q["query"], index.search(q["query"], k=10)) for q in queries]
    neg = [index.assess(q, index.search(q, k=10)) for q in negatives]

    def dense(xs: list[Any]) -> list[float]:
        return sorted(round(a.top_dense, 3) for a in xs if a.top_dense is not None)

    return {
        "answerable_confident_rate": round(sum(a.confident for a in pos) / max(1, len(pos)), 3),
        "unanswerable_flagged_rate": round(sum(not a.confident for a in neg) / max(1, len(neg)), 3) if neg else None,
        "n_answerable": len(pos), "n_unanswerable": len(neg),
        "answerable_not_confident": [q["id"] for q, a in zip(queries, pos) if not a.confident],
        "unanswerable_confident": [q for q, a in zip(negatives, neg) if a.confident],
        "top_dense_answerable": dense(pos), "top_dense_unanswerable": dense(neg),
    }


def run(corpus: Path, queries_path: Path, *, with_rerank: bool, embedder: EmbeddingProvider | None = None,
        k: int = 5, rerank_model: str = "BAAI/bge-reranker-v2-m3-int8") -> dict[str, Any]:
    t0 = time.perf_counter()
    chunks = load_corpus(corpus)
    parse_ms = (time.perf_counter() - t0) * 1000
    qs = json.loads(queries_path.read_text(encoding="utf-8"))["queries"]
    for q in qs:
        q["_rel"] = relevant_ids(chunks, q["relevant"])
    unlabeled = [q["id"] for q in qs if not q["_rel"]]

    if embedder is None:
        from nexus.core.config import get_settings

        embedder = make_provider("local", get_settings(), cache=False)
    schema_gloss = glossary_from_canonical_schema()
    gloss = merge_glossaries(default_industrial_glossary(), schema_gloss)

    t0 = time.perf_counter()
    idx = HybridIndex.build(chunks, embedder=embedder, glossary=gloss)
    build_ms = (time.perf_counter() - t0) * 1000
    idx.search("warm up", k=1)  # load model / first-call overhead excluded from latency

    results: list[ConfigResult] = [
        evaluate(idx, qs, name="bm25", k=k, mode="bm25", expand=False),
        evaluate(idx, qs, name="bm25+glossary", k=k, mode="bm25", expand=True),
    ]
    if idx.has_dense:
        results += [
            evaluate(idx, qs, name=f"dense({embedder.model.split('/')[-1]})", k=k, mode="dense", expand=False),
            evaluate(idx, qs, name="hybrid_rrf", k=k, mode="hybrid", expand=False),
            evaluate(idx, qs, name="hybrid_rrf+glossary", k=k, mode="hybrid", expand=True),
            evaluate(idx, qs, name="hybrid_rrf(bm25 w=1, dense w=0.5)+glossary", k=k, mode="hybrid", expand=True,
                     rrf_weights=(1.0, 0.5)),
        ]
    # less biased: glossary derived only from the canonical schema (not written with this corpus in view)
    idx.glossary, saved = schema_gloss, idx.glossary
    idx._gloss = type(idx._gloss).build(schema_gloss)
    results.append(evaluate(idx, qs, name="bm25+schema_glossary_only", k=k, mode="bm25", expand=True))
    if idx.has_dense:
        results.append(evaluate(idx, qs, name="hybrid_rrf+schema_glossary_only", k=k, mode="hybrid", expand=True))
    idx.glossary = saved
    idx._gloss = type(idx._gloss).build(saved)
    # ablation: no contextual prefix (index raw chunk text only)
    raw_chunks = [c.model_copy(update={"context_prefix": ""}) for c in chunks]
    idx_raw = HybridIndex.build(raw_chunks, embedder=embedder if idx.has_dense else NoEmbeddings(), glossary=gloss)
    results.append(evaluate(idx_raw, qs, name="hybrid_rrf+glossary(no_context_prefix)", k=k,
                            mode="hybrid" if idx_raw.has_dense else "bm25", expand=True))
    corrective = evaluate_assessment(idx, qs, json.loads(queries_path.read_text(encoding="utf-8")).get("negatives", []))
    rerank_info: dict[str, Any] = {}
    if with_rerank:
        from nexus.core.config import get_settings

        models = Path(get_settings().model_cache_dir)
        local_dir = models / rerank_model.split("/")[-1]
        rr = FastEmbedReranker(rerank_model, cache_dir=models,
                               model_path=local_dir if (local_dir / "onnx").exists() else None)
        t0 = time.perf_counter()
        rr.score("warm up", ["warm up"])
        rerank_info["load_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        idx.reranker = rr
        results.append(evaluate(idx, qs, name=f"hybrid_rrf+glossary+rerank({rerank_model.split('/')[-1]})", k=k,
                                mode="hybrid", expand=True, rerank=True, rerank_k=20))
        idx.reranker = None
    return {
        "corpus": str(corpus), "n_docs": len({c.doc_id for c in chunks}), "n_chunks": len(chunks),
        "n_queries": len(qs), "unlabeled_queries": unlabeled, "k": k,
        "parse_ms": round(parse_ms, 1), "index_build_ms": round(build_ms, 1),
        "embedder": embedder.model_id if idx.has_dense else "none", "rerank": rerank_info,
        "results": [r.__dict__ for r in results],
        "corrective": corrective,
    }


def _print(report: dict[str, Any]) -> None:
    print(f"corpus: {report['n_docs']} docs, {report['n_chunks']} chunks; {report['n_queries']} queries; "
          f"embedder={report['embedder']}; parse {report['parse_ms']} ms, index build {report['index_build_ms']} ms")
    if report["unlabeled_queries"]:
        print("WARNING: queries without any relevant chunk:", report["unlabeled_queries"])
    k = report["k"]
    print(f"{'config':58s} {'hit@'+str(k):>7s} {'recall@'+str(k):>9s} {'MRR@10':>7s} {'ms/q':>7s} {'p95':>7s}")
    for r in report["results"]:
        print(f"{r['name']:58s} {r['hit_at_k']:7.3f} {r['recall_at_k']:9.3f} {r['mrr']:7.3f} {r['latency_ms_mean']:7.1f} {r['latency_ms_p95']:7.1f}")
    c = report.get("corrective") or {}
    if c:
        print(f"\ncorrective assessment: answerable judged confident {c['answerable_confident_rate']:.2f} (n={c['n_answerable']}), "
              f"unanswerable flagged {c['unanswerable_flagged_rate']} (n={c['n_unanswerable']})")
        print(f"  answerable not confident: {c['answerable_not_confident']}; unanswerable judged confident: {c['unanswerable_confident']}")
        print(f"  top cosine answerable: {c['top_dense_answerable']}")
        print(f"  top cosine unanswerable: {c['top_dense_unanswerable']}")
    if report.get("rerank"):
        print(f"reranker load: {report['rerank']}")
    print("\nper category (hit@k / MRR):")
    for r in report["results"]:
        cats = "  ".join(f"{c}={v['hit']:.2f}/{v['mrr']:.2f}(n={v['n']})" for c, v in r["by_cat"].items())
        print(f"  {r['name']:56s} {cats}")
        if r["failures"]:
            print(f"  {'':56s} misses@{k}: {', '.join(r['failures'])}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--corpus", type=Path, default=_DEFAULT_CORPUS)
    ap.add_argument("--queries", type=Path, default=None)
    ap.add_argument("--rerank", action="store_true", help="also evaluate the cross-encoder reranker")
    ap.add_argument("--rerank-model", default="BAAI/bge-reranker-v2-m3-int8")
    ap.add_argument("-k", type=int, default=5)
    ap.add_argument("--json", type=Path, default=None, help="write the full report as JSON")
    a = ap.parse_args(argv)
    queries = a.queries or (a.corpus / "retrieval_eval.json")
    report = run(a.corpus, queries, with_rerank=a.rerank, k=a.k, rerank_model=a.rerank_model)
    _print(report)
    if a.json:
        a.json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
