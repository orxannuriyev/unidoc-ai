"""Deterministic knowledge-graph builder driven ONLY by ``semantic/ontology.yaml``.

``build_graph(con, mentions)`` reads whichever canonical tables (``main.*`` per
``canonical_schema.yaml``) exist in a warehouse connection and materializes the
node / edge mappings declared in the ontology. There is no table-specific code
here: adding a table or relation is a YAML change.

Guarantees
* Every node and edge carries provenance: canonical ``_record_id`` values plus the
  source table (and a ``record_locators`` side table resolving each record id to
  file / sheet / row).
* Missing or empty tables are skipped; NULL foreign keys, dangling references,
  unmatched category values and inverted intervals are counted in
  ``graph.meta["coverage"]`` — nothing is guessed or silently fixed.
* Rows flagged ``_is_duplicate`` by ingestion are excluded.
* Derived relations (e.g. ``DURING``) come from declarative deterministic rules and
  are marked ``derived=True`` with the rule name.
* Document ``MENTIONS`` edges are linked only when the mention resolves to exactly
  one node; they are marked ``verified=False`` (documents are untrusted).
"""
from __future__ import annotations

import bisect
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterable

import yaml

from .store import (
    IndustrialGraph,
    is_date_only,
    json_safe,
    node_key,
    normalize_text,
    to_datetime,
)

ONTOLOGY_PATH = Path(__file__).resolve().parents[1] / "semantic" / "ontology.yaml"
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_DURATION_UNITS = {"s": "seconds", "sec": "seconds", "min": "minutes", "h": "hours", "hour": "hours", "d": "days", "day": "days"}
_MAX_EXAMPLES = 5


@lru_cache(maxsize=8)
def _load_ontology_cached(path: str) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_ontology(path: str | Path | None = None) -> dict[str, Any]:
    """Load and validate the ontology YAML (cached per path)."""
    onto = _load_ontology_cached(str(path or ONTOLOGY_PATH))
    validate_ontology(onto)
    return onto


def validate_ontology(onto: dict[str, Any]) -> None:
    """Fail fast on structural errors (unknown classes/relations, bad identifiers)."""
    classes = set(onto.get("classes") or {})
    rels = set(onto.get("relations") or {})
    errors: list[str] = []
    for i, m in enumerate(onto.get("node_mappings") or []):
        if m.get("class") not in classes:
            errors.append(f"node_mappings[{i}]: unknown class {m.get('class')}")
        if not (m.get("id") or m.get("id_template")):
            errors.append(f"node_mappings[{i}]: needs id or id_template")
        if not _IDENT.match(str(m.get("table", ""))):
            errors.append(f"node_mappings[{i}]: bad table name")
        if m.get("id_fallback") is not None and not _IDENT.match(str(m["id_fallback"])):
            errors.append(f"node_mappings[{i}]: bad id_fallback column")
    for i, m in enumerate(onto.get("edge_mappings") or []):
        if m.get("rel") not in rels:
            errors.append(f"edge_mappings[{i}]: unknown relation {m.get('rel')}")
        for end in ("src", "dst"):
            e = m.get(end) or {}
            if e.get("class") not in classes:
                errors.append(f"edge_mappings[{i}].{end}: unknown class {e.get('class')}")
            if not (e.get("column") or e.get("template")):
                errors.append(f"edge_mappings[{i}].{end}: needs column or template")
        if not _IDENT.match(str(m.get("table", ""))):
            errors.append(f"edge_mappings[{i}]: bad table name")
    for i, r in enumerate(onto.get("derived_relations") or []):
        if r.get("rel") not in rels:
            errors.append(f"derived_relations[{i}]: unknown relation {r.get('rel')}")
        if r.get("type") != "temporal_overlap":
            errors.append(f"derived_relations[{i}]: unsupported rule type {r.get('type')}")
    if errors:
        raise ValueError("invalid ontology: " + "; ".join(errors))


