"""IndustrialGraph: the temporal industrial knowledge graph (ARCHITECTURE.md §4 CONTRACT).

Wraps a ``networkx.MultiDiGraph``.

* Node id  = ``"<Class>:<id>"`` (e.g. ``Equipment:CMP-01``).
  Node attrs: ``cls, id, label, record_id, record_ids, source, sources, aliases,
  valid_from, valid_to`` + the mapped properties (flattened; a property whose name
  collides with a reserved key is stored as ``p_<name>``).
* Edge key = relation name (one edge per ``(src, rel, dst)``; repeated facts merge
  their provenance). Edge attrs: ``rel, valid_from, valid_to, record_ids, source,
  table, derived, rule, verified`` (+ optional ``provenance`` for document edges).

Temporal semantics: ``valid_from=None`` / ``valid_to=None`` mean unbounded on that
side. All instants are naive (UTC-normalized) ``datetime`` objects.

Persistence is a pickle inside a warehouse version directory. Pickle files are only
ever written by this module into the platform's own versioned data dir; never load
a graph pickle from an untrusted location.
"""
from __future__ import annotations

import json
import pickle
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any, Iterable, Iterator, Literal

import networkx as nx

GRAPH_FILE = "graph.pkl"
GRAPH_META_FILE = "graph_meta.json"
FORMAT_VERSION = 1

RESERVED_NODE_KEYS = frozenset(
    {"cls", "id", "label", "record_id", "record_ids", "source", "sources", "aliases",
     "valid_from", "valid_to", "history", "stub"}
)

# ---------------------------------------------------------------------------
# time helpers
# ---------------------------------------------------------------------------


