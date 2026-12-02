"""Schema mapping: classify each source table to a canonical table and map its columns.

Evidence combined per (source column, canonical column):

1. **Header evidence** — normalized headers (units/brackets stripped, Azerbaijani letters
   transliterated, camelCase split) compared with the canonical column name, its
   ``synonyms`` (EN + AZ) and table-qualified forms (``equipment_name``), exactly and with
   rapidfuzz similarity. Tokens naming the table itself are stripped contextually
   (``downtime_start_time`` -> ``start_time`` for ``downtime_event``).
2. **Value evidence** — compatibility of the column profile with the canonical type
   (timestamp parse rate, numeric rate, categorical overlap with ``allowed`` values).
3. **Identifier overlap** — share of distinct values that match ids of already-known
   entities (master data loaded earlier) after code normalization. This can map a
   column even when its header is cryptic.
4. Optional **embedding similarity** (``embed_fn`` hook) and optional **LLM suggestions**
   (``llm_mapper`` hook). Both are injected callables, never required; LLM suggestions are
   capped at ``needs_review`` and never auto-applied as confirmed.

Human overrides (``var/overrides.json``) always win.

Status semantics (``meta.column_mappings.status``): ``auto`` (score >= AUTO), ``needs_review``
(applied, but flagged for a human), ``confirmed`` / ``rejected`` (human decisions), ``unmapped``
(the column stays in ``raw.*`` only).
"""
from __future__ import annotations

import math
import re
from functools import lru_cache
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

import numpy as np
from rapidfuzz import fuzz

from nexus.storage.overrides import Overrides

from .canonical import CanonicalColumn, CanonicalSchema, CanonicalTable
from .normalize import (
    detect_measure,
    is_missing,
    normalize_category,
    strip_unit_tokens,
    unit_from_header,
)
from .profiling import ColumnProfile
from .readers import SourceTable
from .text import code_tokens, norm_key, strip_brackets

AUTO = 0.80
REVIEW = 0.55
TABLE_MIN = 0.42
TABLE_AUTO = 0.70
TABLE_MARGIN = 0.05

GENERIC_ID = ("id", "code", "kod", "kodu", "no", "nr", "num", "number", "nomre", "nomer", "key", "_key")
GENERIC_NAME = ("name", "ad", "adi", "title", "label", "naimenovanie", "nazvanie")
_ID_SUFFIX = frozenset({"id", "code", "kod", "kodu", "number", "nomresi", "nomer", "key", "tag", "ref", "reference"})
_QUALIFIERS = frozenset({"utc", "local", "actual", "value", "raw", "at", "dt", "ts", "date", "time", "tarixi", "vaxti",
                         "per", "vremya"})
_QTY_QUALIFIERS = frozenset({"count", "qty", "quantity", "amount", "total", "pcs", "units", "say", "miqdari"})
_NAME_QUALIFIERS = frozenset({"full", "display", "short", "long", "first"})
_MONEY_QUALIFIERS = frozenset({"azn", "usd", "eur", "manat", "net", "gross", "amount", "unit"})
#: token equivalence classes applied to both sides before comparison (EN abbreviations + AZ / RU variants)
_TOKEN_EQUIV: dict[str, str] = {}
for _canon, _alts in {
    "high": ("hi", "upper", "up", "max", "maximum", "yuxari", "maks", "maksimum", "verkhniy"),
    "low": ("lo", "lower", "minimum", "asagi", "nizhniy"),
    "number": ("no", "nr", "num", "nomre", "nomresi", "nbr", "n", "nomer"),
    "quantity": ("qty", "quant", "miqdar", "miqdari", "kolichestvo", "kol"),
    "description": ("desc", "descr", "tesvir", "opisanie"),
    "temperature": ("temp", "tmp"),
    "identifier": ("ident",),
    "type": ("tip", "tipi"),            # AZ / RU / TR "tip" = type
}.items():
    for _a in _alts:
        _TOKEN_EQUIV[_a] = _canon
#: helper columns created by the readers; kept in raw, never mapped
SYNTHETIC_COLUMNS = ("_parent_row", "_child_index")


def _stem(t: str) -> str:
    """Very small English suffix stripper for long tokens (commissioned ~ commissioning)."""
    if len(t) <= 5:
        return t
    for suf in ("ing", "ed", "ion", "es", "s"):
        if t.endswith(suf) and len(t) - len(suf) >= 5:
            return t[: -len(suf)]
    return t


def canon_tokens(key: str) -> list[str]:
    return [_stem(_TOKEN_EQUIV.get(t, t)) for t in key.split("_") if t]


@lru_cache(maxsize=16384)
def _cand_tokens(cand: str) -> list[str]:
    return canon_tokens(strip_unit_tokens(cand) or cand)


def is_synthetic_column(name: str) -> bool:
    return name in SYNTHETIC_COLUMNS or name.endswith("._count")

EmbedFn = Callable[[list[str]], list[list[float]]]


