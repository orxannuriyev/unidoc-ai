"""Entity resolution: map reference values (equipment, line, site, product, ...) to canonical ids.

Candidate generation (scores in [0, 1]):

=====================  =====  ==========================================================
method                 score  rule
=====================  =====  ==========================================================
confirmed              1.00   human-confirmed alias (``var/overrides.json``)
exact                  1.00   identical to a canonical id
exact_ci               0.99   identical ignoring case / whitespace
master_alias           0.97   listed in the master data's alias column
name_exact             0.95   equals the entity's name (normalized)
code                   0.80–  normalized code equality: separators, leading zeros and prefix
                       0.92   words ignored, alpha tokens may be abbreviations
                              (``Machine_01`` ≈ ``M-001`` ≈ ``M01``); numbers must be equal
code_suffix            0.80   value's code tokens are a suffix of the id (``CMP01`` vs ``BKU-L1-CMP01``)
name_subset / fuzzy    ≤0.90  token subset or rapidfuzz similarity of names/aliases;
                              differing distinguishing tokens (digits, single letters) veto
=====================  =====  ==========================================================

Row context: other references resolved in the same row (e.g. the row's line or site)
are compared with each candidate's own context (its line, its line's site, ...):
agreement adds +0.06, disagreement halves the candidate's score.

Decision: best ≥ ``AUTO_THRESHOLD`` with a margin ≥ ``AUTO_MARGIN`` over the runner-up
=> ``auto``; best ≥ ``PENDING_THRESHOLD`` (or several close candidates) => ``pending``:
the canonical id stays NULL, the original value is kept in ``<col>_raw`` and the pair
goes to the human review queue (``meta.entity_aliases`` status ``pending``). Ambiguous
entities are **never** merged silently. Without any master data for an entity type the
value is passed through unchanged (``passthrough``) and that coverage gap is reported.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Iterable

from rapidfuzz import fuzz

from nexus.storage.overrides import AliasOverride, Overrides

from .normalize import format_id, is_missing
from .text import code_tokens, norm_key

AUTO_THRESHOLD = 0.85
AUTO_MARGIN = 0.08
PENDING_THRESHOLD = 0.60

#: generic words that may prefix codes and carry no identity ("Machine 01" ~ "M-01")
GENERIC_WORDS = frozenset({
    "machine", "mach", "mc", "asset", "equipment", "equip", "eq", "unit", "no", "nr", "num", "number", "id", "code",
    "line", "ln", "site", "plant", "factory", "product", "prod", "item", "sku", "customer", "cust", "operator", "op",
    "batch", "lot", "sensor", "tag", "avadanliq", "avadanlig", "qurgu", "xett", "xetti", "zavod", "mehsul", "musteri",
    "partiya", "kod", "kodu",
})
_ALIAS_SPLIT = re.compile(r"[|;,]")


@dataclass
class Candidate:
    canonical_id: str
    score: float
    method: str


@dataclass
class Resolution:
    value: str
    canonical_id: str | None
    method: str
    score: float
    status: str                     # auto | confirmed | pending | unresolved | passthrough | empty
    candidates: list[Candidate] = field(default_factory=list)

    @property
    def resolved(self) -> bool:
        return self.canonical_id is not None


@dataclass
class EntityRecord:
    canonical_id: str
    names: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    context: dict[str, str] = field(default_factory=dict)   # entity_type -> canonical id
    record_id: str | None = None
    #: further context ids the entity legitimately belongs to, e.g. the lines a utility asset
    #: serves (from recorded dependencies); agreement with any of them counts as agreement
    alt_context: dict[str, set[str]] = field(default_factory=dict)


#: negating name prefixes: "non-drive-end bearing" is NOT the "drive-end bearing"
_NEGATIONS = frozenset({"non", "not", "no", "un", "anti", "without", "qeyri"})


def _distinguishing(tokens: Iterable[str]) -> set[str]:
    return {t for t in tokens if t.isdigit() or len(t) <= 2 or t in _NEGATIONS}


def code_score(q: tuple[str, ...], c: tuple[str, ...]) -> tuple[float, str]:
    """Similarity of two code-token tuples (see module table)."""
    if not q or not c:
        return 0.0, ""
    if q == c:
        return 0.92, "code"
    qn = [t for t in q if t.isdigit()]
    cn = [t for t in c if t.isdigit()]
    if not qn or qn != cn:
        # suffix match: ('cmp','1') vs ('bku','l','1','cmp','1')
        if len(q) >= 2 and len(c) > len(q) and c[-len(q):] == q and any(t.isdigit() for t in q):
            return 0.80, "code_suffix"
        return 0.0, ""
    qa = [t for t in q if not t.isdigit() and t not in GENERIC_WORDS]
    ca = [t for t in c if not t.isdigit() and t not in GENERIC_WORDS]
    if qa == ca:
        return 0.90, "code"
    qa_all = [t for t in q if not t.isdigit()]
    ca_all = [t for t in c if not t.isdigit()]
    # The following are *heuristic* equivalences between coding schemes (Machine_07 vs M-007 may well be
    # different assets in different systems): they only ever propose a match for human review.
    if len(qa_all) == len(ca_all) and all(a.startswith(b) or b.startswith(a) for a, b in zip(qa_all, ca_all)):
        return 0.80, "code_abbrev"       # machine ~ m, cmp ~ compressor
    if len(qa_all) == len(ca_all) and all(a[0] == b[0] for a, b in zip(qa_all, ca_all) if a and b):
        return 0.74, "code_initials"
    if not qa and not ca:
        return 0.70, "code_numeric"      # both sides only "generic word + number"
    return 0.0, ""


#: methods that may propose but never auto-confirm (even with supporting row context)
HEURISTIC_METHODS = ("code_abbrev", "code_initials", "code_numeric")
#: name match where the query has an extra distinguishing token (digit / short code / negation)
NAME_EXTRA_TOKEN_METHOD = "name_subset_extra_token"
#: base methods that row context may never turn into an automatic match
NO_CONTEXT_AUTO_METHODS = (*HEURISTIC_METHODS, NAME_EXTRA_TOKEN_METHOD)

#: small, dataset-independent AZ / RU -> EN vocabulary of equipment/asset words used when comparing names
#: (extended at runtime with nexus.documents.glossary when that module is available)
_AZ_EN_WORDS: dict[str, str] = {
    "kesici": "cutter", "qablasdirici": "packer", "qurutma": "dryer", "quruducu": "dryer", "soyuducu": "chiller",
    "soyutma": "cooling", "vannasi": "bath", "vanna": "bath", "ekstruder": "extruder", "doldurucu": "filler",
    "etiketleyici": "labeler", "kompressor": "compressor", "nasos": "pump", "konveyer": "conveyor",
    "qapaqlayici": "capper", "paletleyici": "palletizer", "qizdirici": "heater", "muherrik": "motor",
    "reduktor": "gearbox", "ventilyator": "fan", "qarisdirici": "mixer", "generator": "generator",
    "xett": "line", "xetti": "line", "sobe": "section", "anbar": "warehouse", "klapan": "valve", "filtr": "filter",
    "labeller": "labeler", "palletiser": "palletizer", "dryer": "dryer", "drier": "dryer",
    # Russian (after transliteration, see text.transliterate)
    "gomogenizator": "homogenizer", "pasterizator": "pasteurizer", "razlivochnyy": "filling", "razliv": "filling",
    "upakovshchik": "packer", "upakovochnyy": "packing", "kotel": "boiler", "kholodilnaya": "refrigeration",
    "kholodilnik": "refrigerator", "ammiachnaya": "ammonia", "vozdushnyy": "air", "dvigatel": "motor",
    "smesitel": "mixer", "meshalka": "mixer", "etiketirovshchik": "labeler", "palletayzer": "palletizer",
    "sushilka": "dryer", "nagrevatel": "heater", "okhladitel": "cooler", "teploobmennik": "heat exchanger",
    "emkost": "tank", "rezervuar": "tank", "liniya": "line", "syroizgotovitel": "cheese vat", "syrovarnya": "cheese vat",
    "solilnyy": "brining", "posolochnyy": "brining", "basseyn": "bath", "vakuumnyy": "vacuum", "kapsulator": "capper",
    "ukuporshchik": "capper", "transporter": "conveyor", "lentochnyy": "belt", "podshipnik": "bearing",
}
_NUMBER_MARKERS = frozenset({"no", "nr", "n", "num", "nomer", "nomre"})
_GENERIC_NAME_WORDS = frozenset({"qurgu", "qurgusu", "unit", "machine", "equipment", "avadanliq",
                                  "avtomat", "ustanovka", "mashina", "oborudovanie", "agregat"})


def _name_tokens(s: str) -> tuple[str, ...]:
    """Name tokens: alpha/numeric split, leading zeros stripped, AZ words mapped to EN, generic words dropped."""
    raw = code_tokens(s)
    # number markers before a number carry no identity: "Separator No. 1" / "Сепаратор №1" == "Separator 1"
    raw = tuple(t for i, t in enumerate(raw)
                if not (t in _NUMBER_MARKERS and i + 1 < len(raw) and raw[i + 1].isdigit()))
    toks = [w for t in raw for w in _AZ_EN_WORDS.get(t, t).split()]
    kept = tuple(t for t in toks if t not in _GENERIC_NAME_WORDS)
    return kept if any(not t.isdigit() for t in kept) else tuple(toks)


def name_score(q: str, name: str) -> tuple[float, str]:
    qk, nk = norm_key(q), norm_key(name)
    if not qk or not nk:
        return 0.0, ""
    if qk == nk:
        return 0.95, "name_exact"
    qtt, ntt = _name_tokens(q), _name_tokens(name)
    if qtt and qtt == ntt:
        return 0.92, "name_equivalent"   # same words after AZ->EN mapping / number formatting
    qt, nt = set(qtt), set(ntt)
    shares_word = any(len(t) >= 3 and not t.isdigit() for t in qt & nt)   # subsets need a real shared word
    dq, dn = _distinguishing(qt), _distinguishing(nt)
    if qt < nt and shares_word:
        extra = nt - qt
        return (0.88 if not (extra & dn) else 0.74), "name_subset"
    if nt < qt and shares_word:
        extra = qt - nt
        if extra & dq:
            # the VALUE carries an identity-bearing token the name lacks ("Mixer 4" vs "Mixer"): more likely a
            # different, unregistered asset -> never lifted to auto by row context (pending at most)
            return 0.72, NAME_EXTRA_TOKEN_METHOD
        return 0.86, "name_subset"
    if dq and dn and dq != dn:
        return 0.0, ""                   # "compressor a" vs "compressor b"
    r = fuzz.token_sort_ratio(" ".join(qtt), " ".join(ntt))
    if r >= 85:
        return round(0.9 * r / 100.0, 4), "fuzzy_name"
    return 0.0, ""


class EntityIndex:
    """Lookup structures for one entity type, built from canonical master rows."""

    def __init__(self, entity_type: str):
        self.entity_type = entity_type
        self.records: dict[str, EntityRecord] = {}
        self._ci: dict[str, set[str]] = defaultdict(set)
        self._alias: dict[str, set[str]] = defaultdict(set)
        self._name: dict[str, set[str]] = defaultdict(set)
        self._codes: dict[str, list[tuple[tuple[str, ...], str]]] = defaultdict(list)   # last numeric token -> entries
        self._name_list: list[tuple[str, str]] = []   # (name or alias, id)

    def __len__(self) -> int:
        return len(self.records)

    def add(self, rec: EntityRecord) -> None:
        cid = rec.canonical_id
        if cid in self.records:
            old = self.records[cid]
            old.names += [n for n in rec.names if n not in old.names]
            old.aliases += [a for a in rec.aliases if a not in old.aliases]
            for k, v in rec.context.items():
                old.context.setdefault(k, v)
            rec = old
        else:
            self.records[cid] = rec
        self._ci[_ci_key(cid)].add(cid)
        self._add_code(cid, cid)
        for a in rec.aliases:
            self._alias[_ci_key(a)].add(cid)
            self._add_code(a, cid)
            self._name_list.append((a, cid))
        for n in rec.names:
            self._name[norm_key(n)].add(cid)
            self._name_list.append((n, cid))
            self._add_code(n, cid)

    def _add_code(self, text: str, cid: str) -> None:
        toks = code_tokens(text)
        nums = [t for t in toks if t.isdigit()]
        if nums:
            self._codes[nums[-1]].append((toks, cid))

    def ids(self) -> list[str]:
        return list(self.records)

    def candidates(self, value: str) -> list[Candidate]:
        out: dict[str, Candidate] = {}

        def put(cid: str, s: float, m: str) -> None:
            if cid not in out or out[cid].score < s:
                out[cid] = Candidate(cid, s, m)

        if value in self.records:
            put(value, 1.0, "exact")
        for cid in self._ci.get(_ci_key(value), ()):
            put(cid, 0.99, "exact_ci")
        for cid in self._alias.get(_ci_key(value), ()):
            put(cid, 0.97, "master_alias")
        for cid in self._name.get(norm_key(value), ()):
            put(cid, 0.95, "name_exact")
        if out and max(c.score for c in out.values()) >= 0.97:
            return sorted(out.values(), key=lambda c: (-c.score, c.canonical_id))
        q = code_tokens(value)
        nums = [t for t in q if t.isdigit()]
        if nums:
            for toks, cid in self._codes.get(nums[-1], ()):
                s, m = code_score(q, toks)
                if s:
                    put(cid, s, m)
        if re.search(r"[^\W\d_]{2,}", value):
            for n, cid in self._name_list:
                s, m = name_score(value, n)
                if s:
                    put(cid, s, m)
        return sorted(out.values(), key=lambda c: (-c.score, c.canonical_id))


def _ci_key(s: str) -> str:
    return re.sub(r"\s+", " ", str(s).strip().lower())


@dataclass
class AliasRecord:
    entity_type: str
    alias: str
    canonical_id: str | None
    method: str
    score: float
    status: str
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_row(self) -> dict[str, Any]:
        return {"entity_type": self.entity_type, "alias": self.alias, "canonical_id": self.canonical_id,
                "method": self.method, "score": round(float(self.score), 4), "status": self.status,
                "evidence": json.dumps(self.evidence, ensure_ascii=False, default=str)}


class EntityResolver:
    """Resolves reference values for all entity types; accumulates the alias table."""

    def __init__(self, overrides: Overrides | None = None):
        self.indexes: dict[str, EntityIndex] = {}
        self.overrides = overrides or Overrides()
        self._decisions = self.overrides.alias_decisions()
        self._cache: dict[tuple[str, str], list[Candidate]] = {}
        self.aliases: dict[tuple[str, str, str | None, str, str], AliasRecord] = {}
        self.stats: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        self._dirty: set[str] = set()
        #: (entity type, normalized alias) -> ids whose master record lists the alias
        self._master_alias_owners: dict[tuple[str, str], set[str]] = defaultdict(set)

    # ------------------------------------------------------------------ index building
    def index(self, entity_type: str) -> EntityIndex:
        if entity_type not in self.indexes:
            self.indexes[entity_type] = EntityIndex(entity_type)
        return self.indexes[entity_type]

    def add_entity(self, entity_type: str, canonical_id: str, *, names: Iterable[Any] = (), aliases: Iterable[Any] = (),
                   context: dict[str, str] | None = None, record_id: str | None = None,
                   source: str | None = None) -> None:
        cid = format_id(canonical_id)
        if cid is None:
            return
        al: list[str] = []
        for a in aliases:
            if is_missing(a):
                continue
            al += [x.strip() for x in _ALIAS_SPLIT.split(str(a)) if x.strip() and x.strip() != cid]
        nm = [str(n).strip() for n in names if not is_missing(n) and str(n).strip()]
        self.index(entity_type).add(EntityRecord(cid, nm, al, dict(context or {}), record_id))
        self._dirty.add(entity_type)
        for a in al:
            self._master_alias_owners[(entity_type, _ci_key(a))].add(cid)
            self._record(AliasRecord(entity_type, a, cid, "master_alias", 0.97, "auto",
                                     {"source": source, "record_id": record_id, "rule": "alias column of master data"}),
                         origin="master")

    def context_of(self, entity_type: str, cid: str, depth: int = 3) -> dict[str, str]:
        """Context of an entity incl. transitive context (equipment -> line -> site)."""
        idx = self.indexes.get(entity_type)
        rec = idx.records.get(cid) if idx else None
        if rec is None:
            return {}
        ctx = dict(rec.context)
        if depth > 0:
            for et, eid in list(rec.context.items()):
                for k, v in self.context_of(et, eid, depth - 1).items():
                    ctx.setdefault(k, v)
        return ctx

    def add_alt_context(self, entity_type: str, cid: str, ctx: dict[str, str]) -> None:
        """Record that entity ``cid`` also serves the given context (e.g. a consumer's line/site)."""
        idx = self.indexes.get(entity_type)
        rec = idx.records.get(cid) if idx else None
        if rec is None:
            return
        for et, eid in ctx.items():
            if eid is not None and rec.context.get(et) != eid:
                rec.alt_context.setdefault(et, set()).add(eid)
        self._dirty.add(entity_type)

    def _alt_context_of(self, entity_type: str, cid: str) -> dict[str, set[str]]:
        idx = self.indexes.get(entity_type)
        rec = idx.records.get(cid) if idx else None
        return rec.alt_context if rec is not None else {}

    def expand_context(self, ctx: dict[str, str]) -> dict[str, str]:
        out = dict(ctx)
        for et, eid in ctx.items():
            for k, v in self.context_of(et, eid).items():
                out.setdefault(k, v)
        return out

    # ------------------------------------------------------------------ resolution
    def has_master(self, entity_type: str) -> bool:
        return entity_type in self.indexes and len(self.indexes[entity_type]) > 0

    def resolve(self, entity_type: str, value: Any, context: dict[str, str] | None = None, *,
                count_stats: bool = True, record_alias: bool = True) -> Resolution:
        v = format_id(value)
        if v is None:
            return Resolution("", None, "empty", 0.0, "empty")
        decisions = self._decisions.get((entity_type, v), {})
        confirmed = [cid for cid, st in decisions.items() if st == "confirmed"]
        st = self.stats[entity_type]
        if confirmed:
            cid = sorted(confirmed)[-1]
            if count_stats:
                st["confirmed"] += 1
            res = Resolution(v, cid, "confirmed", 1.0, "confirmed", [Candidate(cid, 1.0, "confirmed")])
            if record_alias:
                self.record_resolution(entity_type, res, context, {"rule": "human decision"})
            return res
        if not self.has_master(entity_type):
            if count_stats:
                st["passthrough"] += 1
            return Resolution(v, v, "passthrough", 0.0, "passthrough")
        if entity_type in self._dirty:      # index changed since candidates were cached
            self._cache = {k: c for k, c in self._cache.items() if k[0] != entity_type}
            self._dirty.discard(entity_type)
        key = (entity_type, v)
        if key not in self._cache:
            self._cache[key] = self.indexes[entity_type].candidates(v)
        cands = [Candidate(c.canonical_id, c.score, c.method) for c in self._cache[key]
                 if decisions.get(c.canonical_id) != "rejected"]
        ctx = self.expand_context(context or {})
        if ctx and len(cands) > 0:
            for c in cands:
                cctx = self.context_of(entity_type, c.canonical_id)
                shared = [k for k in ctx if k in cctx and k != entity_type]
                if not shared:
                    continue
                if c.score >= 0.99:
                    continue    # an exact id is authoritative; row/master disagreement is a data-quality matter
                alt = self._alt_context_of(entity_type, c.canonical_id)
                agree = [k for k in shared if cctx[k] == ctx[k] or ctx[k] in alt.get(k, ())]
                if len(agree) == len(shared):
                    cap = AUTO_THRESHOLD - 0.01 if c.method in NO_CONTEXT_AUTO_METHODS else 0.99
                    c.score = min(cap, c.score + 0.06)
                    c.method += "+context"
                elif agree:
                    # e.g. same site, different line: shared utilities serve several lines
                    c.score *= 0.8
                    c.method += "~context"
                else:
                    c.score *= 0.5
                    c.method += "-context_conflict"
            cands.sort(key=lambda c: (-c.score, c.canonical_id))
        best = cands[0] if cands else None
        second = cands[1] if len(cands) > 1 else None
        # context leaves exactly one plausible (non-heuristic) candidate: accept it
        context_unique = bool(
            best and ctx and best.score >= 0.72 and ("+context" in best.method or "~context" in best.method)
            and best.method.split("+")[0].split("~")[0] not in NO_CONTEXT_AUTO_METHODS
            and (second is None or best.score - second.score >= 0.2))
        if best and context_unique and best.score < AUTO_THRESHOLD:
            best.method += "_unique"
        if best and (best.score >= AUTO_THRESHOLD or context_unique) and (
                second is None or best.score - second.score >= AUTO_MARGIN):
            if count_stats:
                st["auto"] += 1
            res = Resolution(v, best.canonical_id, best.method, best.score, "auto", cands[:5])
            if record_alias:
                self.record_resolution(entity_type, res, context)
            return res
        if best and best.score >= PENDING_THRESHOLD:
            if count_stats:
                st["pending"] += 1
            res = Resolution(v, None, best.method, best.score, "pending", cands[:5])
            if record_alias:
                self.record_resolution(entity_type, res, context)
            return res
        if count_stats:
            st["unresolved"] += 1
        res = Resolution(v, None, "none", best.score if best else 0.0, "unresolved", cands[:5])
        if record_alias:
            self.record_resolution(entity_type, res, context)
        return res

    def record_resolution(self, entity_type: str, r: Resolution, context: dict[str, str] | None = None,
                          extra: dict[str, Any] | None = None) -> None:
        """Add the outcome of a resolution to the alias table (review queue for pending/unresolved)."""
        ev: dict[str, Any] = {"candidates": [c.__dict__ for c in r.candidates[:5]],
                              "context": self.expand_context(context or {}), **(extra or {})}
        if r.status in ("auto", "confirmed"):
            if r.canonical_id is not None and r.canonical_id != r.value:
                self._record(AliasRecord(entity_type, r.value, r.canonical_id, r.method, r.score, r.status, ev))
        elif r.status == "pending":
            c = r.candidates
            close = len(c) > 1 and c[0].score - c[1].score < AUTO_MARGIN
            ev["reason"] = "several close candidates" if close else "medium score"
            self._record(AliasRecord(entity_type, r.value, c[0].canonical_id if c else None, r.method, r.score,
                                     "pending", ev))
        elif r.status == "unresolved":
            ev["reason"] = "no matching master record"
            self._record(AliasRecord(entity_type, r.value, None, "none", r.score, "pending", ev))

    def resolve_with_fallback(self, entity_type: str, value: Any, context: dict[str, str] | None = None,
                              name: Any = None) -> Resolution:
        """Resolve a code; if it is not resolved automatically, use a name from the same row as evidence.

        The name is accepted only when it resolves automatically AND agrees with the code's
        candidates (or the code had none). A disagreement keeps the value in the review queue.
        """
        r = self.resolve(entity_type, value, context, count_stats=False, record_alias=False)
        if r.status in ("pending", "unresolved") and name is not None and not is_missing(name):
            rn = self.resolve(entity_type, name, context, count_stats=False, record_alias=False)
            ids = {c.canonical_id for c in r.candidates}
            code_heuristic = all(c.method.split("+")[0].split("~")[0].split("-")[0] in HEURISTIC_METHODS
                                 for c in r.candidates)
            if rn.status in ("auto", "confirmed") and rn.canonical_id and (
                    not ids or rn.canonical_id in ids or (code_heuristic and rn.score >= 0.92)):
                res = Resolution(r.value, rn.canonical_id, f"row_name:{rn.method}", round(min(rn.score, 0.9), 4), "auto",
                                 [Candidate(rn.canonical_id, rn.score, rn.method)] + r.candidates[:4])
                self.record_resolution(entity_type, res, context, {"name_evidence": str(name)})
                self.record_resolution(entity_type, rn, context)
                return res
        self.record_resolution(entity_type, r, context)
        return r

    def _record(self, a: AliasRecord, origin: str = "resolution") -> None:
        """Add/merge an alias-table entry. ``origin`` keeps master-data aliases apart from row resolutions."""
        key = (a.entity_type, a.alias, a.canonical_id, a.status, origin)
        if key in self.aliases:
            ex = self.aliases[key]
            ex.evidence["rows"] = int(ex.evidence.get("rows", 1)) + 1
            if a.score > ex.score:
                ex.score, ex.method = a.score, a.method
            return
        a.evidence.setdefault("rows", 1)
        self.aliases[key] = a

    # ------------------------------------------------------------------ output
    def alias_rows(self) -> list[dict[str, Any]]:
        rows: dict[tuple, AliasRecord] = dict(self.aliases)
        # a value that resolved automatically in some rows and stayed pending in others keeps both entries.
        # An alias listed in master data for SEVERAL entities is ambiguous: it is never an automatic
        # mapping (rows are resolved only by row context); it is exposed for human review instead.
        for key, r in list(rows.items()):
            et, alias, cid, st, origin = key
            owners = self._master_alias_owners.get((et, _ci_key(alias)), set())
            if origin == "master" and st == "auto" and len(owners) > 1:
                del rows[key]
                ev = dict(r.evidence)
                ev["reason"] = "alias listed in master data for several entities"
                ev["candidates"] = sorted(owners)
                rows[(et, alias, cid, "pending", origin)] = AliasRecord(et, alias, cid, "master_alias_ambiguous",
                                                                        r.score, "pending", ev)
        # collapse a row resolution onto the identical master-data entry (same alias -> same id, same status)
        merged: dict[tuple, AliasRecord] = {}
        for key, r in sorted(rows.items(), key=lambda kv: (kv[0][4] != "master", tuple(str(x) for x in kv[0]))):
            k4 = key[:4]
            if k4 in merged:
                merged[k4].evidence["rows"] = int(merged[k4].evidence.get("rows", 1)) + int(r.evidence.get("rows", 1))
                continue
            merged[k4] = r
        rows = merged
        for o in self.overrides.entity_aliases:
            key = (o.entity_type, o.alias, o.canonical_id, o.status)
            rows[key] = AliasRecord(o.entity_type, o.alias, o.canonical_id, "human", 1.0, o.status,
                                    {"by": o.by, "at": o.at, "note": o.note})
        return [r.to_row() for _, r in sorted(rows.items(), key=lambda kv: tuple(str(x) for x in kv[0]))]


# =============================================================================
# human review API (used by the REST layer)
# =============================================================================
def list_pending(con: Any, entity_type: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
    """Pending alias decisions from a warehouse connection (read-only is fine)."""
    sql = ("SELECT entity_type, alias, canonical_id, method, score, status, evidence FROM meta.entity_aliases "
           "WHERE status = 'pending'")
    params: list[Any] = []
    if entity_type:
        sql += " AND entity_type = ?"
        params.append(entity_type)
    sql += " ORDER BY entity_type, alias, score DESC LIMIT ?"
    params.append(int(limit))
    cols = ["entity_type", "alias", "canonical_id", "method", "score", "status", "evidence"]
    out = []
    for r in con.execute(sql, params).fetchall():
        d = dict(zip(cols, r))
        try:
            d["evidence"] = json.loads(d["evidence"]) if d["evidence"] else {}
        except (TypeError, json.JSONDecodeError):
            pass
        out.append(d)
    return out


def _validate_target(con: Any, entity_type: str, canonical_id: str) -> None:
    from .canonical import load_schema

    schema = load_schema()
    t = schema.tables.get(entity_type)
    if t is None or not t.single_pk:
        raise ValueError(f"unknown entity type {entity_type!r}")
    if con is not None:
        n = con.execute(f'SELECT count(*) FROM main."{t.name}" WHERE "{t.single_pk}" = ?', [canonical_id]).fetchone()[0]
        if not n:
            raise ValueError(f"{entity_type} {canonical_id!r} does not exist in the warehouse")


def confirm_alias(entity_type: str, alias: str, canonical_id: str, *, actor: str = "user", con: Any = None,
                  settings: Any = None, note: str | None = None) -> AliasOverride:
    """Record a human confirmation (applied on the next rebuild) and audit it."""
    from nexus.core.audit import audit_event
    from nexus.storage.overrides import get_override_store

    _validate_target(con, entity_type, canonical_id)
    o = AliasOverride(entity_type=entity_type, alias=str(alias), canonical_id=str(canonical_id), status="confirmed",
                      by=actor, note=note)
    get_override_store(settings).update("entity_aliases", o)
    audit_event("alias.confirm", actor=actor, target=f"{entity_type}:{alias}",
                details={"canonical_id": canonical_id, "note": note}, settings=settings)
    return o


def reject_alias(entity_type: str, alias: str, canonical_id: str, *, actor: str = "user", settings: Any = None,
                 note: str | None = None) -> AliasOverride:
    """Record that ``alias`` is NOT ``canonical_id`` (never auto-matched again)."""
    from nexus.core.audit import audit_event
    from nexus.storage.overrides import get_override_store

    _validate_target(None, entity_type, canonical_id)
    o = AliasOverride(entity_type=entity_type, alias=str(alias), canonical_id=str(canonical_id), status="rejected",
                      by=actor, note=note)
    get_override_store(settings).update("entity_aliases", o)
    audit_event("alias.reject", actor=actor, target=f"{entity_type}:{alias}",
                details={"canonical_id": canonical_id, "note": note}, settings=settings)
    return o