# ---------------------------------------------------------------------------
# value helpers
# ---------------------------------------------------------------------------


def norm_id(value: Any) -> str | None:
    """Canonical string form of an identifier value (None for NULL/blank/NaN)."""
    if value is None:
        return None
    if isinstance(value, float):
        if value != value:
            return None
        if value.is_integer():
            return str(int(value))
        return repr(value)
    if isinstance(value, Decimal):
        return str(int(value)) if value == value.to_integral_value() else str(value)
    s = str(value).strip()
    if s == "" or s.lower() in {"nan", "none", "null", "nat"}:
        return None
    return s


def _norm_cat(value: Any) -> str:
    return re.sub(r"[\s\-]+", "_", normalize_text(value))


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    return value


def _as_list(v: Any) -> list[str]:
    if v is None:
        return []
    return [v] if isinstance(v, str) else list(v)


def _first(row: dict[str, Any], cols: Any) -> Any:
    for c in _as_list(cols):
        v = row.get(c)
        if v is not None and not (isinstance(v, float) and v != v) and not (isinstance(v, str) and not v.strip()):
            return v
    return None


# ---------------------------------------------------------------------------
# builder
# ---------------------------------------------------------------------------


class GraphBuilder:
    """Interprets the ontology against a DuckDB connection. Use :func:`build_graph`."""

    def __init__(self, con: Any, ontology: dict[str, Any], *, schema: str | None = None,
                 warehouse_version: str | None = None) -> None:
        self.con = con
        self.onto = ontology
        self.settings = ontology.get("settings") or {}
        self.schema = schema or self.settings.get("schema", "main")
        if not _IDENT.match(self.schema):
            raise ValueError(f"bad schema name {self.schema!r}")
        self.rid_col = self.settings.get("record_id_column", "_record_id")
        self.lineage = set(self.settings.get("lineage_columns") or [])
        self.dup_col = self.settings.get("duplicate_flag_column")
        self.loc_cols: dict[str, str] = self.settings.get("locator_columns") or {}
        self.alias_split = re.compile(self.settings.get("alias_split_pattern", "[|;,]"))
        self.graph = IndustrialGraph()
        self.graph.meta.update({
            "warehouse_version": warehouse_version,
            "schema": self.schema,
            "ontology": {
                "name": ontology.get("name"), "version": ontology.get("version"),
                "classes": ontology.get("classes") or {}, "relations": ontology.get("relations") or {},
            },
        })
        self.cov: dict[str, Any] = {
            "tables_used": {}, "tables_missing": [], "tables_empty": [], "lineage_missing": [],
            "duplicates_excluded": {}, "missing_columns": {}, "null_ids": Counter(), "null_fk": Counter(),
            "dangling_fk": {}, "unmatched_category_rows": {}, "inverted_intervals": Counter(),
            "derived": {}, "mentions": {}, "aliases": {}, "fallback_ids": Counter(),
        }
        # (table, class, id column) -> fallback id column, for event/fact classes whose rows may lack a
        # business key (e.g. a downtime log without an event id): such rows still become nodes, keyed by
        # their lineage record id, and edges from the SAME table use the same fallback for that endpoint.
        self._fallbacks: dict[tuple[str, str, str], str] = {
            (m["table"], m["class"], m["id"]): m["id_fallback"]
            for m in ontology.get("node_mappings") or [] if m.get("id") and m.get("id_fallback")}
        self._columns = self._discover_columns(self.schema)
        self._rows_cache: dict[str, list[dict[str, Any]] | None] = {}

    # -------------------------------------------------------------- discovery
    def _discover_columns(self, schema: str) -> dict[str, list[str]]:
        rows = self.con.execute(
            "SELECT table_name, column_name FROM information_schema.columns "
            "WHERE table_schema = ? ORDER BY table_name, ordinal_position", [schema]
        ).fetchall()
        out: dict[str, list[str]] = defaultdict(list)
        for t, c in rows:
            out[t].append(c)
        return dict(out)

    def _rows(self, table: str) -> list[dict[str, Any]] | None:
        """All usable rows of a canonical table (cached), or None when absent."""
        if table in self._rows_cache:
            return self._rows_cache[table]
        cols = self._columns.get(table)
        if cols is None:
            if table not in self.cov["tables_missing"]:
                self.cov["tables_missing"].append(table)
            self._rows_cache[table] = None
            return None
        qt = f'"{self.schema}"."{table}"'
        where = ""
        if self.dup_col and self.dup_col in cols:
            n_dup = self.con.execute(f'SELECT count(*) FROM {qt} WHERE COALESCE("{self.dup_col}", FALSE)').fetchone()[0]
            if n_dup:
                self.cov["duplicates_excluded"][table] = int(n_dup)
            where = f' WHERE NOT COALESCE("{self.dup_col}", FALSE)'
        order = f' ORDER BY "{self.rid_col}"' if self.rid_col in cols else ""
        if self.rid_col not in cols:
            self.cov["lineage_missing"].append(table)
        cur = self.con.execute(f"SELECT * FROM {qt}{where}{order}")
        names = [d[0] for d in cur.description]
        rows = [{n: _plain(v) for n, v in zip(names, r)} for r in cur.fetchall()]
        self.cov["tables_used"][table] = len(rows)
        if not rows:
            self.cov["tables_empty"].append(table)
        for r in rows:
            rid = r.get(self.rid_col)
            if rid and rid not in self.graph.record_locators:
                loc = {"table": table}
                for key, col in self.loc_cols.items():
                    if col in r and r[col] is not None:
                        loc[key] = r[col]
                self.graph.record_locators[str(rid)] = loc
        self._rows_cache[table] = rows
        return rows

    def _missing_cols(self, table: str, cols: Iterable[str], purpose: str) -> list[str]:
        have = set(self._columns.get(table, []))
        missing = [c for c in cols if c and c not in have]
        for c in missing:
            self.cov["missing_columns"][f"{table}.{c}"] = purpose
        return missing

    # -------------------------------------------------------------- temporal
    def _temporal(self, spec: dict[str, Any] | None, row: dict[str, Any], table: str) -> tuple[datetime | None, datetime | None]:
        if not spec:
            return None, None
        vf_raw = _first(row, spec.get("valid_from"))
        vt_raw = _first(row, spec.get("valid_to"))
        vf = to_datetime(vf_raw)
        vt = to_datetime(vt_raw, end_of_day=is_date_only(vt_raw))
        if vt is None and vf is not None and spec.get("duration"):
            dur = spec["duration"]
            val = row.get(dur.get("column"))
            unit = _DURATION_UNITS.get(str(dur.get("unit", "min")).lower(), "minutes")
            if isinstance(val, (int, float)) and val == val and val >= 0:
                vt = vf + timedelta(**{unit: float(val)})
        if vt is None and vf is not None and spec.get("point"):
            vt = to_datetime(vf_raw, end_of_day=True) if is_date_only(vf_raw) else vf
        if vf is not None and vt is not None and vt < vf:
            self.cov["inverted_intervals"][table] += 1
            vt = vf if spec.get("point") else None
        return vf, vt

    # ------------------------------------------------------------------ ids
    @staticmethod
    def _template(template: str, row: dict[str, Any]) -> str | None:
        fields = re.findall(r"{(\w+)}", template)
        vals = {f: norm_id(row.get(f)) for f in fields}
        if any(v is None for v in vals.values()):
            return None
        return template.format(**vals)

    def _endpoint_id(self, end: dict[str, Any], row: dict[str, Any], table: str | None = None) -> str | None:
        if end.get("template"):
            return self._template(end["template"], row)
        v = norm_id(row.get(end["column"]))
        if v is None:
            fb = end.get("fallback") or (self._fallbacks.get((table, end["class"], end["column"])) if table else None)
            if fb:
                v = norm_id(row.get(fb))
        return v

    # ----------------------------------------------------------------- nodes
    def build_nodes(self) -> None:
        for spec in self.onto.get("node_mappings") or []:
            table, cls = spec["table"], spec["class"]
            rows = self._rows(table)
            if not rows:
                continue
            id_cols = [spec["id"]] if spec.get("id") else re.findall(r"{(\w+)}", spec["id_template"])
            if self._missing_cols(table, id_cols, f"{cls} id"):
                continue
            label_cols = [c for c in _as_list(spec.get("label")) if c in self._columns[table]]
            alias_cols = [c for c in _as_list(spec.get("aliases_from")) if c in self._columns[table]]
            props_spec = spec.get("props", "all")
            if props_spec == "all":
                prop_cols = [c for c in self._columns[table]
                             if c not in self.lineage and c != self.dup_col and c != spec.get("id")]
            else:
                prop_cols = [c for c in props_spec if c in self._columns[table]]
            id_label = f"{cls}({table}.{spec.get('id') or spec.get('id_template')})"

            def row_id(r: dict[str, Any]) -> str | None:
                return norm_id(r.get(spec["id"])) if spec.get("id") else self._template(spec["id_template"], r)

            fallback = spec.get("id_fallback") if spec.get("id") else None
            if fallback and fallback not in self._columns[table]:
                self._missing_cols(table, [fallback], f"{cls} id fallback")
                fallback = None
            grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
            fallback_keys: set[str] = set()
            for r in rows:
                rid = row_id(r)
                if rid is None and fallback:
                    # event/fact row without a business key: keyed by its lineage id (never invented)
                    rid = norm_id(r.get(fallback))
                    if rid is not None:
                        self.cov["fallback_ids"][id_label] += 1
                        fallback_keys.add(rid)
                if rid is None:  # e.g. a batch row without a material lot: counted, never invented
                    self.cov["null_ids"][id_label] += 1
                    continue
                grouped[rid].append(r)

            merge = spec.get("merge")
            for raw_id, grp in grouped.items():
                if merge:
                    self._upsert_merged(spec, cls, table, raw_id, grp, prop_cols, label_cols, alias_cols, merge)
                    continue
                for r in grp:
                    vf, vt = self._temporal(spec.get("temporal"), r, table)
                    props = {c: r.get(c) for c in prop_cols}
                    if raw_id in fallback_keys:
                        props["id_basis"] = fallback   # id is the record's lineage id, not a business key
                    self.graph.upsert_node(
                        cls, raw_id,
                        label=self._label(spec, r, label_cols),
                        props=props,
                        record_ids=[str(r[self.rid_col])] if r.get(self.rid_col) else [],
                        source=table, aliases=self._aliases(r, alias_cols),
                        valid_from=vf, valid_to=vt,
                    )

    def _label(self, spec: dict[str, Any], row: dict[str, Any], label_cols: list[str]) -> Any:
        if spec.get("label_template"):
            return self._template(spec["label_template"], row)
        return _first(row, label_cols)

    def _aliases(self, row: dict[str, Any], alias_cols: list[str]) -> list[str]:
        out: list[str] = []
        for c in alias_cols:
            v = row.get(c)
            if v is None:
                continue
            out.extend(p.strip() for p in self.alias_split.split(str(v)) if p.strip())
        return out

    def _upsert_merged(self, spec, cls, table, raw_id, grp, prop_cols, label_cols, alias_cols, merge) -> None:
        order_col = merge.get("order_by")

        def key(r: dict[str, Any]) -> tuple:
            v = to_datetime(r.get(order_col)) if order_col else None
            return (v is not None, v or datetime.min, str(r.get(self.rid_col) or ""))

        grp = sorted(grp, key=key)
        latest = grp[-1]
        vfs, vts = [], []
        for r in grp:
            vf, vt = self._temporal(spec.get("temporal"), r, table)
            if vf:
                vfs.append(vf)
            if vt:
                vts.append(vt)
        hist_spec = merge.get("history") or {}
        history = None
        if hist_spec.get("columns"):
            cols = [c for c in hist_spec["columns"] if c in self._columns[table]]
            history = [{**{c: r.get(c) for c in cols}, "record_id": r.get(self.rid_col)} for r in grp]
            history = history[-int(hist_spec.get("max", 400)):]
        aliases: list[str] = []
        for r in grp:
            aliases.extend(self._aliases(r, alias_cols))
        self.graph.upsert_node(
            cls, raw_id, label=self._label(spec, latest, label_cols),
            props={c: latest.get(c) for c in prop_cols},
            record_ids=[str(r[self.rid_col]) for r in grp if r.get(self.rid_col)],
            source=table, aliases=aliases,
            valid_from=min(vfs) if vfs else None, valid_to=max(vts) if vts else None,
            replace_props=True, history=history,
        )

    # ----------------------------------------------------------------- edges
    def build_edges(self) -> None:
        accepted: dict[tuple[str, str], set[str]] = defaultdict(set)
        for spec in self.onto.get("edge_mappings") or []:
            table, rel = spec["table"], spec["rel"]
            rows = self._rows(table)
            if not rows:
                continue
            src, dst = spec["src"], spec["dst"]
            need = []
            for end in (src, dst):
                need += [end["column"]] if end.get("column") else re.findall(r"{(\w+)}", end["template"])
            where = {c: {_norm_cat(v) for v in _as_list(vals)} for c, vals in (spec.get("where") or {}).items()}
            if self._missing_cols(table, need + list(where), f"{rel} edge"):
                continue
            for c, vals in where.items():
                accepted[(table, c)] |= vals
            def gap_label(end: dict[str, Any]) -> str:
                return f"{table}.{end.get('column') or end.get('template')}->{rel}"

            on_missing = spec.get("on_missing_target", "skip")
            for r in rows:
                if any(_norm_cat(r.get(c)) not in vals for c, vals in where.items()):
                    continue
                s_id, d_id = self._endpoint_id(src, r, table), self._endpoint_id(dst, r, table)
                if s_id is None or d_id is None:
                    self.cov["null_fk"][gap_label(src if s_id is None else dst)] += 1
                    continue
                s_node, d_node = node_key(src["class"], s_id), node_key(dst["class"], d_id)
                missing = [n for n in (s_node, d_node) if n not in self.graph]
                if missing:
                    if on_missing == "stub":
                        for n, end in ((s_node, src), (d_node, dst)):
                            if n not in self.graph:
                                self.graph.upsert_node(end["class"], n.split(":", 1)[1], stub=True)
                    else:
                        dg = self.cov["dangling_fk"].setdefault(
                            gap_label(src if s_node in missing else dst), {"count": 0, "examples": []})
                        dg["count"] += 1
                        if len(dg["examples"]) < _MAX_EXAMPLES:
                            dg["examples"].append(missing[0])
                        continue
                vf, vt = self._temporal(spec.get("temporal"), r, table)
                self.graph.upsert_edge(
                    s_node, rel, d_node,
                    record_ids=[str(r[self.rid_col])] if r.get(self.rid_col) else [],
                    valid_from=vf, valid_to=vt, source="table", table=table,
                )
        # category values on filtered columns that no mapping consumed
        for (table, col), vals in accepted.items():
            unmatched = Counter(str(r.get(col)) for r in (self._rows(table) or []) if _norm_cat(r.get(col)) not in vals)
            if unmatched:
                self.cov["unmatched_category_rows"][f"{table}.{col}"] = {
                    "count": sum(unmatched.values()), "values": dict(unmatched.most_common(_MAX_EXAMPLES))}

    # --------------------------------------------------------------- aliases
    def apply_alias_table(self) -> None:
        ref = self.settings.get("alias_table")
        if not ref or "." not in ref:
            return
        schema, table = ref.split(".", 1)
        if not (_IDENT.match(schema) and _IDENT.match(table)):
            return
        cols = self._discover_columns(schema).get(table)
        if not cols or not {"entity_type", "alias", "canonical_id"} <= set(cols):
            return
        statuses = [s for s in self.settings.get("alias_statuses", ["auto", "confirmed"])]
        status_clause = ""
        params: list[Any] = []
        if "status" in cols:
            status_clause = " WHERE lower(status) IN (" + ",".join("?" for _ in statuses) + ")"
            params = [s.lower() for s in statuses]
        rows = self.con.execute(
            f'SELECT entity_type, alias, canonical_id FROM "{schema}"."{table}"{status_clause} '
            "ORDER BY entity_type, canonical_id, alias", params).fetchall()
        type_map = self._entity_type_map()
        applied = unknown = 0
        for etype, alias, cid in rows:
            cls = type_map.get(_norm_cat(etype))
            cid_n = norm_id(cid)
            nid = node_key(cls, cid_n) if cls and cid_n else None
            if nid and nid in self.graph and alias:
                self.graph.add_aliases(nid, [str(alias)])
                applied += 1
            else:
                unknown += 1
        self.cov["aliases"] = {"applied": applied, "unmatched": unknown}

    def _entity_type_map(self) -> dict[str, str]:
        """entity_type token (table name or class name) -> ontology class."""
        m: dict[str, str] = {}
        for spec in self.onto.get("node_mappings") or []:
            m.setdefault(_norm_cat(spec["table"]), spec["class"])
        for cls in self.onto.get("classes") or {}:
            m[_norm_cat(cls)] = cls
        return m

    # --------------------------------------------------------------- derived
    def _follow(self, node: str, path: list[str]) -> set[str]:
        frontier = {node}
        for step in path:
            direction, rel = step[0], step[1:]
            nxt: set[str] = set()
            for n in frontier:
                if direction == "<":
                    nxt.update(u for u, *_ in self.graph.in_edges(n, [rel]))
                elif direction == ">":
                    nxt.update(v for _, _, v, _ in self.graph.out_edges(n, [rel]))
                else:
                    raise ValueError(f"bad path step {step!r}")
            frontier = nxt
        return frontier

    @staticmethod
    def _interval(a: dict[str, Any]) -> tuple[datetime, datetime] | None:
        s, e = a.get("valid_from"), a.get("valid_to")
        if s is None:
            return None
        if e is None or e <= s:  # point (or open-ended, treated conservatively as point)
            e = s + timedelta(microseconds=1)
        return s, e

    def derive(self) -> None:
        g = self.graph
        for rule in self.onto.get("derived_relations") or []:
            name, rel = rule["name"], rule["rel"]
            scope_cls, max_pairs = rule["scope_class"], int(rule.get("max_pairs", 200000))
            src_by_scope: dict[str, list[tuple[datetime, datetime, str]]] = defaultdict(list)
            dst_by_scope: dict[str, list[tuple[datetime, datetime, str]]] = defaultdict(list)
            no_time = 0
            for cls, paths, bucket in ((rule["src_class"], rule["src_scope_paths"], src_by_scope),
                                       (rule["dst_class"], rule["dst_scope_paths"], dst_by_scope)):
                for n in g.nodes_by_class(cls):
                    iv = self._interval(g.node(n))
                    if iv is None:
                        no_time += 1
                        continue
                    scopes: set[str] = set()
                    for p in paths:
                        scopes |= {s for s in self._follow(n, p) if g.node(s).get("cls") == scope_cls}
                    for s in sorted(scopes):
                        bucket[s].append((iv[0], iv[1], n))
            created = 0
            truncated = False
            for scope in sorted(src_by_scope):
                dsts = sorted(dst_by_scope.get(scope, []))
                if not dsts:
                    continue
                starts = [d[0] for d in dsts]
                prefix_max_end: list[datetime] = []
                for d in dsts:
                    prefix_max_end.append(max(prefix_max_end[-1], d[1]) if prefix_max_end else d[1])
                for s1, e1, sn in sorted(src_by_scope[scope]):
                    j = bisect.bisect_left(starts, e1) - 1
                    while j >= 0 and prefix_max_end[j] > s1:
                        s2, e2, dn = dsts[j]
                        if s2 < e1 and s1 < e2 and sn != dn:
                            if created >= max_pairs:
                                truncated = True
                                break
                            sa, da = g.node(sn), g.node(dn)
                            vf, vt = max(s1, s2), min(e1, e2)
                            g.upsert_edge(
                                sn, rel, dn,
                                record_ids=list(sa.get("record_ids", [])) + list(da.get("record_ids", [])),
                                valid_from=vf, valid_to=vt if vt > vf + timedelta(microseconds=1) else vf,
                                source="derived", derived=True, rule=name,
                                provenance=[{"rule": name, "scope": scope, "basis": "temporal overlap on shared scope"}],
                            )
                            created += 1
                        j -= 1
                    if truncated:
                        break
                if truncated:
                    break
            self.cov["derived"][name] = {"edges": created, "truncated": truncated, "nodes_without_time": no_time}

    # -------------------------------------------------------------- mentions
    def _chunk_meta(self, chunk_ids: set[str]) -> dict[str, dict[str, Any]]:
        cols = self._discover_columns("meta").get("document_chunks")
        if not cols or "chunk_id" not in cols or not chunk_ids:
            return {}
        want = [c for c in ("chunk_id", "doc_id", "source_file", "page", "section", "lang") if c in cols]
        sel = ", ".join(f'"{c}"' for c in want)
        ids = sorted(chunk_ids)
        out: dict[str, dict[str, Any]] = {}
        for i in range(0, len(ids), 500):
            part = ids[i:i + 500]
            q = f'SELECT {sel} FROM "meta"."document_chunks" WHERE CAST(chunk_id AS VARCHAR) IN ({",".join("?" for _ in part)})'
            for r in self.con.execute(q, part).fetchall():
                d = dict(zip(want, r))
                out[str(d["chunk_id"])] = d
        return out

    def add_mentions(self, mentions: list[dict[str, Any]] | None) -> None:
        stats = {"input": 0, "linked": 0, "unresolved": 0, "ambiguous": 0, "invalid": 0, "examples": []}
        if not mentions:
            self.cov["mentions"] = stats
            return
        g = self.graph
        type_map = self._entity_type_map()
        cmeta = self._chunk_meta({str(m.get("chunk_id")) for m in mentions if m.get("chunk_id") is not None})
        for m in mentions:
            stats["input"] += 1
            chunk_id = norm_id(m.get("chunk_id"))
            if chunk_id is None:
                stats["invalid"] += 1
                continue
            cls_hint = m.get("entity_class") or m.get("entity_type")
            cls = type_map.get(_norm_cat(cls_hint)) if cls_hint else None
            target: str | None = None
            status = "not_found"
            if m.get("node_id") and str(m["node_id"]) in g:
                target, status = str(m["node_id"]), "resolved"
            elif m.get("entity_id") is not None and cls and node_key(cls, norm_id(m["entity_id"])) in g:
                target, status = node_key(cls, norm_id(m["entity_id"])), "resolved"
            else:
                surface = m.get("entity_id") or m.get("text") or m.get("surface")
                if surface:
                    res = g.resolve(str(surface), cls)
                    status, target = res.status, res.node_id
            if target is None:
                stats["ambiguous" if status == "ambiguous" else "unresolved"] += 1
                if len(stats["examples"]) < _MAX_EXAMPLES:
                    stats["examples"].append({"chunk_id": chunk_id, "status": status,
                                              "surface": json_safe(m.get("text") or m.get("surface") or m.get("entity_id"))})
                continue
            meta = {**cmeta.get(chunk_id, {}), **{k: m[k] for k in ("doc_id", "source_file", "page", "section", "lang") if m.get(k) is not None}}
            doc_id = norm_id(meta.get("doc_id")) or norm_id(meta.get("source_file"))
            chunk_node = g.upsert_node(
                "DocumentChunk", chunk_id, label=f"{meta.get('source_file') or doc_id or 'document'} p.{meta.get('page', '?')}",
                props={k: meta.get(k) for k in ("doc_id", "source_file", "page", "section", "lang")}, source="document")
            if doc_id:
                doc_node = g.upsert_node("Document", doc_id, label=meta.get("source_file") or doc_id,
                                         props={"source_file": meta.get("source_file")}, source="document")
                g.upsert_edge(doc_node, "HAS_CHUNK", chunk_node, source="document", verified=True,
                              provenance=[{"chunk_id": chunk_id, "source_file": meta.get("source_file")}])
            method = str(m.get("method") or "document")
            g.upsert_edge(
                chunk_node, "MENTIONS", target,
                source="llm" if method.lower() == "llm" else "document", verified=False,
                provenance=[json_safe({"chunk_id": chunk_id, "doc_id": doc_id, "source_file": meta.get("source_file"),
                                       "page": meta.get("page"), "section": meta.get("section"), "method": method,
                                       "score": m.get("score"), "surface": m.get("text") or m.get("surface")})],
            )
            stats["linked"] += 1
        self.cov["mentions"] = stats

    # -------------------------------------------------------------- finalize
    def finalize(self) -> IndustrialGraph:
        cov = self.cov
        for k in ("null_ids", "null_fk", "inverted_intervals", "fallback_ids"):
            cov[k] = dict(sorted(cov[k].items()))
        cov["tables_missing"] = sorted(set(cov["tables_missing"]))
        cov["tables_empty"] = sorted(set(cov["tables_empty"]))
        self.graph.meta["coverage"] = json_safe(cov)
        self.graph.meta["built_at"] = datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")
        self.graph.meta["stats"] = self.graph.stats()
        return self.graph


