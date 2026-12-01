"""Statistical analysis over the canonical warehouse + shared analytics infrastructure.

Tool ``statistics_summary`` (read-only, deterministic):

* **describe** — count / nulls / mean / std / quantiles / MAD of a column, optionally by group
  columns (also one-hop reference columns such as ``sensor.measure`` from ``sensor_reading``)
  and by time bucket (day / week / month of the table's time column, UTC).
* **correlate** — two numeric columns: Pearson *and* Spearman with p-values, n and a Fisher-z
  95% CI; per group when grouped, with Benjamini–Hochberg adjustment across groups.
* **compare_groups** — numeric column across the levels of a categorical column:
  Mann–Whitney U (2 groups, effect size = rank-biserial r) or Kruskal–Wallis
  (>2 groups, effect size = epsilon²) with BH-adjusted pairwise Mann–Whitney post-hoc tests.
* **association** — two categorical columns: chi-square test of independence with Cramér's V
  (Fisher's exact test for 2×2 tables with small expected counts).
* **precedence** — temporal precedence: how often an event of type A is followed by an event
  of type B within Δt, compared with the rate expected by chance (circular-shift permutation
  test that preserves the clustering of A events). Optional ``match_on`` key (e.g.
  ``equipment_id``) pairs events only within the same entity.

Every result is labelled *association, not causation*. Rows flagged ``_is_duplicate`` are
excluded. Identifiers are validated against ``canonical_schema.yaml`` (never interpolated
from free text) and values are bound as SQL parameters.

The module also hosts small shared helpers used by ``anomaly.py`` and ``predictive.py``:
:func:`resolve_access` (AppContext | connection | factory | path), :class:`EvidenceBuilder`,
robust scale estimates and Benjamini–Hochberg adjustment.
"""
from __future__ import annotations

import contextlib
import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone as dt_timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Literal, Sequence

import duckdb
import numpy as np
import pandas as pd
from pydantic import BaseModel, Field, field_validator
from scipy import stats as sps

from nexus.core.evidence import (
    EvidenceKind,
    EvidenceRef,
    Finding,
    FindingStatus,
    CauseBasis,
    SourceLocator,
    ToolResult,
)
from nexus.core.tooling import tool

__all__ = [
    "DataAccess",
    "resolve_access",
    "EvidenceBuilder",
    "robust_location_scale",
    "bh_adjust",
    "describe_values",
    "correlation_test",
    "compare_groups_test",
    "chi_square_test",
    "temporal_precedence",
    "StatsParams",
    "EventSpec",
    "statistics_summary",
    "ASSOCIATION_NOTE",
    "guarded",
]

LINEAGE = ["_record_id", "_source_id", "_source_file", "_source_sheet", "_source_row"]
RECORD_CAP = 200
ASSOCIATION_NOTE = ("Statistical association only — not evidence of causation; confounders (line, product, "
                    "period, shift) may explain it.")
NUMERIC_TYPES = {"float", "int"}
CATEGORICAL_TYPES = {"category", "text", "id", "bool"}
TIME_TYPES = {"ts", "date"}


# =========================================================================== shared infrastructure


def _to_naive_utc(v: Any) -> datetime | None:
    if v is None:
        return None
    if isinstance(v, pd.Timestamp):
        if pd.isna(v):
            return None
        v = v.to_pydatetime()
    if isinstance(v, datetime):
        if v.tzinfo is not None:
            v = v.astimezone(dt_timezone.utc).replace(tzinfo=None)
        return v
    if isinstance(v, date):
        return datetime.combine(v, datetime.min.time())
    try:
        t = pd.Timestamp(v)
    except (TypeError, ValueError):
        return None
    return None if pd.isna(t) else _to_naive_utc(t.to_pydatetime())


@dataclass
class DataAccess:
    """How a tool reaches the warehouse: a connection factory plus version / settings."""

    factory: Callable[[], duckdb.DuckDBPyConnection]
    owns_connections: bool = True
    version: str | None = None
    settings: Any = None
    configured_as_of: Any = None
    ctx: Any = None

    @contextlib.contextmanager
    def connect(self) -> Iterator[duckdb.DuckDBPyConnection]:
        con = self.factory()
        try:
            yield con
        finally:
            if self.owns_connections:
                con.close()

    def as_of(self, con: duckdb.DuckDBPyConnection) -> tuple[datetime | None, str]:
        """Analysis anchor: configured > meta.build_info('as_of') > latest event time."""
        from nexus.analytics.kpi import resolve_as_of  # noqa: PLC0415 - avoid import cycles

        v, src = resolve_as_of(con, configured=self.configured_as_of)
        return _to_naive_utc(v), src

    @property
    def cache_dir(self) -> Path | None:
        """Per-warehouse-version cache directory (only for an AppContext with a version)."""
        if self.settings is None or self.version is None:
            return None
        return Path(self.settings.data_dir) / "cache" / "analytics" / str(self.version)


def resolve_access(ctx: Any) -> DataAccess:
    """Accept an ``AppContext``, a DuckDB connection, a connection factory or a database path."""
    if isinstance(ctx, DataAccess):
        return ctx
    if isinstance(ctx, duckdb.DuckDBPyConnection):
        return DataAccess(factory=lambda: ctx, owns_connections=False)
    if isinstance(ctx, (str, Path)):
        from nexus.storage.warehouse import connect_readonly  # noqa: PLC0415

        p = Path(ctx)
        return DataAccess(factory=lambda: connect_readonly(p))
    if hasattr(ctx, "connect") and hasattr(ctx, "settings"):
        settings = ctx.settings
        return DataAccess(factory=ctx.connect, version=getattr(ctx, "version", None), settings=settings,
                          configured_as_of=getattr(settings, "as_of", None) or None, ctx=ctx)
    if callable(ctx):
        return DataAccess(factory=ctx)
    raise TypeError(f"unsupported context {type(ctx).__name__}")


def table_columns(con: duckdb.DuckDBPyConnection, table: str) -> set[str]:
    rows = con.execute("SELECT column_name FROM information_schema.columns WHERE table_schema = 'main' "
                       "AND table_name = ?", [table]).fetchall()
    return {r[0] for r in rows}


def not_dup(cols: set[str], alias: str = "") -> str:
    a = f"{alias}." if alias else ""
    return f"NOT coalesce({a}_is_duplicate, false)" if "_is_duplicate" in cols else "TRUE"


def qident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def schema() -> Any:
    from nexus.semantic.layer import load_canonical_schema  # noqa: PLC0415

    return load_canonical_schema()