@dataclass
class LLMMappingRequest:
    """Payload for an optional LLM-assisted mapping hook.

    ``columns[*].examples`` are values from an uploaded file: UNTRUSTED data. Hook
    implementations must pass them to the model as data, never as instructions.
    """

    source_id: str
    sheet: str
    source_file: str
    columns: list[dict[str, Any]]
    candidate_tables: dict[str, list[dict[str, Any]]]


LLMMapper = Callable[[LLMMappingRequest], list[dict[str, Any]]]


@dataclass
class ColumnMapping:
    source_column: str
    canonical_column: str | None
    score: float
    method: str
    status: str
    unit: str | None = None
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_row(self, source_id: str, sheet: str, table: str | None) -> dict[str, Any]:
        return {"source_id": source_id, "sheet": sheet, "source_column": self.source_column,
                "canonical_table": table if self.canonical_column else None,
                "canonical_column": self.canonical_column, "method": self.method,
                "score": round(float(self.score), 4), "status": self.status}


@dataclass
class TableMapping:
    source_id: str
    sheet: str
    canonical_table: str | None
    score: float
    status: str                       # auto | needs_review | confirmed | unmapped
    method: str                       # profile | override | wide_sensor
    columns: list[ColumnMapping] = field(default_factory=list)
    alternatives: list[tuple[str, float]] = field(default_factory=list)
    layout: str = "long"              # long | wide_sensor
    wide: dict[str, Any] = field(default_factory=dict)   # wide layout: {ts, entity, entity_kind, measures:[...]}
    explanation: str = ""
    alias_columns: list[str] = field(default_factory=list)   # extra identifier columns appended to ``aliases``

    def mapped(self) -> dict[str, ColumnMapping]:
        """canonical column -> mapping (only applied mappings)."""
        return {m.canonical_column: m for m in self.columns
                if m.canonical_column and m.status in ("auto", "needs_review", "confirmed")}

    @property
    def needs_review(self) -> list[ColumnMapping]:
        return [m for m in self.columns if m.status == "needs_review"]


# =============================================================================
# header evidence
# =============================================================================
def header_key(h: str) -> str:
    """Normalized header for matching: brackets/units stripped, snake_case ASCII."""
    k = norm_key(strip_brackets(str(h))) or norm_key(str(h))
    return strip_unit_tokens(k) or k


_TT_CACHE: dict[tuple[int, str], frozenset[str]] = {}
_CC_CACHE: dict[tuple[int, str, str], tuple[tuple[str, float, str], ...]] = {}


def _table_tokens(table: CanonicalTable) -> frozenset[str]:
    key = (id(table), table.name)
    if key not in _TT_CACHE:
        _TT_CACHE[key] = _compute_table_tokens(table)
    return _TT_CACHE[key]


def _compute_table_tokens(table: CanonicalTable) -> frozenset[str]:
    toks = set(table.name.split("_"))
    toks |= set(norm_key(table.ontology_class).split("_"))
    pk = table.single_pk
    if pk:
        for s in table.columns[pk].synonyms:
            k = norm_key(s)
            if "_" not in k:
                toks.add(k)
    return frozenset(t for t in toks if len(t) > 1 and t not in GENERIC_ID)


def column_candidates(table: CanonicalTable, col: CanonicalColumn) -> tuple[tuple[str, float, str], ...]:
    """(normalized key, weight, method) for every name a canonical column may appear under."""
    key = (id(table), table.name, col.name)
    if key not in _CC_CACHE:
        _CC_CACHE[key] = _compute_candidates(table, col)
    return _CC_CACHE[key]


def _compute_candidates(table: CanonicalTable, col: CanonicalColumn) -> tuple[tuple[str, float, str], ...]:
    out: dict[str, tuple[float, str]] = {}

    def add(k: str, w: float, m: str) -> None:
        k = norm_key(k)
        if k and (k not in out or out[k][0] < w):
            out[k] = (w, m)

    add(col.name, 1.0, "name_exact")
    for s in col.synonyms:
        add(s, 0.97, "synonym")
    base = table.name
    if col.name == table.single_pk:
        for suf in ("id", "code", "no", "number", "kodu"):
            add(f"{base}_{suf}", 0.95, "table_qualified")
            add(f"{norm_key(table.ontology_class)}_{suf}", 0.95, "table_qualified")
        for g in GENERIC_ID:
            add(g, 0.85, "generic_id")
    if col.name == "name":
        add(f"{base}_name", 0.95, "table_qualified")
        for g in GENERIC_NAME:
            add(g, 0.85, "generic_name")
        # in a master table a column titled just like the entity ("Component") usually holds its name
        add(base, 0.75, "entity_word")
        add(norm_key(table.ontology_class), 0.75, "entity_word")
    if col.references and col.name.endswith("_id"):
        stem = col.name[:-3]
        ref_t = col.references[0]
        for suf in ("code", "no", "number", "kodu", "ref", "key"):
            add(f"{stem}_{suf}", 0.95, "id_variant")
            add(f"{ref_t}_{suf}", 0.93, "id_variant")
        add(ref_t + "_id", 0.95, "id_variant")
        add(stem, 0.9, "id_variant")
        # a reference column may appear under any name of the referenced key ("asset_code" -> equipment_id)
        try:
            from .canonical import load_schema

            ref = load_schema().tables.get(ref_t)
            if ref is not None and col.references[1] in ref.columns:
                for syn in ref.columns[col.references[1]].synonyms:
                    add(syn, 0.9, "ref_synonym")
        except (OSError, ValueError):
            pass
        add(f"{stem}_name", 0.78, "name_reference")   # names resolve through entity resolution
    return tuple((k, w, m) for k, (w, m) in out.items())


