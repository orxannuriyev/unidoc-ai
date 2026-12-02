"""Typed industrial semantic layer (``semantic_layer.yaml``) validated against the canonical schema.

What it provides
----------------
* :class:`SemanticLayer` — glossary (EN + AZ), entity descriptions, valid joins (derived
  from canonical ``references`` + declared extra joins), temporal semantics, units and
  metric definitions (formula, required inputs, grains, assumptions).
* :meth:`SemanticLayer.metric` — metric by key or any EN/AZ alias.
* :meth:`SemanticLayer.joins_for` — minimal join tree connecting a set of tables.
* :meth:`SemanticLayer.glossary_lookup` — term spotting in free text, robust to case,
  Azerbaijani diacritics and inflection (``dayanmaların`` -> ``dayanma``,
  ``nasazlığı`` -> ``nasazlıq``) plus a conservative fuzzy fallback for typos.
* :meth:`SemanticLayer.compact_context` — a token-budgeted schema/semantics brief for
  Text-to-SQL prompts, focused on the tables the question is about.

Validation is strict: every table, column and allowed category value referenced in the
YAML must exist in ``canonical_schema.yaml``; :class:`SemanticLayerError` lists all
problems at once.
"""
from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable, Literal

import networkx as nx
import yaml
from pydantic import BaseModel, Field, field_validator
from rapidfuzz import fuzz, process

from nexus.documents.textnorm import fold
from nexus.ingest.canonical import SCHEMA_PATH, CanonicalSchema, parse_schema

__all__ = [
    "LAYER_PATH",
    "DIMENSIONS",
    "TIME_GRAINS",
    "SemanticLayerError",
    "GlossaryTarget",
    "GlossaryTerm",
    "GlossaryMatch",
    "MetricDef",
    "JoinDef",
    "TableTemporal",
    "SemanticLayer",
    "load_canonical_schema",
    "load_semantic_layer",
    "az_stem_candidates",
    "tokenize",
]

LAYER_PATH = Path(__file__).resolve().parent / "semantic_layer.yaml"
DIMENSIONS: tuple[str, ...] = ("site", "line", "equipment", "product")
TIME_GRAINS: tuple[str, ...] = ("day", "week", "month")


class SemanticLayerError(ValueError):
    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("invalid semantic layer:\n- " + "\n- ".join(problems))


# --------------------------------------------------------------------------- canonical schema


_MISSING_SPACE_RE = re.compile(r"^(\s+[\w]+):\{", re.MULTILINE)


@lru_cache(maxsize=4)
def load_canonical_schema(path: str | None = None) -> CanonicalSchema:
    """Load ``canonical_schema.yaml`` tolerating the ``key:{...}`` flow-mapping typo
    (missing space after the colon), which strict YAML rejects. Semantics are unchanged."""
    p = Path(path) if path else SCHEMA_PATH
    text = p.read_text(encoding="utf-8")
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError:
        doc = yaml.safe_load(_MISSING_SPACE_RE.sub(r"\1: {", text))
    return parse_schema(doc)


# --------------------------------------------------------------------------- text helpers

_TOKEN_RE = re.compile(r"[^\W_]+(?:[-'][^\W_]+)*", re.UNICODE)

#: folded Azerbaijani suffixes (ə->e, ı->i, ü->u, ö->o, ğ->g, ş->s, ç->c), longest first
_AZ_SUFFIXES: tuple[str, ...] = tuple(sorted({
    # plural
    "lar", "ler",
    # genitive / accusative / dative / locative / ablative / instrumental / equative
    "nin", "nun", "in", "un", "ni", "nu", "yi", "yu", "i", "u",
    "na", "ne", "ya", "ye", "a", "e",
    "nda", "nde", "da", "de", "ta", "te",
    "ndan", "nden", "dan", "den", "tan", "ten",
    "la", "le", "yla", "yle", "ca", "ce", "dek", "deki", "daki",
    # possessive
    "im", "um", "imiz", "umuz", "iniz", "unuz", "si", "su", "sin", "sun", "lari", "leri",
    "sinda", "sinde", "sindan", "sinden", "sinin", "sunun",
    # common verb / participle endings
    "di", "du", "ti", "tu", "dir", "dur", "ib", "ub", "mis", "mus", "ir", "ur", "ar", "er",
    "an", "en", "yan", "yen", "dik", "duk", "mi", "mu",
}, key=len, reverse=True))