def build_graph(
    con: Any,
    mentions: list[dict[str, Any]] | None = None,
    *,
    ontology: dict[str, Any] | None = None,
    ontology_path: str | Path | None = None,
    schema: str | None = None,
    warehouse_version: str | None = None,
) -> IndustrialGraph:
    """Build the temporal industrial knowledge graph from canonical tables.

    Args:
        con: DuckDB connection (read-only is fine) holding ``main.*`` canonical tables.
        mentions: optional document-entity mentions, each a dict with ``chunk_id`` and
            a target given as ``node_id`` | (``entity_class``/``entity_type`` + ``entity_id``)
            | surface ``text``; optional ``doc_id, source_file, page, section, method, score``.
            Only mentions resolving to exactly one node are linked.
        ontology / ontology_path: override the default ``semantic/ontology.yaml``.
        schema: canonical schema name (default from ontology settings, ``main``).
        warehouse_version: recorded in ``graph.meta`` so evidence carries the version.
    """
    onto = ontology if ontology is not None else load_ontology(ontology_path)
    if ontology is not None:
        validate_ontology(onto)
    b = GraphBuilder(con, onto, schema=schema, warehouse_version=warehouse_version)
    b.build_nodes()
    b.build_edges()
    b.apply_alias_table()
    b.derive()
    b.add_mentions(mentions)
    return b.finalize()


def build_and_save(
    db_path: str | Path,
    version_dir: str | Path,
    mentions: list[dict[str, Any]] | None = None,
    *,
    warehouse_version: str | None = None,
) -> IndustrialGraph:
    """Pipeline helper: open a warehouse file read-only, build its graph, and save it
    into the same version directory (DB, graph and doc index share one version)."""
    import duckdb

    con = duckdb.connect(str(db_path), read_only=True)
    try:
        graph = build_graph(con, mentions, warehouse_version=warehouse_version)
    finally:
        con.close()
    graph.save(version_dir)
    return graph