def _fuzzy(a: str, b: str) -> float:
    """Token-aware similarity: tolerant to typos, not to different words.

    Equal token counts: mean per-token ratio, but any pair below 0.75 caps the score at 0.6
    (``failure_mode`` vs ``failure_no`` is NOT a typo). Different token counts: only near-identical
    concatenations count (``starttime`` vs ``start_time``).
    """
    if not a or not b:
        return 0.0
    ta, tb = a.split("_"), b.split("_")
    if len(ta) == len(tb):
        best = 0.0
        for order in (tb, sorted(tb, key=lambda t: max((fuzz.ratio(t, x) for x in ta), default=0), reverse=True)):
            rs = [fuzz.ratio(x, y) / 100.0 for x, y in zip(ta, order)]
            r = sum(rs) / len(rs)
            if min(rs) < 0.75:
                r = min(r, 0.6)
            best = max(best, r)
        r = best
    else:
        r = fuzz.ratio(a.replace("_", ""), b.replace("_", "")) / 100.0
        r = r if r >= 0.92 else min(r, 0.6)
    if min(len(a), len(b)) <= 3 and a != b:
        r *= 0.6   # tiny tokens ("qty" vs "ts") are unreliable
    return r


def _qualifiers_for(col: CanonicalColumn) -> frozenset[str]:
    q = set(_QUALIFIERS)
    if col.type in ("id", "category"):
        q |= _ID_SUFFIX | {"number"}
    if col.type in ("float", "int"):
        q |= _QTY_QUALIFIERS | {"quantity"}
        if col.unit and "currency" in col.unit:
            q |= _MONEY_QUALIFIERS
    if col.name == "name":
        q |= _NAME_QUALIFIERS
    return frozenset(_stem(_TOKEN_EQUIV.get(t, t)) for t in q)


_HS_CACHE: dict[tuple[str, int, str, str], tuple[float, str]] = {}


def header_score(src_header: str, table: CanonicalTable, col: CanonicalColumn) -> tuple[float, str]:
    """Best header similarity of a source header to a canonical column, with the method that produced it."""
    key = (str(src_header), id(table), table.name, col.name)
    hit = _HS_CACHE.get(key)
    if hit is None:
        hit = _header_score(str(src_header), table, col)
        if len(_HS_CACHE) < 500_000:
            _HS_CACHE[key] = hit
    return hit


def _header_score(src_header: str, table: CanonicalTable, col: CanonicalColumn) -> tuple[float, str]:
    k = header_key(src_header)
    variants = {k}
    toks = k.split("_")
    ttoks = _table_tokens(table)
    stripped = [t for t in toks if t not in ttoks]
    if stripped and len(stripped) < len(toks):
        variants.add("_".join(stripped))
    # dotted JSON paths: also try the last two / last segment ("asset.code" -> "asset_code", "code")
    raw = norm_key(str(src_header))
    if "." in str(src_header):
        parts = [norm_key(p) for p in str(src_header).split(".") if p]
        variants.add("_".join(parts[-2:]))
        if parts and parts[-1] not in GENERIC_ID:
            variants.add(parts[-1])
    quals = _qualifiers_for(col)
    best, method = 0.0, "none"
    for v in variants:
        penalty = 0.0 if v in (k, raw) else 0.02
        vt = canon_tokens(v)
        vset = set(vt)
        for cand, w, m in column_candidates(table, col):
            if v == cand:
                s = w - penalty
                if s > best:
                    best, method = s, m
                continue
            if m in ("generic_id", "generic_name", "entity_word"):
                continue    # generic names ("id", "code", "name") only count when they match exactly
            ct = _cand_tokens(cand)
            cset = set(ct)
            if vt == ct or (vset == cset and len(vt) == len(ct)):
                s = w * 0.97 - penalty
                if s > best:
                    best, method = s, "token_equivalent"
                continue
            v_core, c_core = vset - quals, cset - quals
            if v_core and c_core and v_core == c_core:
                # differ only by qualifiers: "start_time_utc" ~ "start", "sebeb" ~ "sebeb_kodu"
                s = w * 0.93 - penalty
                if s > best:
                    best, method = s, "token_qualified"
                continue
            if c_core and c_core < v_core:
                # candidate words are a subset of the header words: "storage_location" ⊇ "location"
                r = len(c_core) / len(v_core)
                # for identifiers the extra words usually name another attribute ("failure_mode", "asset_location")
                s = w * ((0.40 + 0.2 * r) if col.type == "id" else (0.55 + 0.3 * r)) - penalty
                if s > best:
                    best, method = s, "token_subset"
                continue
            f = _fuzzy("_".join(vt), "_".join(ct))
            if f >= 0.82:
                s = w * f * 0.95 - penalty
                if s > best:
                    best, method = s, "fuzzy_header"
    return max(0.0, min(best, 1.0)), method


