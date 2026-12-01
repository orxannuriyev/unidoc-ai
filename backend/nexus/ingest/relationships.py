"""Relationship discovery: foreign keys / inclusion dependencies between id-like columns.

Two kinds of rows land in ``meta.relationships(from_table, from_column, to_table, to_column, coverage, method)``:

* ``declared`` — references declared in ``canonical_schema.yaml``, with the *measured*
  coverage (share of distinct non-null values present in the referenced key);
* ``inclusion_dependency`` — discovered: a column whose distinct values are (mostly) contained
  in another table's unique key column. Candidates are id-like VARCHAR/integer columns of
  canonical tables and *unmapped* raw columns, so links hidden in columns the schema mapper
  did not understand are still surfaced.

Coverage = |distinct(from) ∩ distinct(to)| / |distinct(from)|, computed in DuckDB.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import duckdb

from .canonical import CanonicalSchema
from .text import quote_ident

MIN_COVERAGE = 0.8
MIN_DISTINCT = 3


@dataclass(frozen=True)
class Relationship:
    from_table: str
    from_column: str
    to_table: str
    to_column: str
    coverage: float
    method: str

    def to_row(self) -> dict[str, Any]:
        return {"from_table": self.from_table, "from_column": self.from_column, "to_table": self.to_table,
                "to_column": self.to_column, "coverage": round(self.coverage, 4), "method": self.method}


def _qt(schema: str, table: str) -> str:
    return f"{quote_ident(schema)}.{quote_ident(table)}"


def _coverage(con: duckdb.DuckDBPyConnection, a: str, ac: str, b: str, bc: str) -> tuple[float, int]:
    sql = (f"WITH x AS (SELECT DISTINCT CAST({quote_ident(ac)} AS VARCHAR) v FROM {a} WHERE {quote_ident(ac)} IS NOT NULL), "
           f"y AS (SELECT DISTINCT CAST({quote_ident(bc)} AS VARCHAR) v FROM {b} WHERE {quote_ident(bc)} IS NOT NULL) "
           "SELECT (SELECT count(*) FROM x), (SELECT count(*) FROM x JOIN y USING (v))")
    n, hit = con.execute(sql).fetchone()
    return (hit / n if n else 0.0), int(n)


def discover_relationships(con: duckdb.DuckDBPyConnection, schema: CanonicalSchema,
                           raw_candidates: list[tuple[str, str]] | None = None) -> list[Relationship]:
    """Measure declared references and discover inclusion dependencies.

    ``raw_candidates``: (raw table, column) pairs of unmapped id-like raw columns to test
    against canonical keys.
    """
    rels: list[Relationship] = []
    counts = {t: int(con.execute(f"SELECT count(*) FROM {_qt('main', t)}").fetchone()[0]) for t in schema.tables}
    # unique key columns of non-empty canonical tables
    keys: list[tuple[str, str]] = []
    for t in schema.tables.values():
        if counts[t.name] and t.single_pk:
            keys.append((t.name, t.single_pk))
    declared: set[tuple[str, str, str, str]] = set()
    for t in schema.tables.values():
        for c in t.reference_columns():
            rt, rc = c.references  # type: ignore[misc]
            declared.add((t.name, c.name, rt, rc))
            if not counts[t.name] or rt not in counts or not counts[rt]:
                continue
            cov, n = _coverage(con, _qt("main", t.name), c.name, _qt("main", rt), rc)
            if n:
                rels.append(Relationship(t.name, c.name, rt, rc, cov, "declared"))
    # discovered: one query per candidate column against a temp table of all key values
    if keys:
        con.execute("CREATE OR REPLACE TEMP TABLE __rel_keys (tbl VARCHAR, col VARCHAR, v VARCHAR)")
        for kt, kc in keys:
            con.execute(f"INSERT INTO __rel_keys SELECT DISTINCT ?, ?, CAST({quote_ident(kc)} AS VARCHAR) "
                        f"FROM {_qt('main', kt)} WHERE {quote_ident(kc)} IS NOT NULL", [kt, kc])
        cands: list[tuple[str, str, str]] = []   # (fq table, display table, column)
        for t in schema.tables.values():
            if not counts[t.name]:
                continue
            for c in t.columns.values():
                if c.type in ("id", "category") and not c.references and c.name not in t.primary_key:
                    cands.append((_qt("main", t.name), t.name, c.name))
        cands += [(_qt("raw", rt), f"raw.{rt}", rc) for rt, rc in (raw_candidates or [])]
        for fq, disp, col in cands:
            try:
                rows = con.execute(
                    f"WITH x AS (SELECT DISTINCT CAST({quote_ident(col)} AS VARCHAR) v FROM {fq} "
                    f"WHERE {quote_ident(col)} IS NOT NULL) "
                    "SELECT k.tbl, k.col, count(*) AS hit, (SELECT count(*) FROM x) AS n "
                    "FROM x JOIN __rel_keys k USING (v) GROUP BY 1, 2").fetchall()
            except duckdb.Error:
                continue
            for kt, kc, hit, n in rows:
                if disp == kt or (disp, col, kt, kc) in declared:
                    continue
                cov = hit / n if n else 0.0
                if n >= MIN_DISTINCT and cov >= MIN_COVERAGE:
                    rels.append(Relationship(disp, col, kt, kc, cov, "inclusion_dependency"))
        con.execute("DROP TABLE IF EXISTS __rel_keys")
    rels.sort(key=lambda r: (r.method, r.from_table, r.from_column, r.to_table, r.to_column))
    return rels
