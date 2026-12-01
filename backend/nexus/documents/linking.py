"""Entity linking: find mentions of canonical entities (by alias) inside document chunks.

``link_mentions(chunks, alias_index)`` with ``alias_index: {alias: [(node_cls, node_id), ...]}``
(e.g. built from ``meta.entity_aliases`` + canonical ids/names) returns one record per
(chunk, candidate node, span)::

    {"chunk_id", "node_cls", "node_id", "node": "Class:id", "alias", "span": (start, end),
     "text": <original surface form>, "ambiguous": bool, "n_candidates": int}

Matching is word-boundary anchored and case/diacritic-insensitive (``Mühərrik`` == ``muherrik``),
and separator-tolerant for identifiers (``PMP-204`` matches ``PMP 204``, ``pmp_204``, ``PMP204``)
— within one line only: separators never span line breaks or sentence periods, and a number does
not match the integer part of a decimal (``line 2`` is not found in ``line 2.5 bar``).
Spans index into the ORIGINAL chunk text. Overlapping matches resolve to the longest alias.
An alias mapping to several nodes is never auto-resolved: every candidate is returned with
``ambiguous=True`` (to be resolved by context or a human, consistent with the review-queue rule).
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Sequence

from .parser import Chunk
from .textnorm import fold, repair_confusables

#: separator between alias parts: horizontal whitespace around at most one joiner (``-`` ``_`` ``/``),
#: or a dot glued to the next token (``PMP.204``). Never a line break, never a sentence period
#: ("... the boiler. 1 week later" / "steam boiler\n\n1. General" are not "Boiler 1").
_SEP_CLASS = r"[ \t]*(?:[\-_/][ \t]*|\.(?=\S))?"
#: after an abbreviation part ("No.", "Nr.", "St.") a dot may also be followed by spaces: "No. 1"
_SEP_AFTER_ABBREV = r"[ \t]*(?:[\-_/.][ \t]*)?"
#: right boundary: a match ending in a digit must not continue as a decimal / list number ("line 2.5 bar")
_RIGHT_GUARD = r"(?![^\W_])(?!(?<=\d)[.,]\d)"
_MAX_ALTS_PER_REGEX = 400


def _norm_key(alias: str) -> str:
    return re.sub(r"[\s\-_./]+", "", fold(repair_confusables(alias.strip())))


def _alias_pattern(alias: str) -> str | None:
    parts = [p for p in re.split(r"[\s\-_./]+", fold(repair_confusables(alias.strip()))) if p]
    if not parts:
        return None
    out = re.escape(parts[0])
    for prev, p in zip(parts, parts[1:]):
        abbrev = prev.isalpha() and len(prev) <= 3
        out += (_SEP_AFTER_ABBREV if abbrev else _SEP_CLASS) + re.escape(p)
    return out


def _usable(alias: str) -> bool:
    a = alias.strip()
    key = _norm_key(a)
    if len(key) < 2:
        return False
    if key.isdigit() and len(key) < 3:   # "12" would match every number
        return False
    return True


class AliasMatcher:
    """Compiled alias automaton (regex alternations, longest-first) reusable across chunks."""

    def __init__(self, alias_index: dict[str, list[tuple[str, str]]]) -> None:
        # merge aliases that normalise to the same key (e.g. "PMP-204" and "pmp 204")
        self.by_key: dict[str, dict[str, Any]] = {}
        for alias, cands in alias_index.items():
            if not alias or not _usable(alias):
                continue
            key = _norm_key(alias)
            entry = self.by_key.setdefault(key, {"alias": alias, "cands": [], "pattern": _alias_pattern(alias)})
            for cls, nid in cands:
                if (cls, nid) not in entry["cands"]:
                    entry["cands"].append((cls, nid))
        keys = sorted((k for k, e in self.by_key.items() if e["pattern"]), key=len, reverse=True)
        self._regexes: list[tuple[re.Pattern[str], list[str]]] = []
        for i in range(0, len(keys), _MAX_ALTS_PER_REGEX):
            group = keys[i:i + _MAX_ALTS_PER_REGEX]
            alts = "|".join(f"(?P<a{j}>{self.by_key[k]['pattern']})" for j, k in enumerate(group))
            self._regexes.append((re.compile(r"(?<![^\W_])(?:" + alts + r")" + _RIGHT_GUARD), group))

    def find(self, text: str) -> list[tuple[int, int, str]]:
        """Non-overlapping (start, end, alias_key) matches, preferring the longest at each position."""
        folded = fold(repair_confusables(text))   # length preserving -> spans valid in ``text``
        found: list[tuple[int, int, str]] = []
        for rx, group in self._regexes:
            pos = 0
            while pos <= len(folded):
                m = rx.search(folded, pos)
                if not m:
                    break
                name = m.lastgroup
                assert name is not None
                found.append((m.start(), m.end(), group[int(name[1:])]))
                pos = m.start() + 1
        # resolve overlaps: longest span wins, then leftmost
        found.sort(key=lambda t: (-(t[1] - t[0]), t[0]))
        taken: list[tuple[int, int]] = []
        out: list[tuple[int, int, str]] = []
        for s, e, k in found:
            if any(s < te and ts < e for ts, te in taken):
                continue
            taken.append((s, e))
            out.append((s, e, k))
        out.sort()
        return out


def link_mentions(
    chunks: Sequence[Chunk] | Iterable[Chunk],
    alias_index: dict[str, list[tuple[str, str]]],
    *,
    matcher: AliasMatcher | None = None,
) -> list[dict[str, Any]]:
    """Return mention records for every alias occurrence in every chunk (see module doc)."""
    m = matcher or AliasMatcher(alias_index)
    out: list[dict[str, Any]] = []
    for c in chunks:
        seen: set[tuple[str, str, int, int]] = set()
        for s, e, key in m.find(c.text):
            entry = m.by_key[key]
            cands = entry["cands"]
            ambiguous = len(cands) > 1
            for cls, nid in cands:
                sig = (cls, nid, s, e)
                if sig in seen:
                    continue
                seen.add(sig)
                out.append({
                    "chunk_id": c.chunk_id,
                    "node_cls": cls,
                    "node_id": nid,
                    "node": f"{cls}:{nid}",
                    "alias": entry["alias"],
                    "span": (s, e),
                    "text": c.text[s:e],
                    "ambiguous": ambiguous,
                    "n_candidates": len(cands),
                })
    return out


def attach_mentions(chunks: Sequence[Chunk], links: Iterable[dict[str, Any]], *, include_ambiguous: bool = False) -> list[Chunk]:
    """Copy of ``chunks`` with ``mentions`` (unique 'Class:id') filled from link records.

    Ambiguous links are excluded by default (they must not silently become graph facts).
    """
    by_chunk: dict[str, list[str]] = {}
    for l in links:
        if l.get("ambiguous") and not include_ambiguous:
            continue
        lst = by_chunk.setdefault(l["chunk_id"], [])
        if l["node"] not in lst:
            lst.append(l["node"])
    return [c.model_copy(update={"mentions": by_chunk.get(c.chunk_id, [])}) for c in chunks]


def build_alias_index(entities: Iterable[tuple[str, str, Iterable[str]]]) -> dict[str, list[tuple[str, str]]]:
    """``[(node_cls, node_id, aliases)]`` -> alias index. The id itself is always an alias."""
    idx: dict[str, list[tuple[str, str]]] = {}
    for cls, nid, aliases in entities:
        for a in [nid, *aliases]:
            a = str(a or "").strip()
            if not a:
                continue
            lst = idx.setdefault(a, [])
            if (cls, nid) not in lst:
                lst.append((cls, nid))
    return idx