def unit_compatibility(src_unit: str | None, col: CanonicalColumn) -> float:
    """Multiplier from the header's unit vs. the canonical column's unit (1.0 when unknown)."""
    if not src_unit:
        return 1.0
    from .normalize import UNIT_DIMENSION, target_unit_for_column

    dim = UNIT_DIMENSION.get(src_unit)
    target = target_unit_for_column(col.name, col.unit)
    if dim == "time":
        if target in ("min", "h", "s", "d"):
            return 1.08
        return 0.5 if col.type in ("float", "int", "id") else 0.8
    if dim and col.type not in ("float", "int"):
        return 0.6        # a physical unit on a non-numeric canonical column
    return 1.0


# =============================================================================
# value evidence
# =============================================================================
def _distinct_strings(values: list[Any], limit: int = 200) -> list[str]:
    seen: dict[str, None] = {}
    for v in values:
        if not is_missing(v):
            seen.setdefault(str(v).strip(), None)
            if len(seen) >= limit:
                break
    return list(seen)


def value_score(p: ColumnProfile, col: CanonicalColumn, values: list[Any] | None = None) -> float:
    """How compatible a source column's values are with a canonical column type (0..1)."""
    if p.non_null == 0:
        return 0.3
    t = col.type
    it = p.inferred_type
    if t in ("ts", "date"):
        r = p.ts_rate
        if it in ("ts", "date"):
            r = max(r, 0.95)
        return r
    if t in ("float", "int"):
        if it in ("ts", "date"):
            return 0.1
        return p.numeric_rate
    if t == "bool":
        return 1.0 if it == "bool" else 0.3
    if t == "category" and col.allowed:
        if values is None:
            return 0.6
        distinct = _distinct_strings(values)
        if not distinct:
            return 0.3
        ok = sum(1 for v in distinct if _category_ok(v, col.allowed))
        return 0.2 + 0.8 * ok / len(distinct)
    if t == "id":
        if it in ("ts", "date"):
            return 0.1
        if it == "text" and (p.stats.get("avg_len") or 0) > 40:
            return 0.3
        if it in ("float",):
            return 0.4
        return 1.0
    if t == "category":
        if it in ("ts", "date"):
            return 0.1
        return 1.0 if it in ("category", "id", "bool", "int") else 0.7
    # text
    if it in ("ts", "date"):
        return 0.3
    return 1.0 if it in ("text", "category", "id") else 0.6


@lru_cache(maxsize=65536)
def _category_ok(v: str, allowed: tuple[str, ...]) -> bool:
    return normalize_category(v, allowed)[1]


def code_key(v: Any) -> str:
    return "".join(code_tokens(str(v)))


def id_overlap(values: Iterable[Any], known: dict[str, set[str]] | None, table: str | None) -> float:
    """Share of distinct values found among known ids of ``table`` (exact or normalized code)."""
    if not known or not table or table not in known or not known[table]:
        return 0.0
    ks = known[table]
    distinct = {str(v).strip() for v in values if not is_missing(v)}
    if not distinct:
        return 0.0
    sample = sorted(distinct)[:500]
    hit = sum(1 for v in sample if v in ks or code_key(v) in ks)
    return hit / len(sample)


def known_id_keys(ids: Iterable[str]) -> set[str]:
    out: set[str] = set()
    for i in ids:
        if i is None:
            continue
        out.add(str(i))
        out.add(code_key(i))
    out.discard("")
    return out


# =============================================================================
# table classification + column assignment
# =============================================================================
def _col_weight(t: CanonicalTable, c: CanonicalColumn) -> float:
    if c.name in t.primary_key:
        return 3.0
    if c.name == t.time_column:
        return 2.0
    if c.references:
        return 1.5
    return 1.0


def name_score(names: list[str], table: CanonicalTable) -> float:
    """Similarity of file / sheet names to the table name, class and pk synonyms."""
    targets = {table.name, norm_key(table.ontology_class)} | set(_table_tokens(table))
    best = 0.0
    for n in names:
        k = header_key(n)
        toks = [t for t in k.split("_") if t and not t.isdigit() and t not in ("csv", "xlsx", "json", "parquet", "export",
                                                                               "data", "sheet", "list", "log", "v", "raw")]
        if not toks:
            continue
        joined = "_".join(toks)
        for tg in targets:
            if tg == joined or tg in toks:
                best = max(best, 1.0 if tg == joined or len(tg) > 3 else 0.7)
            else:
                f = _fuzzy(joined, tg)
                ptl = fuzz.partial_ratio(joined.replace("_", " "), tg.replace("_", " ")) / 100.0 if len(tg) >= 5 else 0.0
                best = max(best, f * 0.9, ptl * 0.8 if ptl >= 0.9 else 0.0)
    return best