def _jsonable(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, (np.integer,)):
        return int(v)
    if isinstance(v, (np.floating, float)):
        f = float(v)
        return None if math.isnan(f) or math.isinf(f) else f
    if isinstance(v, (np.bool_,)):
        return bool(v)
    if isinstance(v, (pd.Timestamp, datetime)):
        t = _to_naive_utc(v)
        return t.isoformat() if t else None
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [_jsonable(x) for x in v]
    if isinstance(v, np.ndarray):
        return [_jsonable(x) for x in v.tolist()]
    return v


def rnd(v: Any, nd: int = 4) -> Any:
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return v
    if math.isnan(f) or math.isinf(f):
        return None
    return round(f, nd)


class EvidenceBuilder:
    """Accumulates tool-local evidence (E1..En) with original-source locators."""

    def __init__(self, tool_name: str, warehouse_version: str | None = None):
        self.tool = tool_name
        self.version = warehouse_version
        self.items: list[EvidenceRef] = []

    def _next(self) -> str:
        return f"E{len(self.items) + 1}"

    def records(self, table: str, df: pd.DataFrame | Sequence[dict[str, Any]], title: str, *,
                cap: int = RECORD_CAP, total: int | None = None, preview_cols: Sequence[str] = (),
                flags: Sequence[str] = ()) -> str | None:
        """Record evidence from rows carrying lineage columns; ``None`` when there are no rows."""
        rows = df.to_dict("records") if isinstance(df, pd.DataFrame) else list(df)
        rows = [r for r in rows if r.get("_record_id")]
        if not rows:
            return None
        seen: set[str] = set()
        uniq = []
        for r in rows:
            if r["_record_id"] in seen:
                continue
            seen.add(r["_record_id"])
            uniq.append(r)
        n = len(uniq) if total is None else total
        kept = uniq[:cap]
        eid = self._next()
        fl = list(flags)
        if n > len(kept):
            fl.append("truncated")
        self.items.append(EvidenceRef(
            id=eid, kind=EvidenceKind.record, table=table, tool=self.tool, warehouse_version=self.version,
            title=title + (f" (first {len(kept)} of {n})" if n > len(kept) else ""),
            record_ids=[str(r["_record_id"]) for r in kept],
            locators=[SourceLocator(source_id=r.get("_source_id"), source_file=r.get("_source_file"),
                                    sheet=r.get("_source_sheet"),
                                    row=int(r["_source_row"]) if r.get("_source_row") is not None
                                    and not pd.isna(r.get("_source_row")) else None,
                                    record_id=str(r["_record_id"])) for r in kept],
            row_count=n,
            preview=[_jsonable({c: r.get(c) for c in preview_cols}) for r in kept[:10]] if preview_cols else [],
            flags=fl,
        ))
        return eid

    def computation(self, title: str, formula: str, inputs: dict[str, Any] | None = None, output: Any = None, *,
                    sql: str | None = None, preview: Sequence[dict[str, Any]] = (), row_count: int | None = None,
                    flags: Sequence[str] = ()) -> str:
        eid = self._next()
        self.items.append(EvidenceRef(
            id=eid, kind=EvidenceKind.computation, title=title, tool=self.tool, warehouse_version=self.version,
            formula=formula, inputs=_jsonable(inputs or {}), output=_jsonable(output), sql=sql,
            preview=[_jsonable(dict(p)) for p in list(preview)[:20]], row_count=row_count, flags=list(flags),
        ))
        return eid

    def absorb(self, other: Sequence[EvidenceRef]) -> dict[str, str]:
        """Copy evidence produced by another engine (e.g. the KPI engine), renumbering ids."""
        mapping = {}
        for ev in other:
            nid = self._next()
            mapping[ev.id] = nid
            self.items.append(ev.model_copy(update={"id": nid, "tool": self.tool}))
        return mapping


def guarded(tool_name: str) -> Callable[[Callable[..., ToolResult]], Callable[..., ToolResult]]:
    """Turn a missing warehouse into an ``insufficient`` result (direct API calls must not raise for it)."""
    import functools

    def deco(fn: Callable[..., ToolResult]) -> Callable[..., ToolResult]:
        @functools.wraps(fn)
        def wrapper(ctx: Any, params: Any) -> ToolResult:
            from nexus.storage.warehouse import NoWarehouseError  # noqa: PLC0415

            try:
                return fn(ctx, params)
            except NoWarehouseError as e:
                msg = f"no warehouse available: {e}"
                return ToolResult(tool=tool_name, status="insufficient", summary=msg,
                                  findings=[Finding(claim=msg, status=FindingStatus.insufficient)])
        return wrapper
    return deco


def finding(claim: str, status: FindingStatus = FindingStatus.verified, evidence_ids: Sequence[str | None] = (),
            basis: CauseBasis | None = None, notes: str | None = None) -> Finding:
    return Finding(claim=claim, status=status, evidence_ids=[e for e in evidence_ids if e], basis=basis, notes=notes)


# =========================================================================== statistics helpers


def robust_location_scale(x: Sequence[float] | np.ndarray) -> tuple[float | None, float | None, str]:
    """Median and robust σ estimate: 1.4826·MAD, falling back to 1.2533·mean|x−median| when MAD = 0
    (Iglewicz & Hoaglin). Returns (median, scale, method); scale ``None`` when degenerate."""
    a = np.asarray(x, dtype=float)
    a = a[np.isfinite(a)]
    if a.size == 0:
        return None, None, "empty"
    med = float(np.median(a))
    mad = float(np.median(np.abs(a - med)))
    if mad > 0:
        return med, 1.4826 * mad, "1.4826*MAD"
    meanad = float(np.mean(np.abs(a - med)))
    if meanad > 0:
        return med, 1.2533 * meanad, "1.2533*meanAD (MAD=0)"
    return med, None, "constant"


def bh_adjust(pvals: Sequence[float | None]) -> list[float | None]:
    """Benjamini–Hochberg FDR-adjusted p-values (``None`` entries are passed through)."""
    idx = [i for i, p in enumerate(pvals) if p is not None and not (isinstance(p, float) and math.isnan(p))]
    out: list[float | None] = [None] * len(pvals)
    m = len(idx)
    if m == 0:
        return out
    ps = np.array([float(pvals[i]) for i in idx])
    order = np.argsort(ps)
    ranked = ps[order] * m / (np.arange(m) + 1)
    adj = np.minimum.accumulate(ranked[::-1])[::-1]
    adj = np.minimum(adj, 1.0)
    for k, o in enumerate(order):
        out[idx[o]] = float(adj[k])
    return out