#: final-consonant alternations after a vowel-initial suffix was removed (nasazlığı -> nasazlıq)
_ALTERNATIONS: dict[str, tuple[str, ...]] = {"g": ("q", "k"), "y": ("k",)}

_EN_SUFFIXES: tuple[tuple[str, str], ...] = (("ies", "y"), ("es", ""), ("s", ""), ("ed", ""), ("ing", ""))


def tokenize(text: str) -> list[tuple[str, int, int]]:
    """Folded word tokens with their (start, end) spans in the ORIGINAL text."""
    folded = fold(text)  # length-preserving
    return [(m.group(0), m.start(), m.end()) for m in _TOKEN_RE.finditer(folded)]


def az_stem_candidates(token: str, min_len: int = 3, max_depth: int = 4) -> set[str]:
    """All plausible stems of a folded token (AZ suffix chains + simple EN plural/tense)."""
    tok = fold(token)
    out = {tok}
    for suf, rep in _EN_SUFFIXES:
        if tok.endswith(suf) and len(tok) - len(suf) + len(rep) >= min_len:
            stem = tok[: -len(suf)] + rep
            out.add(stem)
            if not rep and len(stem) > 3 and stem[-1] == stem[-2] and stem[-1] not in "aeiou":
                out.add(stem[:-1])  # running -> run, stopped -> stop
    queue: deque[tuple[str, int]] = deque([(tok, 0)])
    while queue:
        cur, d = queue.popleft()
        if d >= max_depth:
            continue
        for suf in _AZ_SUFFIXES:
            if cur.endswith(suf) and len(cur) - len(suf) >= min_len:
                stem = cur[: -len(suf)]
                variants = [stem]
                if suf[0] in "aeiuoy" and stem[-1] in _ALTERNATIONS:
                    variants += [stem[:-1] + r for r in _ALTERNATIONS[stem[-1]]]
                for v in variants:
                    if v not in out:
                        out.add(v)
                        queue.append((v, d + 1))
    if "'" in tok:  # noyabr'da
        out |= az_stem_candidates(tok.split("'", 1)[0], min_len, max_depth)
    return out


# --------------------------------------------------------------------------- models


class GlossaryTarget(BaseModel):
    table: str
    column: str | None = None
    op: Literal["=", "in", "sql"] | None = None
    value: Any = None
    sql: str | None = None

    def predicate(self, alias: str | None = None, as_of_date: str | None = None) -> str | None:
        """SQL predicate for value targets (``None`` for entity/attribute targets)."""
        a = alias or self.table
        if self.op == "sql" and self.sql:
            return self.sql.replace("{alias}", a).replace("{as_of_date}", as_of_date or "{as_of_date}")
        if self.op == "=" and self.column:
            return f"{a}.{self.column} = {_sql_lit(self.value)}"
        if self.op == "in" and self.column:
            vals = self.value if isinstance(self.value, list) else [self.value]
            return f"{a}.{self.column} IN (" + ", ".join(_sql_lit(v) for v in vals) + ")"
        return None

    def describe(self) -> str:
        p = self.predicate(alias=self.table)
        if p:
            return p
        return f"main.{self.table}" + (f".{self.column}" if self.column else "")


def _sql_lit(v: Any) -> str:
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float)):
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"


class GlossaryTerm(BaseModel):
    id: str
    kind: Literal["entity", "attribute", "value", "metric"]
    en: list[str] = Field(default_factory=list)
    az: list[str] = Field(default_factory=list)
    maps_to: list[GlossaryTarget] = Field(default_factory=list)
    metric: str | None = None
    note: str | None = None
    description: dict[str, str] = Field(default_factory=dict, description="plain-language meaning per language")

    @property
    def forms(self) -> list[str]:
        return list(dict.fromkeys(self.en + self.az))