def _table_names(table: SourceTable) -> list[str]:
    """Names describing a source table: file stem and sheet name / last JSON path segment.

    For nested JSON child tables only the child segment counts (``$.x.workOrders[*].parts`` -> ``parts``).
    """
    sheet = table.sheet
    if sheet.startswith("$"):
        segs = [x for x in re.split(r"[.\[\]*]+", sheet) if x and x != "$"]
        if "[*]" in sheet:
            return [segs[-1]] if segs else []
        sheet = segs[-1] if segs else ""
    names = [table.source_file.rsplit(".", 1)[0]]
    if sheet and sheet != "-":
        names.append(sheet)
    return names


def _score_matrix(table: SourceTable, profiles: dict[str, ColumnProfile], t: CanonicalTable,
                  known_ids: dict[str, set[str]] | None, embed: "EmbeddingMatcher | None",
                  overrides: Overrides | None) -> tuple[np.ndarray, list[list[dict[str, Any]]]]:
    cols = list(t.columns.values())
    S = np.zeros((len(table.columns), len(cols)))
    ev: list[list[dict[str, Any]]] = [[{} for _ in cols] for _ in table.columns]
    for i, src in enumerate(table.columns):
        p = profiles[src]
        if p.non_null == 0 or is_synthetic_column(src):
            continue
        values = [r[i] for r in table.rows[:5000]]
        distinct_vals = _distinct_strings(values)
        for j, c in enumerate(cols):
            hs, hm = header_score(src, t, c)
            if embed is not None:
                es = embed.similarity(src, t, c)
                if es is not None and es * 0.9 > hs:
                    hs, hm = es * 0.9, "embedding"
            vs = value_score(p, c, distinct_vals if c.type == "category" and c.allowed else None)
            score = min(1.0, hs * (0.45 + 0.55 * vs) * unit_compatibility(p.unit, c)) if hs > 0 else 0.0
            method = hm
            ov = 0.0
            if c.type == "id" and (c.references or c.name in t.primary_key) and p.inferred_type not in ("ts", "date"):
                ref_table = c.references[0] if c.references else t.name
                ov = id_overlap(values, known_ids, ref_table)
                if ov >= 0.5:
                    boosted = 0.55 + 0.4 * ov if hs < 0.5 else min(1.0, score + 0.15 * ov)
                    if boosted > score:
                        score, method = boosted, "id_overlap" if hs < 0.5 else hm + "+id_overlap"
            # hard type gates: a timestamp column must parse; numeric must be numeric
            if c.type in ("ts", "date") and vs < 0.5:
                score *= 0.2
            if c.type in ("float", "int") and vs < 0.6:
                score *= 0.2
            S[i, j] = score
            ev[i][j] = {"header": round(hs, 3), "header_method": hm, "value": round(vs, 3), "id_overlap": round(ov, 3),
                        "method": method}
    return S, ev


def _assign(S: np.ndarray, threshold: float) -> list[tuple[int, int]]:
    """Optimal one-to-one assignment (Hungarian) keeping only pairs above ``threshold``."""
    if S.size == 0:
        return []
    from scipy.optimize import linear_sum_assignment

    r, c = linear_sum_assignment(-S)
    return sorted((int(i), int(j)) for i, j in zip(r, c) if S[i, j] >= threshold)


@dataclass
class _Candidate:
    table: str
    score: float
    pairs: list[tuple[int, int]]
    S: np.ndarray
    ev: list[list[dict[str, Any]]]
    explained: float
    coverage: float
    name: float


def _evaluate_table(table: SourceTable, profiles: dict[str, ColumnProfile], t: CanonicalTable,
                    known_ids: dict[str, set[str]] | None, embed: "EmbeddingMatcher | None",
                    overrides: Overrides | None) -> _Candidate:
    S, ev = _score_matrix(table, profiles, t, known_ids, embed, overrides)
    pairs = _assign(S, REVIEW)
    cols = list(t.columns.values())
    n_src = sum(1 for c in table.columns if profiles[c].non_null > 0 and not is_synthetic_column(c)) or 1
    explained = sum(S[i, j] for i, j in pairs) / n_src
    weights = sorted((_col_weight(t, c) for c in cols), reverse=True)
    denom = sum(weights[: max(1, min(len(cols), n_src))])
    coverage = min(1.0, sum(_col_weight(t, cols[j]) * S[i, j] for i, j in pairs) / denom) if denom else 0.0
    nm = name_score(_table_names(table), t)
    mapped_names = {cols[j].name for _, j in pairs}
    pk_bonus = 0.08 if t.primary_key and set(t.primary_key) <= mapped_names else 0.0
    time_bonus = 0.04 if t.time_column and t.time_column in mapped_names else 0.0
    score = 0.45 * explained + 0.35 * coverage + 0.20 * nm + pk_bonus + time_bonus
    if len(pairs) < (1 if n_src <= 2 else 2):
        score *= 0.5
    return _Candidate(t.name, min(score, 1.0), pairs, S, ev, explained, coverage, nm)


