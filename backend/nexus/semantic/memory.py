"""Learning semantic memory: approved business terminology extends the semantic layer.

A person teaches "term -> governed metric" (optionally after an AI suggestion). Approved terms are added as aliases
of that metric in a derived copy of the semantic layer, so the router recognises them in every later question and
every rebuild. Revoked terms disappear again; nothing unapproved is ever used.
"""
from __future__ import annotations

import copy
import threading
from typing import Any

_LOCK = threading.Lock()
_CACHE: dict[tuple, Any] = {}


def approved_terms(settings: Any = None) -> list[Any]:
    from nexus.storage.overrides import get_override_store  # noqa: PLC0415

    try:
        return [t for t in get_override_store(settings).load().terms if t.status == "approved"]
    except Exception:  # noqa: BLE001
        return []


def learned_layer(base: Any, terms: list[Any]) -> Any:
    """``base`` plus approved terms as metric aliases (cached per term set)."""
    usable = [t for t in terms if t.metric in getattr(base, "metrics", {})]
    if not usable:
        return base
    key = (id(base), tuple(sorted((t.term.strip().lower(), t.lang, t.metric) for t in usable)))
    with _LOCK:
        if key in _CACHE:
            return _CACHE[key]
    from nexus.semantic.layer import SemanticLayer  # noqa: PLC0415

    doc = copy.deepcopy(base.raw)
    for t in usable:
        al = doc["metrics"][t.metric].setdefault("aliases", {})
        lst = al.setdefault(t.lang, [])
        if t.term not in lst:
            lst.append(t.term)
    layer = SemanticLayer.from_dict(doc, base.canonical)
    with _LOCK:
        _CACHE[key] = layer
    return layer


def suggest_metric(term: str, base: Any, llm: Any = None, lang: str = "az") -> list[dict[str, Any]]:
    """Candidate metrics for an unknown business term. AI (cheap model) when available, else string similarity.

    Returned suggestions are proposals only; they are stored only when a person approves one."""
    import difflib  # noqa: PLC0415

    metrics = getattr(base, "metrics", {})
    catalog = [{"metric": n, "label": (m.label.get(lang) or m.label.get("en") or n), "formula": m.formula,
                "aliases": m.all_aliases()[:8]} for n, m in metrics.items()]
    out: list[dict[str, Any]] = []
    if llm is not None:
        try:
            from nexus.agent.llm.base import Message  # noqa: PLC0415

            schema = {"type": "object", "properties": {"suggestions": {"type": "array", "items": {
                "type": "object", "properties": {"metric": {"type": "string"}, "why": {"type": "string"},
                                                 "confidence": {"type": "string", "enum": ["high", "medium", "low"]}},
                "required": ["metric", "why", "confidence"], "additionalProperties": False}}},
                "required": ["suggestions"], "additionalProperties": False}
            prompt = ("A factory manager used a business term. Pick at most 3 governed metrics from the catalog that the "
                      "term most likely means, or none if nothing fits. Never invent metric names. Answer in "
                      f"{'Azerbaijani' if lang == 'az' else 'English'} for 'why' (one short sentence).\n\n"
                      f"Term: {term!r}\nCatalog: {[{k: c[k] for k in ('metric', 'label', 'formula')} for c in catalog]}")
            resp = llm.complete([Message(role="user", content=prompt)], response_schema=schema, role="fast",
                                max_output_tokens=400)
            for s in (resp.parsed or {}).get("suggestions") or []:
                # only real catalog metrics, and only when the model is reasonably sure; never a guess
                if s.get("metric") in metrics and s.get("confidence") in ("high", "medium"):
                    c = next(x for x in catalog if x["metric"] == s["metric"])
                    out.append({"metric": s["metric"], "label": c["label"], "why": s.get("why"),
                                "confidence": s.get("confidence"), "source": "ai"})
        except Exception:  # noqa: BLE001 — fall back to similarity
            out = []
    if not out:
        t = term.strip().lower()
        scored = []
        for c in catalog:
            best = max((difflib.SequenceMatcher(None, t, a.lower()).ratio() for a in c["aliases"] + [c["label"]]), default=0)
            scored.append((best, c))
        for sc, c in sorted(scored, key=lambda x: -x[0])[:2]:
            if sc >= 0.72:   # strong name similarity only; weak matches are not shown at all
                out.append({"metric": c["metric"], "label": c["label"], "why": None,
                            "confidence": "high" if sc >= 0.85 else "medium", "source": "similarity"})
    return out
