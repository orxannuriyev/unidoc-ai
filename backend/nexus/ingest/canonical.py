"""Typed loader for ``semantic/canonical_schema.yaml`` (the canonical data-model CONTRACT).

The ingestion pipeline creates every canonical table defined here (even when no
source maps to it) with exactly these column names, DuckDB types derived from
the declared logical types, and the lineage columns below.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

SCHEMA_PATH = Path(__file__).resolve().parents[1] / "semantic" / "canonical_schema.yaml"

#: logical type -> DuckDB type
DUCK_TYPES: dict[str, str] = {
    "id": "VARCHAR",
    "text": "VARCHAR",
    "category": "VARCHAR",
    "int": "BIGINT",
    "float": "DOUBLE",
    "ts": "TIMESTAMP",
    "date": "DATE",
    "bool": "BOOLEAN",
}

#: lineage columns appended to every canonical table (order matters for DDL)
LINEAGE_COLUMNS: list[tuple[str, str]] = [
    ("_record_id", "VARCHAR"),
    ("_source_id", "VARCHAR"),
    ("_source_file", "VARCHAR"),
    ("_source_sheet", "VARCHAR"),
    ("_source_row", "INTEGER"),
    ("_is_duplicate", "BOOLEAN"),
]

#: suffix for columns that keep the original reference value next to the resolved canonical id
RAW_SUFFIX = "_raw"


@dataclass(frozen=True)
class CanonicalColumn:
    name: str
    type: str
    synonyms: tuple[str, ...] = ()
    references: tuple[str, str] | None = None  # (table, column)
    unit: str | None = None
    allowed: tuple[str, ...] = ()
    note: str | None = None
    #: ``(via reference column of this table, column of the referenced table)`` — see schema docs
    fill_from: tuple[str, str] | None = None
    #: polymorphic reference: the value names an entity of ONE of these tables (tried in order),
    #: or a wildcard ('*'); resolved like a reference, original kept in ``<col>_raw``
    references_any: tuple[str, ...] = ()

    @property
    def duck_type(self) -> str:
        return DUCK_TYPES.get(self.type, "VARCHAR")

    @property
    def ref_table(self) -> str | None:
        return self.references[0] if self.references else None


@dataclass(frozen=True)
class DeriveRule:
    """Project rows of a table from rows of a ``parent`` table (``derive_from`` in the schema)."""

    parent: str
    key: str                                    # parent column holding this table's primary key
    synthesize_key_from: str | None = None      # parent column used as key when ``key`` is empty
    when: tuple[tuple[str, tuple[str, ...]], ...] = ()
    require: tuple[str, ...] = ()
    columns: tuple[tuple[str, str], ...] = ()   # (this column, parent column)

    @property
    def column_map(self) -> dict[str, str]:
        return dict(self.columns)


@dataclass(frozen=True)
class CanonicalTable:
    name: str
    ontology_class: str
    description: str
    primary_key: tuple[str, ...]
    time_column: str | None
    columns: dict[str, CanonicalColumn] = field(default_factory=dict)
    derive_from: tuple[DeriveRule, ...] = ()

    @property
    def single_pk(self) -> str | None:
        return self.primary_key[0] if len(self.primary_key) == 1 else None

    def reference_columns(self) -> list[CanonicalColumn]:
        return [c for c in self.columns.values() if c.references]

    def polymorphic_columns(self) -> list[CanonicalColumn]:
        return [c for c in self.columns.values() if c.references_any and not c.references]

    def ddl_columns(self) -> list[tuple[str, str]]:
        """Canonical columns, then ``<ref>_raw`` columns (references + polymorphic), then lineage columns."""
        cols = [(c.name, c.duck_type) for c in self.columns.values()]
        cols += [(c.name + RAW_SUFFIX, "VARCHAR") for c in self.reference_columns()]
        cols += [(c.name + RAW_SUFFIX, "VARCHAR") for c in self.polymorphic_columns()]
        cols += LINEAGE_COLUMNS
        return cols


@dataclass(frozen=True)
class CanonicalSchema:
    version: int
    tables: dict[str, CanonicalTable]

    def derived_from(self, parent: str) -> list[tuple[CanonicalTable, DeriveRule]]:
        """Tables (and their rules) that can be projected from rows of ``parent``."""
        return [(t, r) for t in self.tables.values() for r in t.derive_from if r.parent == parent]

    def entity_tables(self) -> dict[str, CanonicalTable]:
        """Tables that define resolvable entities (single-column id primary key)."""
        return {n: t for n, t in self.tables.items() if t.single_pk and t.columns[t.single_pk].type == "id"}

    def dependency_rank(self) -> dict[str, int]:
        """Topological rank by ``references`` / ``references_any`` (masters first). Cycles are broken deterministically."""
        rank: dict[str, int] = {}
        visiting: set[str] = set()

        def visit(t: str) -> int:
            if t in rank:
                return rank[t]
            if t in visiting:  # cycle (e.g. production_run <-> product_batch)
                return 0
            visiting.add(t)
            deps = [c.ref_table for c in self.tables[t].reference_columns() if c.ref_table and c.ref_table != t]
            # polymorphic references (e.g. a finance parameter scoped to a line OR a site) must see
            # every candidate master, including its aliases, before they are resolved
            deps += [et for c in self.tables[t].columns.values() for et in c.references_any if et != t]
            r = 1 + max((visit(d) for d in deps if d in self.tables), default=-1)
            visiting.discard(t)
            rank[t] = r
            return r

        for name in sorted(self.tables):
            visit(name)
        return rank

    def ordered_tables(self) -> list[str]:
        rank = self.dependency_rank()
        return sorted(self.tables, key=lambda t: (rank[t], list(self.tables).index(t)))


def _parse_column(name: str, spec: dict[str, Any]) -> CanonicalColumn:
    ref = spec.get("references")
    references = tuple(ref.split(".", 1)) if isinstance(ref, str) and "." in ref else None
    return CanonicalColumn(
        name=name,
        type=str(spec.get("type", "text")),
        synonyms=tuple(str(s) for s in spec.get("synonyms", []) or []),
        references=references,  # type: ignore[arg-type]
        unit=spec.get("unit"),
        allowed=tuple(str(a) for a in spec.get("allowed", []) or []),
        note=spec.get("note"),
        fill_from=((str(spec["fill_from"]["via"]), str(spec["fill_from"]["column"]))
                   if isinstance(spec.get("fill_from"), dict) else None),
        references_any=tuple(str(x) for x in spec.get("references_any", []) or []),
    )


def _parse_rule(spec: dict[str, Any]) -> DeriveRule:
    when = spec.get("when") or {}
    return DeriveRule(
        parent=str(spec["parent"]),
        key=str(spec["key"]),
        synthesize_key_from=spec.get("synthesize_key_from"),
        when=tuple((str(k), tuple(str(x) for x in (v if isinstance(v, list) else [v]))) for k, v in when.items()),
        require=tuple(str(x) for x in spec.get("require", []) or []),
        columns=tuple((str(k), str(v)) for k, v in (spec.get("columns") or {}).items()),
    )


def parse_schema(doc: dict[str, Any]) -> CanonicalSchema:
    tables: dict[str, CanonicalTable] = {}
    for tname, tspec in (doc.get("entities") or {}).items():
        pk = tspec.get("primary_key")
        pk_t = tuple(pk) if isinstance(pk, list) else ((pk,) if pk else ())
        cols = {c: _parse_column(c, s or {}) for c, s in (tspec.get("columns") or {}).items()}
        tables[tname] = CanonicalTable(
            name=tname,
            ontology_class=str(tspec.get("ontology_class", tname)),
            description=str(tspec.get("description", "")),
            primary_key=pk_t,
            time_column=tspec.get("time_column"),
            columns=cols,
            derive_from=tuple(_parse_rule(r) for r in (tspec.get("derive_from") or [])),
        )
    return CanonicalSchema(version=int(doc.get("version", 1)), tables=tables)


@lru_cache(maxsize=4)
def load_schema(path: str | None = None) -> CanonicalSchema:
    p = Path(path) if path else SCHEMA_PATH
    text = p.read_text(encoding="utf-8")
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError:
        # tolerate the ``key:{...}`` flow-mapping typo (missing space after the colon) that strict
        # YAML rejects; semantics are unchanged. Reported as a contract fix request.
        doc = yaml.safe_load(re.sub(r"^(\s+[A-Za-z_][\w]*):\{", r"\1: {", text, flags=re.M))
    return parse_schema(doc)