def _detect_wide_sensor(table: SourceTable, profiles: dict[str, ColumnProfile], schema: CanonicalSchema,
                        known_ids: dict[str, set[str]] | None) -> dict[str, Any] | None:
    """Wide sensor layout: one timestamp column + several numeric measure columns (+ an entity column)."""
    if "sensor_reading" not in schema.tables:
        return None
    sr = schema.tables["sensor_reading"]
    ts_col = None
    best_ts = 0.0
    for c in table.columns:
        p = profiles[c]
        if p.inferred_type in ("ts", "date") or p.ts_rate >= 0.9:
            s, _ = header_score(c, sr, sr.columns["ts"])
            s = max(s, 0.5)
            if s > best_ts:
                ts_col, best_ts = c, s
    if ts_col is None:
        return None
    measures = []
    for c in table.columns:
        p = profiles[c]
        if c == ts_col or p.inferred_type not in ("float", "int") or p.numeric_rate < 0.9:
            continue
        m = detect_measure(c)
        if m:
            measures.append({"column": c, "measure": m, "unit": unit_from_header(c)})
    if not measures:
        return None
    # the entity column: equipment or sensor reference
    entity, entity_kind, best = None, None, 0.0
    for kind in ("equipment", "sensor"):
        if kind not in schema.tables:
            continue
        t = schema.tables[kind]
        pk = t.columns[t.single_pk] if t.single_pk else None
        if pk is None:
            continue
        for i, c in enumerate(table.columns):
            p = profiles[c]
            if c == ts_col or p.inferred_type in ("float", "ts", "date") or any(m["column"] == c for m in measures):
                continue
            hs, _ = header_score(c, t, pk)
            ov = id_overlap([r[i] for r in table.rows[:5000]], known_ids, kind)
            s = max(hs, 0.55 + 0.4 * ov if ov >= 0.5 else 0.0)
            if s > best:
                entity, entity_kind, best = c, kind, s
    if best < REVIEW:
        entity, entity_kind = None, None
    return {"ts": ts_col, "entity": entity, "entity_kind": entity_kind, "measures": measures}