def to_datetime(value: Any, *, end_of_day: bool = False) -> datetime | None:
    """Coerce DB / user values to a naive datetime.

    ``date`` values (and date-only strings) become midnight, or the last
    microsecond of the day when ``end_of_day`` is set (a DATE end bound covers
    the whole day). Unparseable values return ``None`` (never guessed).
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.replace(tzinfo=None) if value.tzinfo is None else value.astimezone(tz=None).replace(tzinfo=None)
    if isinstance(value, date):
        base = datetime.combine(value, time.min)
        return base + timedelta(days=1) - timedelta(microseconds=1) if end_of_day else base
    if hasattr(value, "to_pydatetime"):  # pandas Timestamp
        try:
            if value != value:  # NaT
                return None
            return to_datetime(value.to_pydatetime(), end_of_day=end_of_day)
        except Exception:  # pragma: no cover - defensive
            return None
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        date_only = len(s) == 10 and s[4] == "-" and s[7] == "-"
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            try:
                from dateutil import parser as _p  # type: ignore

                dt = _p.parse(s)
            except Exception:
                return None
        if dt.tzinfo is not None:
            from datetime import timezone

            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        if date_only and end_of_day:
            dt = dt + timedelta(days=1) - timedelta(microseconds=1)
        return dt
    return None


def is_date_only(value: Any) -> bool:
    if isinstance(value, datetime):
        return False
    if isinstance(value, date):
        return True
    return isinstance(value, str) and len(value.strip()) == 10 and value.strip()[4] == "-"


def iso(value: Any) -> Any:
    """JSON-friendly representation (datetimes/dates -> ISO strings)."""
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds") if value.microsecond == 0 else value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value


def json_safe(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return iso(value)
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_safe(v) for v in value]
    if isinstance(value, float) and value != value:  # NaN
        return None
    if hasattr(value, "item") and not isinstance(value, (str, bytes)):  # numpy scalars
        try:
            return value.item()
        except Exception:
            return str(value)
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


@dataclass(frozen=True)
class TimeWindow:
    """Closed time window; ``None`` on a side means unbounded."""

    start: datetime | None = None
    end: datetime | None = None

    @classmethod
    def of(cls, start: Any = None, end: Any = None) -> "TimeWindow":
        s = to_datetime(start)
        e = to_datetime(end, end_of_day=is_date_only(end))
        if s and e and e < s:
            raise ValueError(f"time window end {e} precedes start {s}")
        return cls(s, e)

    @property
    def unbounded(self) -> bool:
        return self.start is None and self.end is None

    def overlaps(self, valid_from: datetime | None, valid_to: datetime | None) -> bool:
        """Inclusive overlap test of a validity interval with this window."""
        if self.end is not None and valid_from is not None and valid_from > self.end:
            return False
        if self.start is not None and valid_to is not None and valid_to < self.start:
            return False
        return True

    def to_dict(self) -> dict[str, Any]:
        return {"start": iso(self.start), "end": iso(self.end)}


# ---------------------------------------------------------------------------
# text normalization for lookup (case / diacritic / separator insensitive)
# ---------------------------------------------------------------------------

_SPECIAL = str.maketrans({"ə": "e", "Ə": "e", "ı": "i", "İ": "i", "ß": "ss", "ø": "o", "Ø": "o",
                          "đ": "d", "Đ": "d", "ł": "l", "Ł": "l", "æ": "ae", "œ": "oe"})


def normalize_text(value: Any) -> str:
    """Casefolded, diacritic-free, whitespace-collapsed form (Azerbaijani-aware)."""
    return _normalize(str(value))


@lru_cache(maxsize=262144)
def _normalize(s: str) -> str:
    s = s.translate(_SPECIAL)
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = s.casefold()
    return re.sub(r"\s+", " ", s).strip()


def compact_text(value: Any) -> str:
    """Normalized form without separators/punctuation ("CMP_01" == "cmp-01")."""
    return _compact(str(value))


@lru_cache(maxsize=262144)
def _compact(s: str) -> str:
    return re.sub(r"[\W_]+", "", _normalize(s))


def node_key(cls: str, raw_id: Any) -> str:
    return f"{cls}:{raw_id}"


@dataclass
class LookupMatch:
    node_id: str
    cls: str
    label: str
    matched_on: Literal["node_id", "id", "label", "alias", "fuzzy"]
    tier: int                 # lower = stronger
    score: float = 100.0

    def to_dict(self) -> dict[str, Any]:
        return {"node_id": self.node_id, "cls": self.cls, "label": self.label,
                "matched_on": self.matched_on, "tier": self.tier, "score": round(self.score, 1)}


@dataclass
class ResolveResult:
    status: Literal["resolved", "ambiguous", "not_found"]
    node_id: str | None = None
    candidates: list[LookupMatch] = field(default_factory=list)


# ---------------------------------------------------------------------------
# IndustrialGraph
# ---------------------------------------------------------------------------


class IndustrialGraph:
    """Temporal industrial knowledge graph with provenance on every node and edge."""

    def __init__(self, graph: nx.MultiDiGraph | None = None, meta: dict[str, Any] | None = None,
                 record_locators: dict[str, dict[str, Any]] | None = None) -> None:
        self.g: nx.MultiDiGraph = graph if graph is not None else nx.MultiDiGraph()
        self.meta: dict[str, Any] = meta or {}
        self.meta.setdefault("coverage", {})
        self.meta.setdefault("ontology", {"classes": {}, "relations": {}})
        # record_id -> {table, source_id, source_file, sheet, row}
        self.record_locators: dict[str, dict[str, Any]] = record_locators or {}
        self._index: dict[str, dict[str, set[str]]] | None = None
        self.prop_conflicts: Counter[str] = Counter()

    # ---------------------------------------------------------------- basics
    def __contains__(self, node_id: str) -> bool:
        return node_id in self.g

    def __len__(self) -> int:
        return self.g.number_of_nodes()

    @property
    def warehouse_version(self) -> str | None:
        return self.meta.get("warehouse_version")

    @property
    def ontology_classes(self) -> dict[str, dict[str, Any]]:
        return self.meta.get("ontology", {}).get("classes", {})

    @property
    def ontology_relations(self) -> dict[str, dict[str, Any]]:
        return self.meta.get("ontology", {}).get("relations", {})

    def class_info(self, cls: str) -> dict[str, Any]:
        return self.ontology_classes.get(cls, {})

    def role(self, cls: str, role: str) -> Any:
        """Property name (or value) playing a semantic role for a class, per ontology."""
        return (self.class_info(cls).get("roles") or {}).get(role)

    def role_value(self, node_id: str, role: str) -> Any:
        attrs = self.g.nodes[node_id]
        prop = self.role(attrs.get("cls", ""), role)
        if not prop or not isinstance(prop, str):
            return None
        return attrs.get(prop, attrs.get(f"p_{prop}"))

    def is_event_class(self, cls: str) -> bool:
        return bool(self.class_info(cls).get("event"))

    def node(self, node_id: str) -> dict[str, Any]:
        return self.g.nodes[node_id]

    def nodes_by_class(self, cls: str) -> list[str]:
        return sorted(n for n, a in self.g.nodes(data=True) if a.get("cls") == cls)

    # --------------------------------------------------------------- mutation
    def upsert_node(
        self,
        cls: str,
        raw_id: Any,
        *,
        label: Any = None,
        props: dict[str, Any] | None = None,
        record_ids: Iterable[str] = (),
        source: str | None = None,
        aliases: Iterable[str] = (),
        valid_from: datetime | None = None,
        valid_to: datetime | None = None,
        replace_props: bool = False,
        history: list[dict[str, Any]] | None = None,
        stub: bool = False,
    ) -> str:
        """Create or merge a node. Conflicting non-null property values keep the first
        value (deterministic row order) and are counted in ``prop_conflicts``."""
        nid = node_key(cls, raw_id)
        rids = [r for r in record_ids if r]
        clean_props = {}
        for k, v in (props or {}).items():
            clean_props[f"p_{k}" if k in RESERVED_NODE_KEYS else k] = v
        if nid not in self.g:
            self.g.add_node(
                nid, cls=cls, id=str(raw_id), label=str(label) if label not in (None, "") else str(raw_id),
                record_id=rids[0] if rids else None, record_ids=list(dict.fromkeys(rids)),
                source=source, sources=[source] if source else [], aliases=[],
                valid_from=valid_from, valid_to=valid_to, **clean_props,
            )
            if stub:
                self.g.nodes[nid]["stub"] = True
        else:
            a = self.g.nodes[nid]
            if stub is False and a.get("stub"):
                a.pop("stub", None)
            for r in rids:
                if r not in a["record_ids"]:
                    a["record_ids"].append(r)
            if a.get("record_id") is None and rids:
                a["record_id"] = rids[0]
            if source and source not in a["sources"]:
                a["sources"].append(source)
                a["source"] = a["source"] or source
            if label not in (None, "") and a.get("label") == a.get("id"):
                a["label"] = str(label)
            for k, v in clean_props.items():
                cur = a.get(k)
                if replace_props or cur is None:
                    a[k] = v
                elif v is not None and cur != v:
                    self.prop_conflicts[f"{cls}.{k}"] += 1
            a["valid_from"] = _min_dt(a.get("valid_from"), valid_from, keep_none=False)
            a["valid_to"] = _max_dt(a.get("valid_to"), valid_to, keep_none=False)
        if history is not None:
            self.g.nodes[nid]["history"] = history
        if aliases:
            self.add_aliases(nid, aliases)
        self._index = None
        return nid

    def add_aliases(self, node_id: str, aliases: Iterable[str]) -> None:
        a = self.g.nodes[node_id]
        for al in aliases:
            al = str(al).strip()
            if al and al not in a["aliases"] and al != a.get("id"):
                a["aliases"].append(al)
        self._index = None

    def upsert_edge(
        self,
        src: str,
        rel: str,
        dst: str,
        *,
        record_ids: Iterable[str] = (),
        valid_from: datetime | None = None,
        valid_to: datetime | None = None,
        source: str = "table",
        table: str | None = None,
        derived: bool = False,
        rule: str | None = None,
        verified: bool = True,
        provenance: list[dict[str, Any]] | None = None,
    ) -> tuple[str, str, str]:
        """Create or merge the edge ``(src, rel, dst)``. Merged validity = hull of both."""
        rids = [r for r in record_ids if r]
        if self.g.has_edge(src, dst, key=rel):
            e = self.g.edges[src, dst, rel]
            for r in rids:
                if r not in e["record_ids"]:
                    e["record_ids"].append(r)
            e["valid_from"] = _min_dt(e.get("valid_from"), valid_from, keep_none=True)
            e["valid_to"] = _max_dt(e.get("valid_to"), valid_to, keep_none=True)
            if table and table not in e.setdefault("tables", []):
                e["tables"].append(table)
            if provenance:
                e.setdefault("provenance", []).extend(provenance)
            e["verified"] = e.get("verified", True) and verified
        else:
            self.g.add_edge(
                src, dst, key=rel, rel=rel, valid_from=valid_from, valid_to=valid_to,
                record_ids=list(dict.fromkeys(rids)), source=source, table=table,
                tables=[table] if table else [], derived=derived, rule=rule, verified=verified,
            )
            if provenance:
                self.g.edges[src, dst, rel]["provenance"] = list(provenance)
        return (src, rel, dst)

    # ------------------------------------------------------------- iteration
    def out_edges(self, node_id: str, rels: Iterable[str] | None = None) -> Iterator[tuple[str, str, str, dict]]:
        rs = set(rels) if rels else None
        for _, v, k, d in self.g.out_edges(node_id, keys=True, data=True):
            if rs is None or k in rs:
                yield node_id, k, v, d

    def in_edges(self, node_id: str, rels: Iterable[str] | None = None) -> Iterator[tuple[str, str, str, dict]]:
        rs = set(rels) if rels else None
        for u, _, k, d in self.g.in_edges(node_id, keys=True, data=True):
            if rs is None or k in rs:
                yield u, k, node_id, d

    def edge_dict(self, src: str, rel: str, dst: str, data: dict | None = None) -> dict[str, Any]:
        """Evidence-ready edge description ({src, rel, dst, valid_from, valid_to, record_ids, ...})."""
        d = data if data is not None else self.g.edges[src, dst, rel]
        out: dict[str, Any] = {
            "src": src, "rel": rel, "dst": dst,
            "valid_from": iso(d.get("valid_from")), "valid_to": iso(d.get("valid_to")),
            "record_ids": list(d.get("record_ids", [])),
            "source": d.get("source"), "tables": list(d.get("tables") or ([d["table"]] if d.get("table") else [])),
            "derived": bool(d.get("derived")), "verified": bool(d.get("verified", True)),
        }
        if d.get("rule"):
            out["rule"] = d["rule"]
        if d.get("provenance"):
            out["provenance"] = json_safe(d["provenance"][:5])
        return out

    def node_summary(self, node_id: str, *, props: Iterable[str] | None = None, max_props: int = 12) -> dict[str, Any]:
        a = self.g.nodes[node_id]
        cls = a.get("cls", "")
        keys = list(props) if props is not None else list(self.class_info(cls).get("display_props") or [])
        if not keys:
            keys = [k for k in a if k not in RESERVED_NODE_KEYS][:max_props]
        out = {
            "node_id": node_id, "cls": cls, "id": a.get("id"), "label": a.get("label"),
            "valid_from": iso(a.get("valid_from")), "valid_to": iso(a.get("valid_to")),
            "record_ids": list(a.get("record_ids", []))[:20],
            "props": {k: json_safe(a.get(k)) for k in keys[:max_props] if a.get(k) is not None},
        }
        if a.get("stub"):
            out["stub"] = True
        return out

    def locators_for(self, record_ids: Iterable[str], limit: int = 50) -> list[dict[str, Any]]:
        out = []
        for rid in record_ids:
            loc = self.record_locators.get(rid)
            if loc:
                out.append({"record_id": rid, **loc})
            if len(out) >= limit:
                break
        return out

    # ---------------------------------------------------------------- lookup
    def _build_index(self) -> dict[str, dict[str, set[str]]]:
        idx: dict[str, dict[str, set[str]]] = {k: defaultdict(set) for k in
                                                ("id", "label", "alias", "c_id", "c_label", "c_alias")}
        for nid, a in self.g.nodes(data=True):
            label = a.get("label")
            labels = [label] if label != a.get("id") else []
            for kind, vals in (("id", [a.get("id")]), ("label", labels), ("alias", a.get("aliases") or [])):
                for v in vals:
                    if v in (None, ""):
                        continue
                    idx[kind][normalize_text(v)].add(nid)
                    c = compact_text(v)
                    if c:
                        idx[f"c_{kind}"][c].add(nid)
        self._index = idx
        return idx

    def lookup(self, query: str, cls: str | Iterable[str] | None = None, *, limit: int = 10,
               fuzzy: bool = False, fuzzy_threshold: float = 88.0) -> list[LookupMatch]:
        """Find nodes by node id, entity id, label or alias (case/diacritic/separator-insensitive).

        Returns matches ordered by tier (exact node id < id < label < alias < compact
        forms < fuzzy). Fuzzy matching is opt-in and only proposes candidates.
        """
        if query is None or str(query).strip() == "":
            return []
        classes = {cls} if isinstance(cls, str) else (set(cls) if cls else None)
        q = str(query).strip()
        found: dict[str, LookupMatch] = {}

        def add(nid: str, matched_on: str, tier: int, score: float = 100.0) -> None:
            a = self.g.nodes[nid]
            if classes and a.get("cls") not in classes:
                return
            if nid not in found or found[nid].tier > tier:
                found[nid] = LookupMatch(nid, a.get("cls", ""), str(a.get("label")), matched_on, tier, score)  # type: ignore[arg-type]

        if q in self.g:
            add(q, "node_id", 0)
        if ":" in q:  # "Equipment:x" with different casing
            c, _, rest = q.partition(":")
            idx = self._index or self._build_index()
            for nid in idx["id"].get(normalize_text(rest), ()):
                if normalize_text(self.g.nodes[nid].get("cls", "")) == normalize_text(c):
                    add(nid, "node_id", 0)
        idx = self._index or self._build_index()
        nq, cq = normalize_text(q), compact_text(q)
        for tier, kind, on in ((1, "id", "id"), (2, "label", "label"), (3, "alias", "alias")):
            for nid in idx[kind].get(nq, ()):
                add(nid, on, tier)
        if cq:
            for tier, kind, on in ((4, "c_id", "id"), (5, "c_label", "label"), (6, "c_alias", "alias")):
                for nid in idx[kind].get(cq, ()):
                    add(nid, on, tier)
        if fuzzy and not found and cq:
            from rapidfuzz import fuzz, process

            keys = list(set(idx["c_id"]) | set(idx["c_label"]) | set(idx["c_alias"]))
            for key, score, _ in process.extract(cq, keys, scorer=fuzz.ratio, limit=limit * 3):
                if score < fuzzy_threshold:
                    continue
                for kind in ("c_id", "c_label", "c_alias"):
                    for nid in idx[kind].get(key, ()):
                        add(nid, "fuzzy", 9, float(score))
        return sorted(found.values(), key=lambda m: (m.tier, -m.score, m.node_id))[:limit]

    def resolve(self, query: str, cls: str | Iterable[str] | None = None) -> ResolveResult:
        """Resolve to exactly one node. Ambiguity is reported, never auto-picked."""
        matches = self.lookup(query, cls, limit=25)
        if not matches:
            fz = self.lookup(query, cls, limit=5, fuzzy=True)
            return ResolveResult("not_found", None, fz)
        best_tier = matches[0].tier
        best = [m for m in matches if m.tier == best_tier]
        if len(best) == 1:
            return ResolveResult("resolved", best[0].node_id, matches)
        return ResolveResult("ambiguous", None, best)

    # ----------------------------------------------------------------- stats
    def stats(self) -> dict[str, Any]:
        by_cls = Counter(a.get("cls") for _, a in self.g.nodes(data=True))
        by_rel = Counter(k for _, _, k in self.g.edges(keys=True))
        derived = sum(1 for *_, d in self.g.edges(keys=True, data=True) if d.get("derived"))
        unverified = sum(1 for *_, d in self.g.edges(keys=True, data=True) if not d.get("verified", True))
        no_prov = sum(1 for *_, d in self.g.edges(keys=True, data=True)
                      if not d.get("record_ids") and not d.get("provenance"))
        return {
            "nodes": self.g.number_of_nodes(),
            "edges": self.g.number_of_edges(),
            "nodes_by_class": dict(sorted(by_cls.items())),
            "edges_by_rel": dict(sorted(by_rel.items())),
            "derived_edges": derived,
            "unverified_edges": unverified,
            "edges_without_provenance": no_prov,
            "prop_conflicts": dict(sorted(self.prop_conflicts.items())),
        }

    # ------------------------------------------------------------ persistence
    def save(self, version_dir: str | Path) -> Path:
        d = Path(version_dir)
        d.mkdir(parents=True, exist_ok=True)
        payload = {"format": FORMAT_VERSION, "graph": self.g, "meta": self.meta,
                   "record_locators": self.record_locators, "prop_conflicts": dict(self.prop_conflicts)}
        tmp = d / (GRAPH_FILE + ".tmp")
        with tmp.open("wb") as f:
            pickle.dump(payload, f, protocol=pickle.HIGHEST_PROTOCOL)
        tmp.replace(d / GRAPH_FILE)
        (d / GRAPH_META_FILE).write_text(
            json.dumps(json_safe({**{k: v for k, v in self.meta.items() if k != "ontology"},
                                  "stats": self.stats()}), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        return d / GRAPH_FILE

    @classmethod
    def load(cls, version_dir: str | Path) -> "IndustrialGraph":
        p = Path(version_dir)
        p = p if p.name == GRAPH_FILE else p / GRAPH_FILE
        with p.open("rb") as f:
            payload = pickle.load(f)  # trusted: written by save() into our own version dir
        if payload.get("format") != FORMAT_VERSION:
            raise ValueError(f"unsupported graph format {payload.get('format')}")
        ig = cls(payload["graph"], payload["meta"], payload["record_locators"])
        ig.prop_conflicts = Counter(payload.get("prop_conflicts", {}))
        return ig


def _min_dt(a: datetime | None, b: datetime | None, *, keep_none: bool) -> datetime | None:
    """Earliest of two bounds. With ``keep_none`` a ``None`` (unbounded) wins."""
    if a is None or b is None:
        return None if keep_none else (a or b)
    return min(a, b)


def _max_dt(a: datetime | None, b: datetime | None, *, keep_none: bool) -> datetime | None:
    if a is None or b is None:
        return None if keep_none else (a or b)
    return max(a, b)