class GlossaryMatch(BaseModel):
    term_id: str
    kind: str
    text: str = Field(description="matched span of the original text")
    start: int
    end: int
    form: str = Field(description="glossary form that matched")
    lang: Literal["en", "az"]
    score: float = Field(description="1.0 exact/inflected, <1 fuzzy")
    targets: list[GlossaryTarget] = Field(default_factory=list)
    metric: str | None = None

    @property
    def tables(self) -> list[str]:
        return list(dict.fromkeys(t.table for t in self.targets))


class MetricDef(BaseModel):
    name: str
    label: dict[str, str]
    aliases: dict[str, list[str]] = Field(default_factory=dict)
    unit: str
    direction: Literal["higher_is_better", "lower_is_better"]
    formula: str
    fact_table: str
    required: list[str]
    dimensions: list[str] = Field(default_factory=list)
    time_grains: list[str] = Field(default_factory=list)
    components: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    parameters: dict[str, Any] = Field(default_factory=dict)

    @field_validator("dimensions")
    @classmethod
    def _dims(cls, v: list[str]) -> list[str]:
        bad = [d for d in v if d not in DIMENSIONS]
        if bad:
            raise ValueError(f"unknown dimensions {bad}; allowed {DIMENSIONS}")
        return v

    @field_validator("time_grains")
    @classmethod
    def _grains(cls, v: list[str]) -> list[str]:
        bad = [g for g in v if g not in TIME_GRAINS]
        if bad:
            raise ValueError(f"unknown time grains {bad}; allowed {TIME_GRAINS}")
        return v

    @property
    def required_columns(self) -> list[tuple[str, str]]:
        return [tuple(r.split(".", 1)) for r in self.required]  # type: ignore[misc]

    @property
    def required_tables(self) -> list[str]:
        return list(dict.fromkeys([self.fact_table] + [t for t, _ in self.required_columns]))

    def all_aliases(self) -> list[str]:
        return list(dict.fromkeys([self.name, self.name.replace("_", " ")] + [a for v in self.aliases.values() for a in v]))


class JoinDef(BaseModel):
    left_table: str
    right_table: str
    kind: Literal["foreign_key", "temporal", "shared_key"] = "foreign_key"
    left_column: str | None = None
    right_column: str | None = None
    condition: str | None = Field(default=None, description="template with {left}/{right} for non-key joins")
    cardinality: str = "many_to_one"
    note: str | None = None

    def on(self, left_alias: str | None = None, right_alias: str | None = None) -> str:
        la, ra = left_alias or self.left_table, right_alias or self.right_table
        if self.condition:
            return self.condition.replace("{left}", la).replace("{right}", ra)
        return f"{la}.{self.left_column} = {ra}.{self.right_column}"

    def reversed(self) -> "JoinDef":
        cond = None
        if self.condition:
            cond = self.condition.replace("{left}", "\0").replace("{right}", "{left}").replace("\0", "{right}")
        card = {"many_to_one": "one_to_many", "one_to_many": "many_to_one"}.get(self.cardinality, self.cardinality)
        return JoinDef(left_table=self.right_table, right_table=self.left_table, kind=self.kind,
                       left_column=self.right_column, right_column=self.left_column, condition=cond,
                       cardinality=card, note=self.note)

    def describe(self) -> str:
        return f"{self.left_table} ⋈ {self.right_table} ON {self.on()}" + (f"  -- {self.note}" if self.note else "")


class TableTemporal(BaseModel):
    start: str
    end: str | None = None
    kind: Literal["interval", "point", "snapshot"] = "point"
    duration_column: str | None = None
    due: str | None = None
    done: str | None = None


class EntityInfo(BaseModel):
    label_az: str | None = None
    description: str = ""
    display_column: str | None = None
    grain: str | None = None


# --------------------------------------------------------------------------- the layer


@dataclass
class _Form:
    term_id: str
    kind: str
    words: tuple[str, ...]      # folded words
    raw: str
    lang: str