def describe_values(values: Sequence[Any] | pd.Series, numeric: bool = True, top: int = 10) -> dict[str, Any]:
    s = pd.Series(values)
    n_total = int(len(s))
    if numeric:
        x = pd.to_numeric(s, errors="coerce")
        v = x.dropna().to_numpy(dtype=float)
        out: dict[str, Any] = {"n": int(v.size), "nulls": n_total - int(v.size)}
        if v.size:
            med, scale, _ = robust_location_scale(v)
            out.update(mean=rnd(v.mean()), std=rnd(v.std(ddof=1)) if v.size > 1 else None, min=rnd(v.min()),
                       p25=rnd(np.quantile(v, 0.25)), median=rnd(med), p75=rnd(np.quantile(v, 0.75)),
                       max=rnd(v.max()), mad=rnd(float(np.median(np.abs(v - med)))), sum=rnd(v.sum()),
                       robust_sd=rnd(scale))
        return out
    nonnull = s.dropna()
    vc = nonnull.astype(str).value_counts()
    return {"n": int(nonnull.size), "nulls": n_total - int(nonnull.size), "distinct": int(vc.size),
            "top": [{"value": k, "count": int(c), "share": rnd(c / max(1, nonnull.size))} for k, c in vc.head(top).items()]}


def _effect_label(v: float | None, cuts: tuple[float, float, float]) -> str | None:
    if v is None:
        return None
    a = abs(v)
    return "negligible" if a < cuts[0] else "small" if a < cuts[1] else "medium" if a < cuts[2] else "large"


def correlation_test(x: Sequence[float], y: Sequence[float]) -> dict[str, Any]:
    """Pearson + Spearman with p-values and a Fisher-z 95% CI for Pearson r."""
    a = pd.DataFrame({"x": pd.to_numeric(pd.Series(x), errors="coerce"),
                      "y": pd.to_numeric(pd.Series(y), errors="coerce")}).dropna()
    n = int(len(a))
    out: dict[str, Any] = {"n": n}
    if n < 3 or a["x"].nunique() < 2 or a["y"].nunique() < 2:
        out["insufficient"] = "need ≥3 paired values with variation in both variables"
        return out
    pr = sps.pearsonr(a["x"], a["y"])
    sr = sps.spearmanr(a["x"], a["y"])
    r = float(pr.statistic)
    out.update(pearson_r=rnd(r), pearson_p=float(pr.pvalue), spearman_rho=rnd(float(sr.statistic)),
               spearman_p=float(sr.pvalue))
    if n > 3 and abs(r) < 1:
        z = math.atanh(r)
        se = 1 / math.sqrt(n - 3)
        out["pearson_ci95"] = [rnd(math.tanh(z - 1.96 * se)), rnd(math.tanh(z + 1.96 * se))]
    out["effect_size"] = _effect_label(float(sr.statistic), (0.1, 0.3, 0.5))
    return out


