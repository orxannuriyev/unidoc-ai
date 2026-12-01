"""Row-level lineage for SQL answers: rewrite a validated query into a *contributing records* query.

Aggregate answers ("total unplanned downtime on line L1 last week = 170 min") are only
trustworthy when the user can inspect the rows behind them. Given a guard-validated
SELECT, :func:`build_lineage_sql` produces a query that returns, for every base
canonical table the answer was computed from, the ``_record_id`` and original-source
locator (``_source_id``, ``_source_file``, ``_source_sheet``, ``_source_row``) of the
rows that contributed.

Strategy (best effort, never changes the original query's meaning):

* **Plain queries** (no aggregation / DISTINCT at the top level): the lineage columns are
  appended to the original projection, so the returned rows are *exactly* the answer
  rows (ORDER BY / LIMIT preserved) — ``exact=True``.
* **Aggregate / DISTINCT queries**: keep FROM / JOIN / WHERE, select lineage columns, and
  keep only rows whose group key appears in the original result:
  ``EXISTS (SELECT 1 FROM (<original>) __q WHERE __q.k IS NOT DISTINCT FROM <key expr> ...)``.
  HAVING / ORDER BY / LIMIT of the original are thereby honoured — ``exact=True`` when
  every GROUP BY key maps to an output column, otherwise the group filter is dropped
  and ``exact=False`` (superset of contributing rows).
* **CTE / derived-table sources** that are themselves plain SELECTs are traced
  recursively (lineage columns are threaded through a renamed copy of the CTE, so the
  original CTE stays untouched). Aggregating CTEs / table functions are not traced and
  are reported in ``untraced``.
* **Set operations**: each branch is traced separately (``exact=False``).

The output SQL is meant to be run through the same read-only executor.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.qualify import qualify

from .guard import DIALECT, SchemaCatalog

__all__ = ["LineagePlan", "LineageSource", "build_lineage_sql", "LINEAGE_FIELDS"]

#: (suffix, lineage column) threaded through the rewrite
LINEAGE_FIELDS: tuple[tuple[str, str], ...] = (
    ("rid", "_record_id"),
    ("sid", "_source_id"),
    ("file", "_source_file"),
    ("sheet", "_source_sheet"),
    ("row", "_source_row"),
)
_PREFIX = "__lin"


@dataclass
class LineageSource:
    n: int                  # lineage slot number -> columns __lin{n}_rid, ...
    table: str              # schema-qualified base table
    alias: str


@dataclass
class LineagePlan:
    supported: bool
    exact: bool = False
    queries: list[str] = field(default_factory=list)       # one per branch (set operations => several)
    sources: list[list[LineageSource]] = field(default_factory=list)
    untraced: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    reason: str | None = None

    def collect_sql(self, branch: int, cap: int) -> str:
        """Single query returning (__t, table, rid, sid, file, sheet, row, __total) capped per table."""
        srcs = self.sources[branch]
        parts = []
        for s in srcs:
            cols = ", ".join(f"{_PREFIX}{s.n}_{suf} AS {suf}" for suf, _ in LINEAGE_FIELDS)
            parts.append(
                f"SELECT {s.n} AS __t, '{s.table}' AS tbl, {cols} FROM __lin_q WHERE {_PREFIX}{s.n}_rid IS NOT NULL"
            )
        union = " UNION ".join(parts)
        return (
            f"WITH __lin_q AS ({self.queries[branch]}) "
            f"SELECT * FROM (SELECT u.*, row_number() OVER (PARTITION BY __t ORDER BY file, sheet, \"row\", rid) AS __rn, "
            f"count(*) OVER (PARTITION BY __t) AS __total FROM ({union}) AS u) AS ranked "
            f"WHERE __rn <= {int(cap)} ORDER BY __t, __rn"
        )


def _arg(node: exp.Expression, name: str) -> Any:
    v = node.args.get(name)
    return v if v is not None else node.args.get(name + "_")


def _set_arg(node: exp.Expression, name: str, value: Any) -> None:
    key = name + "_" if (name + "_") in node.arg_types else name
    node.set(key, value)


def _has_lineage(catalog: SchemaCatalog, qualified: str) -> bool:
    cols = catalog.columns(qualified)
    return all(c in cols for _, c in LINEAGE_FIELDS)


def _own_aggregates(sel: exp.Select) -> bool:
    """True if this SELECT (not a nested one) aggregates."""
    if sel.args.get("group") is not None or sel.args.get("having") is not None:
        return True
    for proj in sel.expressions:
        for agg in proj.find_all(exp.AggFunc):
            # skip aggregates that are window functions or belong to nested selects
            p = agg.parent if agg is not proj else None
            nested = False
            while p is not None and p is not proj and p is not sel:
                if isinstance(p, (exp.Window, exp.Select, exp.Subquery)):
                    nested = True
                    break
                p = p.parent
            if not nested:
                return True
    return False


def _is_plain(sel: exp.Expression) -> bool:
    return isinstance(sel, exp.Select) and not _own_aggregates(sel) and sel.args.get("distinct") is None


class _Rewriter:
    def __init__(self, catalog: SchemaCatalog, ctes: dict[str, exp.Expression]):
        self.catalog = catalog
        self.ctes = ctes                       # original CTE bodies by lower-case name
        self.new_ctes: dict[str, exp.Expression] = {}   # injected copies
        self.cte_slots: dict[str, list[int]] = {}
        self.sources: list[LineageSource] = []
        self.untraced: list[str] = []
        self.counter = 0

    def _slot(self, table: str, alias: str) -> int:
        n = self.counter
        self.counter += 1
        self.sources.append(LineageSource(n=n, table=table, alias=alias))
        return n

    def trace_source(self, src: exp.Expression) -> tuple[exp.Expression, list[tuple[str, int, bool]]]:
        """Return (possibly replaced source, [(alias, slot, direct)])."""
        if isinstance(src, exp.Table) and isinstance(src.this, exp.Identifier):
            name = str(src.name).lower()
            db = str(src.args["db"].name).lower() if src.args.get("db") else ""
            alias = str(src.alias_or_name)
            if db:
                q = f"{db}.{name}"
                if _has_lineage(self.catalog, q):
                    return src, [(alias, self._slot(q, alias), True)]
                self.untraced.append(f"{q} (no lineage columns)")
                return src, []
            if name in self.ctes:
                if name not in self.cte_slots:
                    body = self.ctes[name]
                    injected = self.inject(body) if _is_plain(body) else None
                    if injected is None:
                        self.untraced.append(f"CTE {name} (aggregating or not traceable)")
                        self.cte_slots[name] = []
                    else:
                        new_body, slots = injected
                        self.new_ctes[f"{name}__lin"] = new_body
                        self.cte_slots[name] = slots
                slots = self.cte_slots[name]
                if not slots:
                    return src, []
                new_src = src.copy()
                new_src.set("this", exp.to_identifier(f"{name}__lin"))
                if not src.alias:
                    new_src.set("alias", exp.TableAlias(this=exp.to_identifier(name)))
                return new_src, [(alias, n, False) for n in slots]
            self.untraced.append(f"{name} (unknown source)")
            return src, []
        if isinstance(src, exp.Subquery) and isinstance(src.this, exp.Select) and _is_plain(src.this):
            injected = self.inject(src.this)
            if injected is None:
                self.untraced.append(f"subquery {src.alias_or_name}")
                return src, []
            new_body, slots = injected
            new_src = src.copy()
            new_src.set("this", new_body)
            return new_src, [(str(src.alias_or_name), n, False) for n in slots]
        self.untraced.append(f"{src.sql(DIALECT)[:60]}")
        return src, []

    def rewrite_sources(self, sel: exp.Select) -> list[tuple[str, int, bool]]:
        """Replace FROM/JOIN sources in-place on ``sel`` (a copy) and return their lineage refs."""
        refs: list[tuple[str, int, bool]] = []
        frm = _arg(sel, "from")
        if frm is not None and frm.this is not None:
            new_src, r = self.trace_source(frm.this)
            if new_src is not frm.this:
                frm.set("this", new_src)
            refs += r
        for j in sel.args.get("joins") or []:
            new_src, r = self.trace_source(j.this)
            if new_src is not j.this:
                j.set("this", new_src)
            refs += r
        return refs

    @staticmethod
    def lineage_projections(refs: list[tuple[str, int, bool]]) -> list[exp.Expression]:
        out: list[exp.Expression] = []
        for alias, n, direct in refs:
            for suf, col in LINEAGE_FIELDS:
                src_col = col if direct else f"{_PREFIX}{n}_{suf}"
                out.append(exp.alias_(exp.column(src_col, table=alias), f"{_PREFIX}{n}_{suf}"))
        return out

    def inject(self, sel: exp.Select) -> tuple[exp.Select, list[int]] | None:
        new = sel.copy()
        _set_arg(new, "with", None)
        refs = self.rewrite_sources(new)
        if not refs:
            return None
        for p in self.lineage_projections(refs):
            new.append("expressions", p)
        return new, [n for _, n, _ in refs]


def _group_key_map(sel: exp.Select) -> tuple[list[tuple[str, exp.Expression]] | None, str | None]:
    """Map each GROUP BY key (or, for DISTINCT, each projection) to (output name, expression)."""
    projs = sel.expressions
    names = [p.alias_or_name for p in projs]
    if len(set(n.lower() for n in names)) != len(names) or any(not n or n == "*" for n in names):
        return None, "output column names are not unique"
    by_alias = {n.lower(): p for n, p in zip(names, projs)}
    group = sel.args.get("group")
    if sel.args.get("distinct") is not None and group is None:
        if any(isinstance(p, exp.Star) or p.find(exp.Star) for p in projs):
            return None, "DISTINCT * cannot be mapped"
        return [(p.alias_or_name, p.unalias()) for p in projs], None
    if group is None:
        return [], None
    if any(group.args.get(k) for k in ("grouping_sets", "cube", "rollup")):
        return None, "GROUPING SETS / CUBE / ROLLUP"
    out: list[tuple[str, exp.Expression]] = []
    for g in group.expressions:
        target: exp.Expression | None = None
        if isinstance(g, exp.Literal) and not g.is_string:
            idx = int(str(g.this)) - 1
            if 0 <= idx < len(projs):
                target = projs[idx]
        elif isinstance(g, exp.Column) and not g.table and str(g.name).lower() in by_alias:
            cand = by_alias[str(g.name).lower()]
            # "GROUP BY x" where x is both a projection alias and a raw column: prefer projection
            target = cand
        if target is None:
            for p in projs:
                if p.unalias() == g:
                    target = p
                    break
        if target is None:
            return None, f"GROUP BY key {g.sql(DIALECT)} is not in the select list"
        out.append((target.alias_or_name, target.unalias()))
    return out, None


def _lineage_for_select(
    sel: exp.Select, catalog: SchemaCatalog, ctes: dict[str, exp.Expression], with_node: exp.With | None
) -> tuple[str | None, list[LineageSource], bool, list[str], list[str]]:
    """Returns (sql, sources, exact, untraced, notes) for one SELECT."""
    rw = _Rewriter(catalog, ctes)
    notes: list[str] = []
    if _is_plain(sel):
        injected = rw.inject(sel)
        if injected is None:
            return None, [], False, rw.untraced, ["no traceable base tables"]
        lin_sel, _ = injected
        exact = not rw.untraced
    else:
        keys, why = _group_key_map(sel)
        lin_sel = exp.Select()
        _set_arg(lin_sel, "from", _arg(sel, "from").copy() if _arg(sel, "from") is not None else None)
        if sel.args.get("joins"):
            lin_sel.set("joins", [j.copy() for j in sel.args["joins"]])
        if sel.args.get("where") is not None:
            lin_sel.set("where", sel.args["where"].copy())
        refs = rw.rewrite_sources(lin_sel)
        if not refs:
            return None, [], False, rw.untraced, ["no traceable base tables"]
        lin_sel.set("expressions", rw.lineage_projections(refs))
        orig_body = sel.copy()
        _set_arg(orig_body, "with", None)
        cond: exp.Expression | None = None
        exact = not rw.untraced
        if keys is None:
            notes.append(f"group filter dropped ({why}); records are a superset of contributors")
            exact = False
        else:
            preds = [
                exp.NullSafeEQ(this=exp.column(name, table="__q", quoted=True), expression=expr.copy())
                for name, expr in keys
            ]
            inner = exp.select("1").from_(exp.Subquery(this=orig_body, alias=exp.TableAlias(this=exp.to_identifier("__q"))))
            for p in preds:
                inner = inner.where(p)
            cond = exp.Exists(this=inner)
        if cond is not None:
            lin_sel = lin_sel.where(cond)
        if any(isinstance(n, exp.Window) for n in sel.find_all(exp.Window)) and keys:
            notes.append("window functions present")

    # assemble WITH: original CTEs (needed by the EXISTS copy / untraced sources) + injected copies
    cte_list: list[exp.CTE] = []
    if with_node is not None:
        cte_list += [c.copy() for c in with_node.expressions]
    for name, body in rw.new_ctes.items():
        cte_list.append(exp.CTE(this=body, alias=exp.TableAlias(this=exp.to_identifier(name))))
    if cte_list:
        _set_arg(lin_sel, "with", exp.With(expressions=cte_list, recursive=bool(with_node and with_node.args.get("recursive"))))
    return lin_sel.sql(DIALECT), rw.sources, exact, rw.untraced, notes


def _leaves(node: exp.Expression) -> list[exp.Select]:
    if isinstance(node, exp.Select):
        return [node]
    if isinstance(node, exp.Subquery):
        return _leaves(node.this)
    if isinstance(node, exp.SetOperation):
        return _leaves(node.this) + _leaves(node.expression)
    return []


def build_lineage_sql(sql: str, catalog: SchemaCatalog) -> LineagePlan:
    """Rewrite a *guard-validated* query into contributing-record queries (see module doc)."""
    try:
        root = sqlglot.parse_one(sql, read=DIALECT)
    except Exception as e:  # validated SQL should always parse
        return LineagePlan(supported=False, reason=f"parse error: {e}")
    while isinstance(root, exp.Subquery):
        root = root.this
    # Qualify every column with its source alias so group keys copied into the correlated
    # EXISTS filter bind to the OUTER row, never to the derived table "__q".
    qualified_ok = True
    try:
        root = qualify(root, schema=catalog.sqlglot_schema(), dialect=DIALECT, validate_qualify_columns=False,
                       quote_identifiers=False, identify=False)
    except Exception:  # pragma: no cover - validated SQL normally qualifies
        qualified_ok = False
    with_node = _arg(root, "with")
    ctes: dict[str, exp.Expression] = {}
    if with_node is not None:
        for c in with_node.expressions:
            ctes[str(c.alias).lower()] = c.this

    plan = LineagePlan(supported=False)
    if isinstance(root, exp.Select):
        branches = [root]
    elif isinstance(root, exp.SetOperation):
        branches = _leaves(root)
        plan.notes.append("set operation: branches traced independently")
    else:
        plan.reason = f"unsupported statement {type(root).__name__}"
        return plan

    exact_all = isinstance(root, exp.Select)
    for br in branches:
        q, srcs, exact, untraced, notes = _lineage_for_select(br, catalog, ctes, with_node)
        plan.untraced += untraced
        plan.notes += notes
        if q is None or not srcs:
            exact_all = False
            continue
        plan.queries.append(q)
        plan.sources.append(srcs)
        exact_all = exact_all and exact
    plan.supported = bool(plan.queries)
    plan.exact = plan.supported and exact_all and qualified_ok
    if not qualified_ok:
        plan.notes.append("columns could not be qualified; group filter may be imprecise")
    if not plan.supported:
        plan.reason = plan.reason or "no base canonical tables could be traced (" + "; ".join(plan.untraced or plan.notes) + ")"
    return plan