def map_table(table: SourceTable, profiles: dict[str, ColumnProfile], schema: CanonicalSchema, *,
              known_ids: dict[str, set[str]] | None = None, overrides: Overrides | None = None,
              embed_fn: EmbedFn | None = None, llm_mapper: LLMMapper | None = None,
              restrict_to: str | None = None) -> TableMapping:
    """Classify ``table`` to a canonical table and map its columns (see module docstring).

    ``restrict_to`` limits classification to one canonical table (used for the second
    mapping pass, once master-data ids are known and can serve as value evidence).
    """
    embed = EmbeddingMatcher(embed_fn) if embed_fn else None
    forced = overrides.table_override(table.source_id, table.sheet) if overrides else None
    cands: list[_Candidate] = []
    for tname, t in schema.tables.items():
        if forced is not None and tname != forced.canonical_table:
            continue
        if restrict_to is not None and tname != restrict_to:
            continue
        cands.append(_evaluate_table(table, profiles, t, known_ids, embed, overrides))
    cands.sort(key=lambda c: (-c.score, c.table))
    alternatives = [(c.table, round(c.score, 3)) for c in cands[:4]]

    if forced is not None and forced.canonical_table is None:
        tm = TableMapping(table.source_id, table.sheet, None, 1.0, "confirmed", "override",
                          explanation="kept raw-only by human decision")
        tm.columns = [ColumnMapping(c, None, 0.0, "override", "unmapped") for c in table.columns]
        return tm

    # wide sensor layout competes with the long-form best candidate
    wide = _detect_wide_sensor(table, profiles, schema, known_ids) if (forced is None or (
        forced.canonical_table == "sensor_reading")) and restrict_to in (None, "sensor_reading") else None
    best = cands[0] if cands else None
    if wide is not None:
        long_sr = next((c for c in cands if c.table == "sensor_reading"), None)
        has_value_col = long_sr is not None and any(
            list(schema.tables["sensor_reading"].columns)[j] == "value" for _, j in long_sr.pairs)
        wide_score = min(1.0, 0.5 + 0.08 * min(len(wide["measures"]), 3) + (0.12 if wide["entity"] else 0.0)
                         + 0.1 * name_score(_table_names(table), schema.tables["sensor_reading"]))
        if not has_value_col and (best is None or wide_score >= best.score - 0.05 or best.table == "sensor_reading"):
            return _wide_mapping(table, wide, wide_score, alternatives)

    if best is None or (best.score < TABLE_MIN and forced is None):
        tm = TableMapping(table.source_id, table.sheet, None, best.score if best else 0.0, "unmapped", "profile",
                          alternatives=alternatives,
                          explanation="no canonical table fits well enough; kept in raw only")
        tm.columns = [ColumnMapping(c, None, 0.0, "none", "unmapped") for c in table.columns]
        if llm_mapper is not None:
            _apply_llm(tm, table, profiles, schema, llm_mapper, candidate_tables=[a for a, _ in alternatives[:3]])
        return tm

    t = schema.tables[best.table]
    cols = list(t.columns.values())
    margin = best.score - (cands[1].score if len(cands) > 1 else 0.0)
    if forced is not None:
        status, method = "confirmed", "override"
    else:
        status = "auto" if best.score >= TABLE_AUTO and margin >= TABLE_MARGIN else "needs_review"
        method = "profile"
    tm = TableMapping(table.source_id, table.sheet, t.name, round(best.score, 4), status, method,
                      alternatives=alternatives,
                      explanation=(f"explained {best.explained:.2f} of source columns, covered {best.coverage:.2f} of "
                                   f"key canonical columns, name similarity {best.name:.2f}; margin {margin:.2f}"))
    assigned = {i: j for i, j in best.pairs}
    used_canon: set[str] = set()
    for i, src in enumerate(table.columns):
        unit = unit_from_header(src)
        o = overrides.column_override(table.source_id, table.sheet, src) if overrides else None
        if o is not None and o.status == "confirmed" and (o.canonical_table in (None, t.name)):
            if o.canonical_column and o.canonical_column in t.columns:
                tm.columns.append(ColumnMapping(src, o.canonical_column, 1.0, "override", "confirmed", unit,
                                                {"by": o.by, "at": o.at}))
                used_canon.add(o.canonical_column)
                continue
        if o is not None and o.status == "rejected" and (o.canonical_column is None or
                                                         (i in assigned and cols[assigned[i]].name == o.canonical_column)):
            tm.columns.append(ColumnMapping(src, None, 0.0, "override", "rejected", unit, {"by": o.by, "at": o.at}))
            continue
        if i in assigned:
            j = assigned[i]
            s = float(best.S[i, j])
            e = best.ev[i][j]
            st = "auto" if s >= AUTO else "needs_review"
            tm.columns.append(ColumnMapping(src, cols[j].name, s, e.get("method", "profile"), st, unit, e))
        else:
            tm.columns.append(ColumnMapping(src, None, 0.0, "none", "unmapped", unit))
    # an override may have claimed a canonical column also proposed for another source column
    seen: set[str] = set()
    for m in sorted(tm.columns, key=lambda m: (m.status != "confirmed", -m.score)):
        if m.canonical_column and m.status != "confirmed" and (m.canonical_column in used_canon or m.canonical_column in seen):
            m.canonical_column, m.status, m.method = None, "unmapped", "superseded"
        elif m.canonical_column:
            seen.add(m.canonical_column)
    if llm_mapper is not None:
        _apply_llm(tm, table, profiles, schema, llm_mapper, candidate_tables=[t.name])
    return tm


def map_projection(table: SourceTable, profiles: dict[str, ColumnProfile], target: CanonicalTable, *,
                   free_columns: Iterable[str], target_columns: Iterable[str],
                   known_ids: dict[str, set[str]] | None = None, overrides: Overrides | None = None,
                   embed_fn: EmbedFn | None = None) -> list[ColumnMapping]:
    """Map otherwise-unmapped source columns onto selected columns of a *derived* table.

    Used for ``derive_from`` projections (schema docs): e.g. ``MaterialLot`` of an MES run file
    -> ``product_batch.material_lot``. Same evidence as :func:`map_table` (header, values, id
    overlap, embeddings), restricted to ``free_columns`` x ``target_columns`` with a one-to-one
    assignment; only pairs >= ``REVIEW`` are returned (``auto`` >= ``AUTO`` else ``needs_review``).
    Human column overrides addressed to ``target`` apply as in :func:`map_table`.
    """
    free = [c for c in table.columns if c in set(free_columns)]
    tcols = [c for c in target.columns.values() if c.name in set(target_columns)]
    if not free or not tcols:
        return []
    embed = EmbeddingMatcher(embed_fn) if embed_fn else None
    S_all, ev_all = _score_matrix(table, profiles, target, known_ids, embed, overrides)
    all_cols = list(target.columns)
    ri = [table.columns.index(c) for c in free]
    ci = [all_cols.index(c.name) for c in tcols]
    S = S_all[np.ix_(ri, ci)]
    out: list[ColumnMapping] = []
    for a, b in _assign(S, REVIEW):
        src, col = free[a], tcols[b]
        o = overrides.column_override(table.source_id, table.sheet, src) if overrides else None
        if o is not None and o.status == "rejected" and o.canonical_table in (None, target.name) \
                and o.canonical_column in (None, col.name):
            continue
        s = float(S[a, b])
        e = dict(ev_all[ri[a]][ci[b]])
        e["derived_table"] = target.name
        out.append(ColumnMapping(src, col.name, s, e.get("method", "profile"), "auto" if s >= AUTO else "needs_review",
                                 unit_from_header(src), e))
    if overrides is not None:
        taken = {m.source_column for m in out} | {m.canonical_column for m in out}
        for src in free:
            o = overrides.column_override(table.source_id, table.sheet, src)
            if o is not None and o.status == "confirmed" and o.canonical_table == target.name \
                    and o.canonical_column in {c.name for c in tcols} and src not in taken \
                    and o.canonical_column not in taken:
                out.append(ColumnMapping(src, o.canonical_column, 1.0, "override", "confirmed", unit_from_header(src),
                                         {"by": o.by, "at": o.at, "derived_table": target.name}))
    return out