def compare_groups_test(values: Sequence[float], groups: Sequence[Any], max_pairs: int = 45) -> dict[str, Any]:
    """Mann–Whitney (2 groups) / Kruskal–Wallis (>2 groups) with effect sizes and BH post-hoc."""
    df = pd.DataFrame({"v": pd.to_numeric(pd.Series(values), errors="coerce"), "g": pd.Series(groups)}).dropna()
    df["g"] = df["g"].astype(str)
    sizes = df.groupby("g")["v"].size()
    keep = sizes[sizes >= 2].index
    df = df[df["g"].isin(keep)]
    levels = sorted(df["g"].unique())
    out: dict[str, Any] = {"groups": len(levels), "n": int(len(df)),
                           "medians": {g: rnd(df.loc[df["g"] == g, "v"].median()) for g in levels},
                           "sizes": {g: int((df["g"] == g).sum()) for g in levels}}
    if len(levels) < 2:
        out["insufficient"] = "need ≥2 groups with ≥2 values each"
        return out
    samples = [df.loc[df["g"] == g, "v"].to_numpy() for g in levels]
    if np.ptp(np.concatenate(samples)) == 0:
        out["insufficient"] = "all values are identical"
        return out
    if len(levels) == 2:
        u = sps.mannwhitneyu(samples[0], samples[1], alternative="two-sided")
        n1, n2 = len(samples[0]), len(samples[1])
        rb = 1 - 2 * float(u.statistic) / (n1 * n2)  # rank-biserial (positive => group 2 larger)
        out.update(test="mann_whitney_u", statistic=rnd(float(u.statistic)), p_value=float(u.pvalue),
                   effect_size_name="rank_biserial_r", effect_size=rnd(-rb), effect_label=_effect_label(rb, (0.1, 0.3, 0.5)),
                   effect_direction=f"positive = {levels[0]} tends to be larger than {levels[1]}")
        return out
    h = sps.kruskal(*samples)
    k, n = len(samples), len(df)
    eps2 = max(0.0, (float(h.statistic) - k + 1) / (n - k)) if n > k else None
    out.update(test="kruskal_wallis", statistic=rnd(float(h.statistic)), p_value=float(h.pvalue),
               effect_size_name="epsilon_squared", effect_size=rnd(eps2),
               effect_label=_effect_label(math.sqrt(eps2) if eps2 is not None else None, (0.1, 0.3, 0.5)))
    pairs = []
    for i in range(k):
        for j in range(i + 1, k):
            if len(pairs) >= max_pairs:
                break
            u = sps.mannwhitneyu(samples[i], samples[j], alternative="two-sided")
            pairs.append({"a": levels[i], "b": levels[j], "p_value": float(u.pvalue),
                          "rank_biserial_r": rnd(-(1 - 2 * float(u.statistic) / (len(samples[i]) * len(samples[j]))))})
    for p, adj in zip(pairs, bh_adjust([p["p_value"] for p in pairs])):
        p["p_adjusted_bh"] = adj
    out["posthoc"] = pairs
    out["posthoc_note"] = "pairwise Mann–Whitney U, Benjamini–Hochberg adjusted" + (
        f" (first {max_pairs} pairs)" if k * (k - 1) // 2 > max_pairs else "")
    return out


def chi_square_test(a: Sequence[Any], b: Sequence[Any], max_levels: int = 30) -> dict[str, Any]:
    """Chi-square independence test with Cramér's V; Fisher exact for small 2×2 tables."""
    df = pd.DataFrame({"a": pd.Series(a), "b": pd.Series(b)}).dropna().astype(str)
    out: dict[str, Any] = {"n": int(len(df))}
    if df.empty:
        out["insufficient"] = "no paired values"
        return out
    top_a = df["a"].value_counts().head(max_levels).index
    top_b = df["b"].value_counts().head(max_levels).index
    trunc = df["a"].nunique() > max_levels or df["b"].nunique() > max_levels
    df = df[df["a"].isin(top_a) & df["b"].isin(top_b)]
    tab = pd.crosstab(df["a"], df["b"])
    out["table_shape"] = list(tab.shape)
    if trunc:
        out["note"] = f"only the {max_levels} most frequent levels of each variable were tested"
    if tab.shape[0] < 2 or tab.shape[1] < 2:
        out["insufficient"] = "need ≥2 levels in both variables"
        return out
    chi2, p, dof, expected = sps.chi2_contingency(tab.to_numpy())
    n = tab.to_numpy().sum()
    v = math.sqrt(chi2 / (n * (min(tab.shape) - 1))) if n else None
    out.update(test="chi_square", statistic=rnd(chi2), dof=int(dof), p_value=float(p), cramers_v=rnd(v),
               effect_label=_effect_label(v, (0.1, 0.3, 0.5)),
               min_expected=rnd(float(expected.min())))
    if tab.shape == (2, 2) and expected.min() < 5:
        f = sps.fisher_exact(tab.to_numpy())
        out.update(test="fisher_exact", p_value=float(f.pvalue), odds_ratio=rnd(float(f.statistic)),
                   note="Fisher's exact test used (expected count < 5 in a 2×2 table)")
    elif expected.min() < 5:
        out["warning"] = "some expected counts < 5: chi-square approximation may be unreliable"
    resid = (tab - expected) / np.sqrt(np.where(expected > 0, expected, np.nan))
    cells = [{"a": r, "b": c, "observed": int(tab.loc[r, c]), "expected": rnd(float(expected[i, j]), 2),
              "std_residual": rnd(float(resid.iloc[i, j]), 2)}
             for i, r in enumerate(tab.index) for j, c in enumerate(tab.columns)]
    out["top_cells"] = sorted(cells, key=lambda d: -(abs(d["std_residual"] or 0)))[:10]
    return out


def temporal_precedence(a_times: Sequence[Any], b_times: Sequence[Any], window: timedelta, *,
                        span: tuple[datetime, datetime] | None = None, a_keys: Sequence[Any] | None = None,
                        b_keys: Sequence[Any] | None = None, n_permutations: int = 999,
                        seed: int = 0) -> dict[str, Any]:
    """Share of B events preceded by ≥1 A event within ``window`` (same key when keys are given),
    versus a circular-shift permutation null (A times shifted by a random offset within the span,
    per key), which keeps the clustering of A events. p = (1 + #null ≥ observed) / (1 + n_perm)."""
    ta = pd.to_datetime(pd.Series(list(a_times))).reset_index(drop=True)
    tb = pd.to_datetime(pd.Series(list(b_times))).reset_index(drop=True)
    ka = pd.Series(list(a_keys) if a_keys is not None else ["*"] * len(ta)).astype(str)
    kb = pd.Series(list(b_keys) if b_keys is not None else ["*"] * len(tb)).astype(str)
    ok_a, ok_b = ta.notna(), tb.notna()
    ta, ka, tb, kb = ta[ok_a].reset_index(drop=True), ka[ok_a].reset_index(drop=True), tb[ok_b].reset_index(drop=True), kb[ok_b].reset_index(drop=True)
    out: dict[str, Any] = {"n_a": int(len(ta)), "n_b": int(len(tb)), "window_hours": rnd(window.total_seconds() / 3600, 3)}
    if len(ta) == 0 or len(tb) == 0:
        out["insufficient"] = "no events of one of the types"
        return out
    if span is None:
        lo = min(ta.min(), tb.min()) - window
        hi = max(ta.max(), tb.max())
    else:
        lo, hi = pd.Timestamp(span[0]), pd.Timestamp(span[1])
    L = (hi - lo).total_seconds()
    w = window.total_seconds()
    if L <= w:
        out["insufficient"] = "observation span is not longer than the window"
        return out
    a_sec = ((ta - lo).dt.total_seconds()).to_numpy()
    b_sec = ((tb - lo).dt.total_seconds()).to_numpy()
    # every B event counts in the denominator; B events whose key has no A event are never preceded
    groups = {k: (a_sec[(ka == k).to_numpy()], b_sec[(kb == k).to_numpy()]) for k in sorted(set(kb))}

    def stat(shifts: dict[str, float] | None) -> tuple[int, list[int]]:
        hit_total = 0
        hits_idx: list[int] = []
        for k, (aa, bb) in groups.items():
            if aa.size == 0 or bb.size == 0:
                continue
            a_s = np.sort(((aa + shifts[k]) % L) if shifts else aa)
            # B is preceded when some A lies in [b - w, b)  (strictly before B)
            left = np.searchsorted(a_s, bb - w, side="left")
            right = np.searchsorted(a_s, bb, side="left")
            hit = right > left
            if shifts is None:
                bidx = np.nonzero((kb == k).to_numpy())[0]
                hits_idx.extend(bidx[hit].tolist())
            hit_total += int(hit.sum())
        return hit_total, hits_idx

    observed, hit_idx = stat(None)
    rng = np.random.default_rng(seed)
    null = np.empty(n_permutations)
    for i in range(n_permutations):
        null[i] = stat({k: float(rng.uniform(0, L)) for k in groups})[0]  # one draw per key, fixed order
    expected = float(null.mean())
    p = (1 + int((null >= observed).sum())) / (1 + n_permutations)
    nb = int(sum(len(v[1]) for v in groups.values()))
    out.update(
        b_preceded=observed, b_considered=nb, share_preceded=rnd(observed / nb) if nb else None,
        expected_by_chance=rnd(expected, 3), expected_share=rnd(expected / nb) if nb else None,
        lift=rnd(observed / expected, 3) if expected > 0 else None, p_value=rnd(p, 5),
        null_quantiles={"p5": rnd(float(np.quantile(null, 0.05)), 2), "p50": rnd(float(np.quantile(null, 0.5)), 2),
                        "p95": rnd(float(np.quantile(null, 0.95)), 2)},
        n_permutations=n_permutations, seed=seed, span=[lo.isoformat(), hi.isoformat()],
        preceded_b_index=hit_idx,
        method="circular-shift permutation of A times within the observation span"
               + (" (per matching key)" if a_keys is not None else ""),
    )
    return out


# =========================================================================== statistics_summary tool


class EventSpec(BaseModel):
    """Event type for precedence analysis: rows of a canonical table with a time column."""

    table: str = Field(description="canonical table with a time column, e.g. 'downtime_event', 'failure'")
    filters: dict[str, Any] = Field(default_factory=dict, description="column -> value or list of values (equality)")
    time_column: str | None = Field(default=None, description="default: the table's time column")


class StatsParams(BaseModel):
    """Parameters of the ``statistics_summary`` tool."""

    table: str | None = Field(default=None, description="canonical table, e.g. 'quality_inspection', 'sensor_reading'")
    column: str | None = Field(default=None, description="column to analyse; 'ref_table.column' follows one reference "
                                                         "(e.g. 'product_batch.material_lot' from quality_inspection)")
    denominator: str | None = Field(default=None, description="optional numeric column: analyse column/denominator "
                                                              "per row (pooled ratio = Σcolumn/Σdenominator)")
    target: str | None = Field(default=None, description="second variable (numeric → correlation, categorical → "
                                                         "group comparison / chi-square)")
    analysis: Literal["auto", "describe", "correlate", "compare_groups", "association", "precedence"] = "auto"
    group_by: list[str] = Field(default_factory=list, description="grouping columns (same syntax as column)")
    time_grain: Literal["day", "week", "month"] | None = None
    filters: dict[str, Any] = Field(default_factory=dict, description="column -> value | list (equality / IN)")
    start: datetime | None = Field(default=None, description="window start on the table's time column (UTC)")
    end: datetime | None = Field(default=None, description="window end, exclusive (UTC)")
    time_expression: str | None = Field(default=None, description="EN/AZ expression relative to the data as_of")
    event_a: EventSpec | None = Field(default=None, description="precedence: candidate preceding event")
    event_b: EventSpec | None = Field(default=None, description="precedence: outcome event")
    window_hours: float = Field(default=24.0, gt=0, description="precedence window Δt")
    match_on: str | None = Field(default=None, description="precedence: key present in both tables, e.g. 'equipment_id'")
    n_permutations: int = Field(default=999, ge=99, le=9999)
    seed: int = 0
    max_groups: int = Field(default=50, ge=2, le=500)

    @field_validator("group_by", mode="before")
    @classmethod
    def _lst(cls, v: Any) -> list[str]:
        if v is None or v == "":
            return []
        return [v] if isinstance(v, str) else list(v)


@dataclass
class _ColRef:
    expr: str           # SQL expression
    alias: str          # output column name
    type: str           # canonical logical type
    join: str | None    # JOIN clause needed
    label: str


class _QueryPlan:
    """Validated column references for one base table (+ one-hop reference joins)."""

    def __init__(self, con: duckdb.DuckDBPyConnection, table: str):
        sch = schema()
        if table not in sch.tables:
            raise ValueError(f"unknown canonical table '{table}' (known: {', '.join(sorted(sch.tables))})")
        self.sch = sch
        self.table = table
        self.t = sch.tables[table]
        self.cols = table_columns(con, table)
        if not self.cols:
            raise LookupError(f"table main.{table} is not present in this warehouse")
        self.con = con
        self.joins: dict[str, str] = {}

    def ref(self, spec: str) -> _ColRef:
        spec = spec.strip()
        if "." in spec:
            rt, rc = spec.split(".", 1)
            if rt == self.table:
                return self.ref(rc)
            refcols = [c for c in self.t.reference_columns() if c.ref_table == rt]
            if not refcols or rt not in self.sch.tables:
                raise ValueError(f"'{spec}': {self.table} has no reference to '{rt}'")
            target = self.sch.tables[rt]
            if rc not in target.columns:
                raise ValueError(f"'{spec}': unknown column '{rc}' of {rt}")
            rcols = table_columns(self.con, rt)
            if rc not in rcols:
                raise LookupError(f"'{spec}': column not present in this warehouse")
            via = refcols[0]
            alias = f"j_{rt}"
            if alias not in self.joins:
                pk = via.references[1]
                self.joins[alias] = (f"LEFT JOIN (SELECT * FROM main.{qident(rt)} WHERE {not_dup(rcols)}) {alias} "
                                     f"ON {alias}.{qident(pk)} = b.{qident(via.name)}")
            return _ColRef(f"{alias}.{qident(rc)}", f"{rt}__{rc}", target.columns[rc].type, alias, spec)
        if spec not in self.t.columns:
            raise ValueError(f"unknown column '{spec}' of {self.table} (known: {', '.join(self.t.columns)})")
        if spec not in self.cols:
            raise LookupError(f"column {self.table}.{spec} is not present in this warehouse")
        return _ColRef(f"b.{qident(spec)}", spec, self.t.columns[spec].type, None, spec)

    def time_ref(self, col: str | None = None) -> _ColRef | None:
        c = col or self.t.time_column
        if not c:
            return None
        return self.ref(c)


def _window(p: StatsParams | Any, as_of: datetime | None) -> tuple[datetime | None, datetime | None, str | None]:
    start, end, label = _to_naive_utc(getattr(p, "start", None)), _to_naive_utc(getattr(p, "end", None)), None
    expr = getattr(p, "time_expression", None)
    if expr:
        from nexus.semantic.timeparse import resolve_time  # noqa: PLC0415

        tr = resolve_time(expr, as_of)
        if tr is None:
            raise ValueError(f"could not parse time expression '{expr}'")
        start, end, label = tr.start, tr.end, tr.label
    return start, end, label


def _filter_sql(plan: _QueryPlan, filters: dict[str, Any], args: list[Any]) -> list[str]:
    conds = []
    for k, v in (filters or {}).items():
        r = plan.ref(k)
        if v is None:
            conds.append(f"{r.expr} IS NULL")
        elif isinstance(v, (list, tuple, set)):
            vals = list(v)
            if not vals:
                continue
            conds.append(f"{r.expr} IN ({', '.join('?' * len(vals))})")
            args.extend(vals)
        else:
            conds.append(f"{r.expr} = ?")
            args.append(v)
    return conds


def _load_frame(con: duckdb.DuckDBPyConnection, plan: _QueryPlan, refs: Sequence[_ColRef], filters: dict[str, Any],
                start: datetime | None, end: datetime | None, grain: str | None,
                time_col: str | None = None) -> tuple[pd.DataFrame, str, list[str]]:
    warnings: list[str] = []
    args: list[Any] = []
    sel = [f"{r.expr} AS {qident(r.alias)}" for r in refs]
    sel += [f"b.{qident(c)}" for c in LINEAGE if c in plan.cols]
    conds = [not_dup(plan.cols, "b")] + _filter_sql(plan, filters, args)
    tref = plan.time_ref(time_col)
    if (start or end or grain) and tref is None:
        warnings.append(f"{plan.table} has no time column: time window / grain ignored")
    if tref is not None:
        if start:
            conds.append(f"{tref.expr} >= ?")
            args.append(start)
        if end:
            conds.append(f"{tref.expr} < ?")
            args.append(end)
        if grain:
            sel.append(f"CAST(date_trunc('{grain}', {tref.expr}) AS DATE) AS period")
    sql = (f"SELECT {', '.join(sel)} FROM main.{qident(plan.table)} b {' '.join(plan.joins.values())} "
           f"WHERE {' AND '.join(conds)}")
    df = con.execute(sql, args).df()
    return df, sql, warnings


def _is_num(t: str) -> bool:
    return t in NUMERIC_TYPES


@guarded("statistics_summary")
def statistics_summary(ctx: Any, params: StatsParams | dict[str, Any]) -> ToolResult:
    """Callable directly (API) and as the ``statistics_summary`` tool."""
    p = params if isinstance(params, StatsParams) else StatsParams.model_validate(params)
    acc = resolve_access(ctx)
    ev = EvidenceBuilder("statistics_summary", acc.version)
    try:
        with acc.connect() as con:
            as_of, _ = acc.as_of(con)
            if p.analysis == "precedence" or (p.event_a and p.event_b and p.analysis == "auto"):
                return _precedence(con, p, as_of, ev)
            if not p.table or not p.column:
                return ToolResult(tool="statistics_summary", status="error",
                                  summary="statistics_summary needs 'table' and 'column' (or event_a/event_b for precedence)")
            return _summary(con, p, as_of, ev)
    except (ValueError, LookupError) as e:
        return ToolResult(tool="statistics_summary", status="error", summary=str(e))


def _summary(con: duckdb.DuckDBPyConnection, p: StatsParams, as_of: datetime | None, ev: EvidenceBuilder) -> ToolResult:
    plan = _QueryPlan(con, p.table)  # type: ignore[arg-type]
    col = plan.ref(p.column)  # type: ignore[arg-type]
    den = plan.ref(p.denominator) if p.denominator else None
    tgt = plan.ref(p.target) if p.target else None
    groups = [plan.ref(g) for g in p.group_by]
    refs = [col] + ([den] if den else []) + ([tgt] if tgt else []) + groups
    start, end, wlabel = _window(p, as_of)
    df, sql, warnings = _load_frame(con, plan, refs, p.filters, start, end, p.time_grain)
    gkeys = [g.alias for g in groups] + (["period"] if p.time_grain else [])
    numeric = _is_num(col.type) or den is not None
    if den is not None:
        if not (_is_num(col.type) and _is_num(den.type)):
            raise ValueError("column and denominator must both be numeric")
        num = pd.to_numeric(df[col.alias], errors="coerce")
        dd = pd.to_numeric(df[den.alias], errors="coerce")
        valid = dd > 0
        df["__value"] = np.where(valid, num / dd.where(valid), np.nan)
        excluded = int((~valid | num.isna()).sum())
        if excluded:
            warnings.append(f"{excluded} rows without a positive {den.label} or with null {col.label} excluded from the ratio")
    else:
        df["__value"] = df[col.alias]
    vlabel = f"{col.label}/{den.label}" if den else col.label
    coverage = {"table": p.table, "rows": int(len(df)), "window": {"start": _jsonable(start), "end": _jsonable(end),
                "label": wlabel}, "filters": p.filters, "duplicates_excluded": True}
    if df.empty:
        return ToolResult(tool="statistics_summary", status="insufficient", coverage=coverage, warnings=warnings,
                          summary=f"no {p.table} rows match the filters/window",
                          findings=[finding(f"No {p.table} rows match the filters/window.", FindingStatus.insufficient)])
    rec_id = ev.records(p.table, df, f"{p.table} rows analysed", preview_cols=[r.alias for r in refs])

    analysis = p.analysis
    if analysis == "auto":
        if tgt is None:
            analysis = "describe"
        elif numeric and _is_num(tgt.type):
            analysis = "correlate"
        elif numeric or _is_num(tgt.type):
            analysis = "compare_groups"
        else:
            analysis = "association"

    data: dict[str, Any] = {"analysis": analysis, "variable": vlabel, "type": "numeric" if numeric else "categorical",
                            "group_by": gkeys, "as_of": _jsonable(as_of)}
    findings: list[Finding] = []
    charts: list[dict[str, Any]] = []

    # ---- descriptive statistics (always)
    if gkeys:
        rows = []
        grouped = df.groupby(gkeys, dropna=False, sort=True)
        for key, g in grouped:
            key = key if isinstance(key, tuple) else (key,)
            d = describe_values(g["__value"], numeric)
            if den is not None:
                s_den = pd.to_numeric(g[den.alias], errors="coerce")
                s_num = pd.to_numeric(g[col.alias], errors="coerce")
                ok = (s_den > 0) & s_num.notna()
                d["pooled_ratio"] = rnd(s_num[ok].sum() / s_den[ok].sum()) if s_den[ok].sum() > 0 else None
            rows.append({**{k: _jsonable(v) for k, v in zip(gkeys, key)}, **d})
        rows.sort(key=lambda r: (-(r.get("n") or 0)) if not p.time_grain else 0)
        if len(rows) > p.max_groups:
            warnings.append(f"{len(rows)} groups; only the {p.max_groups} largest are returned")
            rows = rows[: p.max_groups]
        data["groups"] = rows
    data["overall"] = describe_values(df["__value"], numeric)
    if den is not None:
        s_den = pd.to_numeric(df[den.alias], errors="coerce")
        s_num = pd.to_numeric(df[col.alias], errors="coerce")
        ok = (s_den > 0) & s_num.notna()
        data["overall"]["pooled_ratio"] = rnd(s_num[ok].sum() / s_den[ok].sum()) if s_den[ok].sum() > 0 else None
    formula = ("n, mean, std (ddof=1), quantiles (linear), median, MAD = median|x−median|, robust_sd = 1.4826·MAD"
               if numeric else "counts and shares of each value")
    if den is not None:
        formula += f"; per-row value = {col.label}/{den.label} (rows with {den.label} > 0); pooled_ratio = Σ{col.label}/Σ{den.label}"
    desc_id = ev.computation(f"Descriptive statistics of {vlabel}" + (f" by {', '.join(gkeys)}" if gkeys else ""),
                             formula, {"table": p.table, "filters": p.filters, "group_by": gkeys,
                                       "window": coverage["window"]},
                             data["overall"], sql=sql, preview=data.get("groups", [])[:20], row_count=len(df))
    o = data["overall"]
    if numeric and o.get("n"):
        claim = (f"{vlabel} over {o['n']} {p.table} rows: median {o.get('median')}, mean {o.get('mean')}, "
                 f"range {o.get('min')}–{o.get('max')}" + (f", pooled ratio {o['pooled_ratio']}" if o.get("pooled_ratio") is not None else ""))
    else:
        top = (o.get("top") or [{}])[0]
        claim = f"{vlabel}: {o.get('n')} values, {o.get('distinct')} distinct; most frequent '{top.get('value')}' ({top.get('count')})"
    findings.append(finding(claim, FindingStatus.verified, [desc_id, rec_id]))
    if gkeys and numeric and data.get("groups"):
        metric_key = "pooled_ratio" if den is not None else "mean"
        x = gkeys[0] if not p.time_grain else "period"
        charts.append({"type": "line" if p.time_grain else "bar", "title": f"{vlabel} by {', '.join(gkeys)}", "x": x,
                       "y": [metric_key], "series": [k for k in gkeys if k != x],
                       "data": [{**{k: r.get(k) for k in gkeys}, metric_key: r.get(metric_key), "n": r.get("n")}
                                for r in (sorted(data["groups"], key=lambda r: str(r.get("period"))) if p.time_grain else data["groups"])],
                       "evidence_ids": [desc_id], "annotations": [], "point_evidence": {}})

    # ---- inferential analysis
    if analysis == "correlate":
        if tgt is None or not numeric or not _is_num(tgt.type):
            raise ValueError("correlate needs a numeric column and a numeric target")
        xcol, ycol = "__value", tgt.alias
        work = df
        if p.time_grain:
            work = df.groupby("period")[[xcol, ycol]].mean(numeric_only=False).reset_index()
            warnings.append("correlation computed on per-period means (ecological: does not hold per row)")
        res = correlation_test(work[xcol], work[ycol])
        data["correlation"] = res
        per_group = []
        if groups:
            for key, g in work.groupby([gk.alias for gk in groups[:1]], dropna=True):
                r = correlation_test(g[xcol], g[ycol])
                if "insufficient" not in r:
                    per_group.append({groups[0].alias: _jsonable(key[0] if isinstance(key, tuple) else key), **r})
            for r, adj in zip(per_group, bh_adjust([r["spearman_p"] for r in per_group])):
                r["spearman_p_bh"] = adj
            data["correlation_by_group"] = per_group[: p.max_groups]
        cid = ev.computation(f"Correlation of {vlabel} with {tgt.label}",
                             "Pearson r (scipy.stats.pearsonr) and Spearman rho (scipy.stats.spearmanr); 95% CI by "
                             "Fisher z; per-group p-values Benjamini–Hochberg adjusted",
                             {"x": vlabel, "y": tgt.label, "n": res.get("n")}, res)
        findings.append(_corr_finding(vlabel, tgt.label, res, [cid, rec_id]))
        charts.append({"type": "scatter", "title": f"{vlabel} vs {tgt.label}", "x": xcol if xcol != "__value" else vlabel,
                       "y": [tgt.label], "data": [{vlabel: rnd(a), tgt.label: rnd(b)} for a, b in
                                                   work[[xcol, ycol]].dropna().head(2000).itertuples(index=False)],
                       "evidence_ids": [cid], "annotations": [], "point_evidence": {}})
    elif analysis == "compare_groups":
        if numeric:
            gcol = tgt if tgt is not None else (groups[0] if groups else None)
            if gcol is None:
                raise ValueError("compare_groups needs a categorical target or group_by column")
            res = compare_groups_test(df["__value"], df[gcol.alias])
            vname, gname = vlabel, gcol.label
        else:
            if tgt is None or not _is_num(tgt.type):
                raise ValueError("compare_groups needs one numeric and one categorical variable")
            res = compare_groups_test(df[tgt.alias], df["__value"])
            vname, gname = tgt.label, vlabel
        data["comparison"] = res
        cid = ev.computation(f"{vname} across {gname}",
                             "Mann–Whitney U (2 groups; effect = rank-biserial r) or Kruskal–Wallis H (>2 groups; "
                             "effect = epsilon² = (H−k+1)/(n−k)); post-hoc pairwise Mann–Whitney, BH adjusted",
                             {"value": vname, "groups": gname, "n": res.get("n")}, {k: v for k, v in res.items() if k != "posthoc"},
                             preview=res.get("posthoc", [])[:20])
        findings.append(_group_finding(vname, gname, res, [cid, rec_id]))
    elif analysis == "association":
        other = tgt if tgt is not None else (groups[0] if groups else None)
        if other is None:
            raise ValueError("association needs a categorical target or group_by column")
        res = chi_square_test(df["__value"], df[other.alias])
        data["association"] = res
        cid = ev.computation(f"Association of {vlabel} with {other.label}",
                             "chi-square test of independence (scipy.stats.chi2_contingency); Cramér's V = "
                             "sqrt(χ²/(n·(min(r,c)−1))); Fisher's exact test for small 2×2 tables",
                             {"a": vlabel, "b": other.label, "n": res.get("n")}, {k: v for k, v in res.items() if k != "top_cells"},
                             preview=res.get("top_cells", []))
        findings.append(_assoc_finding(vlabel, other.label, res, [cid, rec_id]))

    summary = findings[-1].claim if len(findings) > 1 else findings[0].claim
    status = "ok"
    return ToolResult(tool="statistics_summary", status=status, summary=summary, data=_jsonable(data),
                      evidence=ev.items, findings=findings, warnings=warnings, coverage=coverage, charts=charts)


def _sig(p: float | None, alpha: float = 0.05) -> str:
    if p is None:
        return "not testable"
    return f"statistically significant (p={p:.3g})" if p < alpha else f"not statistically significant (p={p:.3g})"


def _corr_finding(x: str, y: str, r: dict[str, Any], eids: list[str | None]) -> Finding:
    if "insufficient" in r:
        return finding(f"Correlation of {x} with {y} not computable: {r['insufficient']}", FindingStatus.insufficient, eids)
    claim = (f"{x} and {y}: Spearman ρ={r['spearman_rho']} ({r.get('effect_size')} effect), Pearson r={r['pearson_r']}, "
             f"n={r['n']}; {_sig(r['spearman_p'])}")
    return finding(claim, FindingStatus.inferred, eids, CauseBasis.statistical, ASSOCIATION_NOTE)


def _group_finding(v: str, g: str, r: dict[str, Any], eids: list[str | None]) -> Finding:
    if "insufficient" in r:
        return finding(f"{v} across {g} not testable: {r['insufficient']}", FindingStatus.insufficient, eids)
    claim = (f"{v} differs across {r['groups']} levels of {g}: {r['test']} {_sig(r['p_value'])}, "
             f"{r['effect_size_name']}={r['effect_size']} ({r.get('effect_label')})"
             if r["p_value"] < 0.05 else
             f"No statistically significant difference of {v} across {r['groups']} levels of {g} ({r['test']}, p={r['p_value']:.3g})")
    return finding(claim, FindingStatus.inferred, eids, CauseBasis.statistical, ASSOCIATION_NOTE)


def _assoc_finding(a: str, b: str, r: dict[str, Any], eids: list[str | None]) -> Finding:
    if "insufficient" in r:
        return finding(f"Association of {a} with {b} not testable: {r['insufficient']}", FindingStatus.insufficient, eids)
    claim = (f"{a} is associated with {b}: {r['test']} {_sig(r['p_value'])}, Cramér's V={r.get('cramers_v')} "
             f"({r.get('effect_label')})" if r["p_value"] < 0.05 else
             f"No statistically significant association of {a} with {b} ({r['test']}, p={r['p_value']:.3g})")
    return finding(claim, FindingStatus.inferred, eids, CauseBasis.statistical, ASSOCIATION_NOTE)


def _event_frame(con: duckdb.DuckDBPyConnection, spec: EventSpec, match_on: str | None,
                 start: datetime | None, end: datetime | None) -> tuple[pd.DataFrame, str, str]:
    plan = _QueryPlan(con, spec.table)
    tref = plan.time_ref(spec.time_column)
    if tref is None or tref.type not in TIME_TYPES:
        raise ValueError(f"{spec.table} has no time column for precedence analysis")
    refs = [tref] + ([plan.ref(match_on)] if match_on else [])
    df, sql, _ = _load_frame(con, plan, refs, spec.filters, start, end, None, spec.time_column)
    df = df.rename(columns={tref.alias: "__t"})
    df["__t"] = pd.to_datetime(df["__t"])
    df = df.dropna(subset=["__t"]).sort_values("__t").reset_index(drop=True)
    key = plan.ref(match_on).alias if match_on else ""
    return df, sql, key


def _precedence(con: duckdb.DuckDBPyConnection, p: StatsParams, as_of: datetime | None, ev: EvidenceBuilder) -> ToolResult:
    if not (p.event_a and p.event_b):
        raise ValueError("precedence needs event_a and event_b")
    start, end, wlabel = _window(p, as_of)
    da, sql_a, ka = _event_frame(con, p.event_a, p.match_on, start, end)
    db, sql_b, kb = _event_frame(con, p.event_b, p.match_on, start, end)
    window = timedelta(hours=p.window_hours)
    span = None
    if len(da) and len(db):
        lo = start or min(da["__t"].min(), db["__t"].min())
        hi = end or max(da["__t"].max(), db["__t"].max())
        span = (pd.Timestamp(lo).to_pydatetime(), pd.Timestamp(hi).to_pydatetime())
    res = temporal_precedence(da["__t"], db["__t"], window, span=span,
                              a_keys=da[ka] if p.match_on else None, b_keys=db[kb] if p.match_on else None,
                              n_permutations=p.n_permutations, seed=p.seed)
    hit_idx = res.pop("preceded_b_index", [])
    name_a = f"{p.event_a.table}" + (f" {p.event_a.filters}" if p.event_a.filters else "")
    name_b = f"{p.event_b.table}" + (f" {p.event_b.filters}" if p.event_b.filters else "")
    coverage = {"event_a_rows": int(len(da)), "event_b_rows": int(len(db)), "window_hours": p.window_hours,
                "match_on": p.match_on, "time_window": {"start": _jsonable(start), "end": _jsonable(end), "label": wlabel}}
    if "insufficient" in res:
        return ToolResult(tool="statistics_summary", status="insufficient", summary=f"precedence not testable: {res['insufficient']}",
                          data=_jsonable(res), coverage=coverage,
                          findings=[finding(f"Temporal precedence of {name_a} before {name_b} not testable: {res['insufficient']}",
                                            FindingStatus.insufficient)])
    ea = ev.records(p.event_a.table, da, f"A events: {name_a}")
    eb = ev.records(p.event_b.table, db.iloc[hit_idx] if hit_idx else db, f"B events preceded by A within {p.window_hours} h"
                    if hit_idx else f"B events: {name_b}")
    cid = ev.computation(
        f"Temporal precedence: {name_a} within {p.window_hours} h before {name_b}",
        "observed = #B with ≥1 A in [t_B − Δt, t_B)" + (f" and same {p.match_on}" if p.match_on else "") +
        "; null = same statistic after circularly shifting all A times by U(0, span) (per key); "
        "lift = observed / mean(null); p = (1 + #null ≥ observed)/(1 + n_perm)",
        {"event_a": p.event_a.model_dump(), "event_b": p.event_b.model_dump(), "window_hours": p.window_hours,
         "match_on": p.match_on, "seed": p.seed}, res, sql=f"{sql_a};\n{sql_b}")
    sig = res["p_value"] is not None and res["p_value"] < 0.05 and (res.get("lift") or 0) > 1
    claim = (f"{res['b_preceded']} of {res['b_considered']} {name_b} events ({_pct(res['share_preceded'])}) were preceded by "
             f"{name_a} within {p.window_hours:g} h vs {res['expected_by_chance']} expected by chance "
             f"(lift {res['lift']}, permutation p={res['p_value']})")
    claim += "; temporal precedence above chance" if sig else "; not distinguishable from chance"
    f = finding(claim, FindingStatus.inferred, [cid, ea, eb], CauseBasis.temporal,
                "Temporal precedence is not proof of causation. " + ASSOCIATION_NOTE)
    return ToolResult(tool="statistics_summary", status="ok", summary=claim, data=_jsonable({"analysis": "precedence", **res}),
                      evidence=ev.items, findings=[f], coverage=coverage)


def _pct(v: float | None) -> str:
    return "n/a" if v is None else f"{100 * v:.1f}%"


@tool("statistics_summary",
      "Descriptive statistics of a canonical column by group / time bucket, and association tests: correlation "
      "(Pearson/Spearman), group comparison (Mann-Whitney/Kruskal-Wallis), chi-square for categorical pairs (BH "
      "adjustment for many tests) and temporal precedence of event A before event B (permutation test). "
      "Results are associations, never causal claims.",
      StatsParams, category="analytics")
def statistics_summary_tool(ctx: Any, params: StatsParams) -> ToolResult:
    return statistics_summary(ctx, params)