@dataclass
class SemanticLayer:
    canonical: CanonicalSchema
    glossary: list[GlossaryTerm]
    entities: dict[str, EntityInfo]
    metrics: dict[str, MetricDef]
    extra_joins: list[JoinDef]
    temporal: dict[str, TableTemporal]
    temporal_meta: dict[str, Any]
    units: dict[str, Any]
    raw: dict[str, Any] = field(default_factory=dict)
    _forms: list[_Form] = field(default_factory=list, repr=False)
    _word_forms: dict[str, list[_Form]] = field(default_factory=dict, repr=False)
    _join_graph: nx.Graph | None = field(default=None, repr=False)

    # ---- construction --------------------------------------------------------------
    @classmethod
    def from_dict(cls, doc: dict[str, Any], canonical: CanonicalSchema) -> "SemanticLayer":
        problems: list[str] = []

        def _try(label: str, fn: Any) -> Any:
            try:
                return fn()
            except Exception as e:  # pydantic errors -> problems list
                problems.append(f"{label}: {e}")
                return None

        glossary = [g for g in (_try(f"glossary[{i}]", lambda d=d: GlossaryTerm.model_validate(d))
                                for i, d in enumerate(doc.get("glossary") or [])) if g is not None]
        metrics: dict[str, MetricDef] = {}
        for name, spec in (doc.get("metrics") or {}).items():
            m = _try(f"metrics.{name}", lambda n=name, s=spec: MetricDef.model_validate({"name": n, **(s or {})}))
            if m is not None:
                metrics[name] = m
        entities = {k: e for k, e in ((k, _try(f"entities.{k}", lambda v=v: EntityInfo.model_validate(v or {})))
                                      for k, v in (doc.get("entities") or {}).items()) if e is not None}
        extra = [j for j in (_try(f"extra_joins[{i}]", lambda d=d: JoinDef.model_validate(
            {"left_table": d.get("left"), "right_table": d.get("right"), "kind": d.get("kind", "temporal"),
             "condition": d.get("condition"), "cardinality": d.get("cardinality", "many_to_many"),
             "note": d.get("note")})) for i, d in enumerate(doc.get("extra_joins") or [])) if j is not None]
        tmeta = dict(doc.get("temporal") or {})
        temporal = {k: t for k, t in ((k, _try(f"temporal.tables.{k}", lambda v=v: TableTemporal.model_validate(v)))
                                      for k, v in (tmeta.pop("tables", None) or {}).items()) if t is not None}
        layer = cls(canonical=canonical, glossary=glossary, entities=entities, metrics=metrics, extra_joins=extra,
                    temporal=temporal, temporal_meta=tmeta, units=dict(doc.get("units") or {}), raw=doc)
        problems += layer._validate()
        if problems:
            raise SemanticLayerError(problems)
        layer._build_index()
        return layer

    def financial_parameter_names(self, name: str) -> list[str]:
        """Canonical financial parameter ``name`` and its aliases (raw, as written in the layer)."""
        spec = (self.raw.get("financial_parameters") or {}).get(name) or {}
        return [name, *[str(a) for a in (spec.get("aliases") or [])]]

    def financial_parameter_key(self, text: Any) -> str | None:
        """Canonical name of a source parameter label ("Стоимость простоя (час)" -> downtime_cost_per_hour)."""
        from nexus.ingest.text import norm_key  # noqa: PLC0415 - shared transliterating normalizer

        k = norm_key(str(text or ""))
        if not k:
            return None
        for name in (self.raw.get("financial_parameters") or {}):
            if k in {norm_key(a) for a in self.financial_parameter_names(name)}:
                return name
        return None

    def _col_exists(self, table: str, column: str) -> bool:
        t = self.canonical.tables.get(table)
        return bool(t and column in t.columns)

    def _validate(self) -> list[str]:
        p: list[str] = []
        tables = self.canonical.tables
        seen: set[str] = set()
        for g in self.glossary:
            if g.id in seen:
                p.append(f"glossary: duplicate id {g.id}")
            seen.add(g.id)
            if not g.forms:
                p.append(f"glossary.{g.id}: no terms")
            if g.kind == "metric" and g.metric not in self.metrics:
                p.append(f"glossary.{g.id}: unknown metric {g.metric}")
            for t in g.maps_to:
                if t.table not in tables:
                    p.append(f"glossary.{g.id}: unknown table {t.table}")
                    continue
                if t.column and not self._col_exists(t.table, t.column):
                    p.append(f"glossary.{g.id}: unknown column {t.table}.{t.column}")
                    continue
                if t.op in ("=", "in") and t.column:
                    allowed = tables[t.table].columns[t.column].allowed
                    vals = t.value if isinstance(t.value, list) else [t.value]
                    bad = [v for v in vals if allowed and v not in allowed]
                    if bad:
                        p.append(f"glossary.{g.id}: value(s) {bad} not allowed for {t.table}.{t.column} {list(allowed)}")
                if t.op == "sql":
                    for col in re.findall(r"\{alias\}\.(\w+)", t.sql or ""):
                        if not self._col_exists(t.table, col):
                            p.append(f"glossary.{g.id}: sql references unknown column {t.table}.{col}")
        for name in self.entities:
            if name not in tables:
                p.append(f"entities: unknown table {name}")
            elif (dc := self.entities[name].display_column) and not self._col_exists(name, dc):
                p.append(f"entities.{name}: unknown display_column {dc}")
        for name, m in self.metrics.items():
            if m.fact_table not in tables:
                p.append(f"metrics.{name}: unknown fact_table {m.fact_table}")
            for r in m.required:
                if "." not in r:
                    p.append(f"metrics.{name}: required '{r}' must be table.column")
                    continue
                t, c = r.split(".", 1)
                if not self._col_exists(t, c):
                    p.append(f"metrics.{name}: unknown required column {r}")
            for comp in m.components:
                if comp not in self.metrics:
                    p.append(f"metrics.{name}: unknown component {comp}")
        for j in self.extra_joins:
            for side in (j.left_table, j.right_table):
                if side not in tables:
                    p.append(f"extra_joins: unknown table {side}")
            for alias, col in re.findall(r"\{(left|right)\}\.(\w+)", j.condition or ""):
                tbl = j.left_table if alias == "left" else j.right_table
                if tbl in tables and not self._col_exists(tbl, col):
                    p.append(f"extra_joins: unknown column {tbl}.{col}")
        for name, t in self.temporal.items():
            if name not in tables:
                p.append(f"temporal: unknown table {name}")
                continue
            for col in (t.start, t.end, t.duration_column, t.due, t.done):
                if col and not self._col_exists(name, col):
                    p.append(f"temporal.{name}: unknown column {col}")
            canon_tc = tables[name].time_column
            if canon_tc and canon_tc != t.start:
                p.append(f"temporal.{name}: start {t.start} differs from canonical time_column {canon_tc}")
        return p

    def _build_index(self) -> None:
        forms: list[_Form] = []
        for g in self.glossary:
            for lang, items in (("en", g.en), ("az", g.az)):
                for f in items:
                    words = tuple(w for w, _, _ in tokenize(f))
                    if words:
                        forms.append(_Form(g.id, g.kind, words, f, lang))
        for m in self.metrics.values():
            for lang in ("en", "az"):
                for f in m.aliases.get(lang, []):
                    words = tuple(w for w, _, _ in tokenize(f))
                    if words:
                        forms.append(_Form(f"metric:{m.name}", "metric", words, f, lang))
            for f in (m.name, m.name.replace("_", " ")):
                words = tuple(w for w, _, _ in tokenize(f))
                forms.append(_Form(f"metric:{m.name}", "metric", words, f, "en"))
        # longest forms first => greedy longest match
        forms.sort(key=lambda f: (-len(f.words), -sum(len(w) for w in f.words)))
        self._forms = forms
        idx: dict[str, list[_Form]] = {}
        for f in forms:
            idx.setdefault(f.words[0], []).append(f)
        self._word_forms = idx

    # ---- metrics -------------------------------------------------------------------
    def metric(self, name: str) -> MetricDef:
        """Metric by key or by any EN/AZ alias (case/diacritics-insensitive)."""
        if name in self.metrics:
            return self.metrics[name]
        key = fold(name).strip().replace("-", " ")
        for m in self.metrics.values():
            if key in {fold(a) for a in m.all_aliases()}:
                return m
        hits = [h for h in self.glossary_lookup(name) if h.metric]
        if hits:
            return self.metrics[hits[0].metric]  # type: ignore[index]
        sugg = [s for s, sc, _ in process.extract(key, list(self.metrics), scorer=fuzz.WRatio, limit=3) if sc >= 60]
        raise KeyError(f"unknown metric {name!r}" + (f"; did you mean {', '.join(sugg)}?" if sugg else ""))

    def metric_names(self) -> list[str]:
        return list(self.metrics)

    # ---- joins ---------------------------------------------------------------------
    def joins(self) -> list[JoinDef]:
        """All valid joins: canonical foreign keys (child -> parent) + declared extra joins."""
        out: list[JoinDef] = []
        for t in self.canonical.tables.values():
            for c in t.reference_columns():
                rt, rc = c.references  # type: ignore[misc]
                if rt in self.canonical.tables:
                    out.append(JoinDef(left_table=t.name, right_table=rt, left_column=c.name, right_column=rc,
                                       kind="foreign_key", cardinality="many_to_one"))
        return out + list(self.extra_joins)

    def _graph(self) -> nx.Graph:
        if self._join_graph is None:
            g = nx.Graph()
            g.add_nodes_from(self.canonical.tables)
            weight = {"foreign_key": 1.0, "shared_key": 2.5, "temporal": 3.0}
            for j in self.joins():
                w = weight[j.kind]
                if g.has_edge(j.left_table, j.right_table):
                    if g[j.left_table][j.right_table]["weight"] <= w:
                        continue
                g.add_edge(j.left_table, j.right_table, weight=w, join=j)
            self._join_graph = g
        return self._join_graph

    def join_between(self, a: str, b: str) -> JoinDef | None:
        g = self._graph()
        if not g.has_edge(a, b):
            return None
        j: JoinDef = g[a][b]["join"]
        return j if j.left_table == a else j.reversed()

    def joins_for(self, tables: Iterable[str]) -> list[JoinDef]:
        """Minimal (approximate Steiner) join tree connecting ``tables``.

        Returned joins are ordered so that each join's ``left_table`` is already part of
        the FROM clause: start with the first table and append joins in order.
        Raises ``KeyError`` for unknown tables and :class:`SemanticLayerError` when tables
        cannot be connected.
        """
        terms = list(dict.fromkeys(tables))
        for t in terms:
            if t not in self.canonical.tables:
                sugg = process.extractOne(t, list(self.canonical.tables), scorer=fuzz.WRatio)
                raise KeyError(f"unknown table {t!r}" + (f"; did you mean {sugg[0]}?" if sugg and sugg[1] >= 60 else ""))
        if len(terms) <= 1:
            return []
        g = self._graph()
        tree_nodes = {terms[0]}
        edges: list[tuple[str, str]] = []
        remaining = [t for t in terms[1:] if t not in tree_nodes]
        while remaining:
            best: tuple[float, list[str]] | None = None
            for target in remaining:
                try:
                    dist, path = nx.multi_source_dijkstra(g, tree_nodes, target=target, weight="weight")
                except nx.NetworkXNoPath:
                    raise SemanticLayerError([f"no valid join path from {sorted(tree_nodes)} to {target}"]) from None
                if best is None or dist < best[0]:
                    best = (dist, path)
            assert best is not None
            path = best[1]
            for a, b in zip(path, path[1:]):
                if b not in tree_nodes:
                    edges.append((a, b))
                    tree_nodes.add(b)
            remaining = [t for t in remaining if t not in tree_nodes]
        return [self.join_between(a, b) for a, b in edges]  # type: ignore[misc]

    def join_sql(self, tables: Iterable[str], aliases: dict[str, str] | None = None, schema: str = "main") -> str:
        """``FROM main.a a JOIN main.b b ON ...`` for the minimal join tree of ``tables``."""
        terms = list(dict.fromkeys(tables))
        aliases = dict(aliases or {})
        joins = self.joins_for(terms)
        for t in terms + [j.right_table for j in joins]:
            aliases.setdefault(t, t)
        sql = f"FROM {schema}.{terms[0]} {aliases[terms[0]]}"
        for j in joins:
            sql += f" LEFT JOIN {schema}.{j.right_table} {aliases[j.right_table]} ON {j.on(aliases[j.left_table], aliases[j.right_table])}"
        return sql

    # ---- glossary ------------------------------------------------------------------
    def glossary_lookup(self, text: str, fuzzy: bool = True) -> list[GlossaryMatch]:
        """Find glossary terms and metric aliases in ``text`` (EN + AZ, inflection-aware).

        Greedy longest-match, non-overlapping; results are ordered by position.
        """
        toks = tokenize(text)
        cands = [az_stem_candidates(w) if len(w) > 3 else {w} for w, _, _ in toks]
        used = [False] * len(toks)
        matches: list[GlossaryMatch] = []
        # exact / inflected
        for i in range(len(toks)):
            if used[i]:
                continue
            best: tuple[_Form, int] | None = None
            first_keys = cands[i]
            for key in first_keys:
                for f in self._word_forms.get(key, []):
                    k = len(f.words)
                    if i + k > len(toks) or any(used[i:i + k]):
                        continue
                    if all(f.words[j] in cands[i + j] if j else True for j in range(k)):
                        if best is None or (len(f.words), sum(map(len, f.words))) > (len(best[0].words), sum(map(len, best[0].words))):
                            best = (f, k)
            if best is not None:
                f, k = best
                for j in range(i, i + k):
                    used[j] = True
                matches.append(self._mk_match(text, toks, i, k, f, 1.0))
        # conservative fuzzy fallback for single long words (typos)
        if fuzzy:
            singles: dict[str, _Form] = {}
            for f in self._forms:  # glossary forms precede metric aliases => entity wins ties
                if len(f.words) == 1 and len(f.words[0]) >= 5:
                    singles.setdefault(f.words[0], f)
            keys = list(singles)
            for i, (w, _, _) in enumerate(toks):
                if used[i] or len(w) < 6:
                    continue
                best_score, best_form = 0.0, None
                for cand in cands[i]:
                    if len(cand) < 5:
                        continue
                    hit = process.extractOne(cand, keys, scorer=fuzz.ratio, score_cutoff=88)
                    if hit and hit[1] > best_score:
                        best_score, best_form = hit[1], singles[hit[0]]
                if best_form is not None:
                    used[i] = True
                    matches.append(self._mk_match(text, toks, i, 1, best_form, round(best_score / 100 * 0.9, 3)))
        matches.sort(key=lambda m: m.start)
        return matches

    def _mk_match(self, text: str, toks: list[tuple[str, int, int]], i: int, k: int, f: _Form, score: float) -> GlossaryMatch:
        start, end = toks[i][1], toks[i + k - 1][2]
        if f.kind == "metric":
            mname = f.term_id.split(":", 1)[1]
            m = self.metrics[mname]
            targets = [GlossaryTarget(table=t) for t in m.required_tables]
            return GlossaryMatch(term_id=f.term_id, kind="metric", text=text[start:end], start=start, end=end,
                                 form=f.raw, lang=f.lang, score=score, targets=targets, metric=mname)
        term = next(g for g in self.glossary if g.id == f.term_id)
        return GlossaryMatch(term_id=term.id, kind=term.kind, text=text[start:end], start=start, end=end, form=f.raw,
                             lang=f.lang, score=score, targets=list(term.maps_to), metric=term.metric)

    # ---- temporal ------------------------------------------------------------------
    def time_column(self, table: str) -> str | None:
        t = self.temporal.get(table)
        return t.start if t else self.canonical.tables[table].time_column

    # ---- prompt context --------------------------------------------------------------
    def compact_context(self, question: str, max_tokens: int = 1500, as_of: Any = None) -> str:
        """Token-budgeted brief for Text-to-SQL: relevant tables/columns, joins, glossary hits,
        metric formulas and temporal rules. ~4 characters per token is assumed."""
        budget = max(200, int(max_tokens)) * 4
        matches = self.glossary_lookup(question)
        rel: list[str] = []
        for m in matches:
            rel += m.tables
        rel = list(dict.fromkeys(rel))
        join_defs: list[JoinDef] = []
        if len(rel) > 1:
            try:
                join_defs = self.joins_for(rel)
            except SemanticLayerError:
                join_defs = []
        tables = list(dict.fromkeys(rel + [j.right_table for j in join_defs]))
        as_of_s = str(as_of) if as_of is not None else "latest event timestamp in the data (see meta.build_info key 'as_of')"

        rules = [
            "## Rules",
            "- DuckDB SQL, ONE read-only SELECT. Tables live in schema main (e.g. main.downtime_event).",
            "- Exclude ingestion duplicates: coalesce(<alias>._is_duplicate, false) = false.",
            "- Every row has lineage columns _record_id, _source_file, _source_sheet, _source_row; keep them for row-level answers.",
            f"- 'Today/yesterday/last week' are relative to as_of = {as_of_s}; never use now()/current_date.",
            "- Timestamps are UTC-naive; time windows are half-open [start, end).",
        ]
        sec_tables: list[str] = ["## Relevant tables"] if tables else []
        for t in tables:
            sec_tables.append(self._table_brief(t))
        sec_joins = ["## Valid joins"] + [f"- {j.describe()}" for j in join_defs] if join_defs else []
        hints: list[str] = []
        metric_lines: list[str] = []
        for m in matches:
            if m.metric:
                md = self.metrics[m.metric]
                metric_lines.append(f"- {md.name} ('{m.text}'): {md.formula}; unit {md.unit}")
            else:
                desc = "; ".join(t.describe() for t in m.targets)
                hints.append(f"- '{m.text}' -> {desc}")
        sec_hints = ["## Term mapping"] + hints if hints else []
        sec_metrics = ["## Metrics (prefer the KPI tool for these)"] + list(dict.fromkeys(metric_lines)) if metric_lines else []
        others = [t for t in self.canonical.tables if t not in tables]
        sec_other = ["## Other tables", ", ".join(others)] if others else []

        sections = [rules, sec_hints, sec_metrics, sec_tables, sec_joins, sec_other]
        out: list[str] = []
        used = 0
        for sec in sections:
            for line in sec:
                if used + len(line) + 1 > budget:
                    out.append("…(truncated to fit token budget)")
                    return "\n".join(out)
                out.append(line)
                used += len(line) + 1
        return "\n".join(out)

    def _table_brief(self, name: str) -> str:
        t = self.canonical.tables[name]
        info = self.entities.get(name)
        tmp = self.temporal.get(name)
        head = f"main.{name}: {info.description if info and info.description else t.description}".strip()
        if tmp:
            head += f" [time: {tmp.start}" + (f"..{tmp.end}" if tmp.end else "") + f", {tmp.kind}]"
        cols = []
        for c in t.columns.values():
            s = f"{c.name} {c.duck_type}"
            if c.unit:
                s += f" ({c.unit})"
            if c.allowed:
                s += " {" + "|".join(c.allowed) + "}"
            if c.references:
                s += f" ->{c.references[0]}"
            cols.append(s)
        return head + "\n  cols: " + ", ".join(cols)


# --------------------------------------------------------------------------- loading


@lru_cache(maxsize=4)
def _load_cached(path: str, schema_path: str | None) -> SemanticLayer:
    doc = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    return SemanticLayer.from_dict(doc, load_canonical_schema(schema_path))


def load_semantic_layer(source: Any = None, schema_path: str | Path | None = None) -> SemanticLayer:
    """Load and validate the semantic layer (cached).

    ``source`` may be a path to a YAML file or anything else (e.g. an ``AppContext``,
    which the context's lazy loader passes) — then the packaged ``semantic_layer.yaml``
    is used.
    """
    path = Path(source) if isinstance(source, (str, Path)) else LAYER_PATH
    return _load_cached(str(path), str(schema_path) if schema_path else None)