def _wide_mapping(table: SourceTable, wide: dict[str, Any], score: float,
                  alternatives: list[tuple[str, float]]) -> TableMapping:
    tm = TableMapping(table.source_id, table.sheet, "sensor_reading", round(score, 4),
                      "auto" if score >= TABLE_AUTO else "needs_review", "wide_sensor", alternatives=alternatives,
                      layout="wide_sensor", wide=wide,
                      explanation=(f"wide sensor layout: timestamp column {wide['ts']!r}, "
                                   f"{len(wide['measures'])} measure column(s), entity column {wide['entity']!r}; "
                                   "unpivoted to long sensor readings with derived sensor ids"))
    measure_cols = {m["column"]: m for m in wide["measures"]}
    for c in table.columns:
        if c == wide["ts"]:
            tm.columns.append(ColumnMapping(c, "ts", 0.9, "wide_sensor", "auto", None))
        elif c in measure_cols:
            m = measure_cols[c]
            tm.columns.append(ColumnMapping(c, "value", 0.85, f"wide_sensor:{m['measure']}", "auto", m["unit"],
                                            {"measure": m["measure"]}))
        elif c == wide["entity"]:
            tm.columns.append(ColumnMapping(c, "sensor_id", 0.8, f"wide_sensor:{wide['entity_kind']}_id", "auto", None,
                                            {"entity_kind": wide["entity_kind"]}))
        else:
            tm.columns.append(ColumnMapping(c, None, 0.0, "none", "unmapped", unit_from_header(c)))
    return tm


def _apply_llm(tm: TableMapping, table: SourceTable, profiles: dict[str, ColumnProfile], schema: CanonicalSchema,
               llm_mapper: LLMMapper, candidate_tables: list[str]) -> None:
    """Ask the optional LLM hook about unmapped columns. Suggestions are capped at needs_review."""
    pending = [m for m in tm.columns if m.status == "unmapped"]
    if not pending or not candidate_tables:
        return
    req = LLMMappingRequest(
        source_id=table.source_id, sheet=table.sheet, source_file=table.source_file,
        columns=[{"name": m.source_column, "inferred_type": profiles[m.source_column].inferred_type,
                  "examples": profiles[m.source_column].examples[:3]} for m in pending],
        candidate_tables={tn: [{"name": c.name, "type": c.type, "synonyms": list(c.synonyms)[:6]}
                               for c in schema.tables[tn].columns.values()] for tn in candidate_tables if tn in schema.tables},
    )
    try:
        suggestions = llm_mapper(req) or []
    except Exception as e:  # noqa: BLE001 - an optional hook must never break ingestion
        tm.explanation += f"; LLM mapping hook failed: {type(e).__name__}"
        return
    taken = set(tm.mapped())
    by_col = {m.source_column: m for m in pending}
    for s in suggestions:
        try:
            src, tab, col = s["source_column"], s.get("canonical_table") or tm.canonical_table, s["canonical_column"]
            conf = float(s.get("confidence", 0.6))
        except (KeyError, TypeError, ValueError):
            continue
        m = by_col.get(src)
        if m is None or tab != tm.canonical_table or tab not in schema.tables or col not in schema.tables[tab].columns:
            continue
        if col in taken or not (0.0 <= conf <= 1.0) or math.isnan(conf):
            continue
        m.canonical_column, m.method, m.status = col, "llm", "needs_review"
        m.score = min(conf, AUTO - 0.01)
        taken.add(col)


class EmbeddingMatcher:
    """Cosine similarity between header text and canonical column descriptors via an injected ``embed_fn``."""

    def __init__(self, fn: EmbedFn):
        self.fn = fn
        self._cache: dict[str, np.ndarray | None] = {}

    def _vec(self, text: str) -> np.ndarray | None:
        if text not in self._cache:
            try:
                v = np.asarray(self.fn([text])[0], dtype=float)
                n = np.linalg.norm(v)
                self._cache[text] = v / n if n else None
            except Exception:  # noqa: BLE001
                self._cache[text] = None
        return self._cache[text]

    def similarity(self, header: str, t: CanonicalTable, c: CanonicalColumn) -> float | None:
        a = self._vec(header_key(header).replace("_", " "))
        b = self._vec(f"{t.name.replace('_', ' ')} {c.name.replace('_', ' ')} " + " ".join(c.synonyms[:6]))
        if a is None or b is None:
            return None
        return float(max(0.0, min(1.0, float(a @ b))))
