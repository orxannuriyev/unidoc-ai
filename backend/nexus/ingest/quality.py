"""Data-quality checks and a transparent per-source quality score.

Issues go to ``meta.quality_issues(source_id, sheet, row, column, issue_type, detail, severity)``
where ``row`` is the physical row in the original file/sheet (NULL for column-level summaries).

Checks
* missing values (column summaries; row-level for identifiers / primary keys)
* exact duplicate rows within a source table
* key-based duplicates of canonical primary keys (across sources too) — conflicting
  duplicates (same key, different content) are ``high`` severity
* invalid ranges: negative quantities/durations/costs, end < start, timestamps in the future
* outliers: robust z-score ``0.6745·(x − median)/MAD`` with ``|z| > 3.5`` (Iglewicz & Hoaglin),
  grouped per entity for measurements (e.g. per sensor)
* unparseable values, unrecognized categories, unresolved / ambiguous references,
  summary rows, timezone / date-order assumptions

Quality score (0–100, stored in ``meta.source_tables`` and the build report)::

    score = 100 · (0.35·completeness + 0.30·validity + 0.20·uniqueness + 0.15·consistency)
    completeness = 1 − missing cells / cells                     (mapped columns; all columns if none mapped)
    validity     = 1 − cells with a validity issue / checked cells (parse failures, ranges, unknown categories)
    uniqueness   = 1 − duplicate rows / rows                     (exact + key-based)
    consistency  = resolved references / reference values       (1.0 when there are no references)
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import numpy as np
import pandas as pd

from .canonical import CanonicalTable
from .normalize import format_text, is_missing

ROBUST_Z = 3.5
MAX_ROW_ISSUES_PER_KIND = 500         # per (source, sheet, column, issue_type); a summary row records the total
FUTURE_TOLERANCE = pd.Timedelta(days=1)

#: validity issue types (count against the validity component)
VALIDITY_TYPES = {"unparseable_value", "negative_value", "end_before_start", "future_timestamp",
                  "unrecognized_category", "unit_unknown", "sentinel_value"}

# start/end pairs checked for ordering, discovered generically from column names
_PAIR_SUFFIXES = [("start_ts", "end_ts"), ("created_ts", "completed_ts"), ("started_ts", "completed_ts"),
                  ("created_ts", "started_ts"), ("order_date", "ship_date")]


@dataclass(frozen=True)
class QualityIssue:
    source_id: str
    sheet: str
    row: int | None
    column: str | None
    issue_type: str
    detail: str
    severity: str = "low"        # info | low | medium | high

    def to_row(self) -> dict[str, Any]:
        return {"source_id": self.source_id, "sheet": self.sheet, "row": self.row, "column": self.column,
                "issue_type": self.issue_type, "detail": self.detail, "severity": self.severity}


@dataclass
class IssueCollector:
    """Collects issues with per-kind caps (the cap is reported, never silently applied)."""

    issues: list[QualityIssue] = field(default_factory=list)
    counts: Counter = field(default_factory=Counter)

    def add(self, issue: QualityIssue) -> None:
        key = (issue.source_id, issue.sheet, issue.column, issue.issue_type)
        self.counts[key] += 1
        if issue.row is None or self.counts[key] <= MAX_ROW_ISSUES_PER_KIND:
            self.issues.append(issue)

    def finalize(self) -> list[QualityIssue]:
        for (sid, sheet, col, itype), n in sorted(self.counts.items(), key=lambda kv: tuple(str(x) for x in kv[0])):
            if n > MAX_ROW_ISSUES_PER_KIND:
                self.issues.append(QualityIssue(sid, sheet, None, col, itype,
                                                f"{n} rows affected; first {MAX_ROW_ISSUES_PER_KIND} listed individually",
                                                "info"))
        return self.issues

    def by_source(self) -> dict[tuple[str, str], Counter]:
        out: dict[tuple[str, str], Counter] = defaultdict(Counter)
        for (sid, sheet, _col, itype), n in self.counts.items():
            out[(sid, sheet)][itype] += n
        return out


# =============================================================================
# source-level checks
# =============================================================================
def missing_value_issues(source_id: str, sheet: str, profiles: dict[str, Any]) -> list[QualityIssue]:
    out = []
    for col, p in profiles.items():
        if p.null_count and p.n:
            sev = "medium" if p.null_pct >= 50 else ("low" if p.null_pct >= 5 else "info")
            out.append(QualityIssue(source_id, sheet, None, col, "missing_values",
                                    f"{p.null_count} of {p.n} values missing ({p.null_pct:.1f}%)", sev))
    return out


def exact_duplicate_rows(rows: list[list[Any]], row_numbers: list[int]) -> dict[int, int]:
    """Map duplicate row number -> row number of its first occurrence (all cells equal)."""
    first: dict[tuple, int] = {}
    dups: dict[int, int] = {}
    for r, n in zip(rows, row_numbers):
        key: tuple = tuple(r)
        try:
            hash(key)
        except TypeError:
            key = tuple(format_text(v) for v in r)
        if key in first:
            dups[n] = first[key]
        else:
            first[key] = n
    return dups


# =============================================================================
# canonical-frame checks
# =============================================================================
_NON_NEGATIVE_UNITS = {"units", "min", "h", "currency", "currency/unit", "currency/day", "units/h"}


def non_negative_columns(t: CanonicalTable) -> list[str]:
    cols = []
    for c in t.columns.values():
        if c.type in ("float", "int") and (c.unit in _NON_NEGATIVE_UNITS or c.name.endswith(("_qty", "_min", "_hours", "_cost"))
                                           or c.name in ("qty", "count", "labor_hours", "parts_cost")):
            cols.append(c.name)
    return cols


def ordered_pairs(t: CanonicalTable) -> list[tuple[str, str]]:
    return [(a, b) for a, b in _PAIR_SUFFIXES if a in t.columns and b in t.columns]


def robust_z(values: np.ndarray) -> np.ndarray:
    """Modified z-score (Iglewicz & Hoaglin). Returns zeros when MAD == 0."""
    med = np.nanmedian(values)
    mad = np.nanmedian(np.abs(values - med))
    if not np.isfinite(mad) or mad == 0:
        return np.zeros_like(values, dtype=float)
    return 0.6745 * (values - med) / mad


def check_canonical_frame(t: CanonicalTable, df: pd.DataFrame, *, as_of: datetime, collector: IssueCollector,
                          group_col_for_outliers: str | None = None) -> Counter:
    """Range / ordering / future / outlier checks on a normalized canonical frame.

    ``df`` must contain lineage columns ``_source_id, _source_sheet, _source_row``.
    Returns per-row validity-issue counts keyed by ``(_source_id, _source_sheet)``.
    """
    bad_cells: Counter = Counter()
    if df.empty:
        return bad_cells
    sid = df["_source_id"].to_numpy()
    sh = df["_source_sheet"].to_numpy()
    rown = df["_source_row"].to_numpy()

    def emit(mask: np.ndarray, column: str, itype: str, detail_fn: Any, severity: str) -> None:
        for i in np.flatnonzero(mask):
            collector.add(QualityIssue(str(sid[i]), str(sh[i]), int(rown[i]), column, itype, detail_fn(i), severity))
            bad_cells[(str(sid[i]), str(sh[i]))] += 1

    for c in non_negative_columns(t):
        if c in df:
            v = pd.to_numeric(df[c], errors="coerce").to_numpy(dtype=float)
            mask = np.nan_to_num(v, nan=0.0) < 0
            emit(mask, c, "negative_value", lambda i, v=v, c=c: f"{c} = {v[i]:g} (must be >= 0)", "medium")
    for a, b in ordered_pairs(t):
        if a in df and b in df:
            sa = pd.to_datetime(df[a], errors="coerce")
            sb = pd.to_datetime(df[b], errors="coerce")
            mask = (sb < sa).fillna(False).to_numpy()
            emit(mask, b, "end_before_start",
                 lambda i, sa=sa, sb=sb, a=a, b=b: f"{b} {sb.iloc[i]} is before {a} {sa.iloc[i]}", "medium")
    limit = pd.Timestamp(as_of) + FUTURE_TOLERANCE
    for c in t.columns.values():
        if c.type in ("ts", "date") and c.name in df and c.name not in ("due_date",):
            s = pd.to_datetime(df[c.name], errors="coerce")
            mask = (s > limit).fillna(False).to_numpy()
            emit(mask, c.name, "future_timestamp",
                 lambda i, s=s, c=c: f"{c.name} {s.iloc[i]} is after the as-of time {as_of:%Y-%m-%d %H:%M}", "low")
    # outliers (robust z) on continuous measures
    for c in t.columns.values():
        if c.type != "float" or c.name not in df or c.name in ("normal_min", "normal_max"):
            continue
        v = pd.to_numeric(df[c.name], errors="coerce").to_numpy(dtype=float)
        if np.isfinite(v).sum() < 20:
            continue
        z = np.zeros_like(v)
        if group_col_for_outliers and group_col_for_outliers in df:
            keys = np.array([str(x) for x in df[group_col_for_outliers].tolist()], dtype=object)
            for k in sorted(set(keys.tolist())):
                m = keys == k
                if np.isfinite(v[m]).sum() >= 20:
                    z[m] = robust_z(v[m])
        else:
            z = robust_z(v)
        mask = np.abs(np.nan_to_num(z)) > ROBUST_Z
        for i in np.flatnonzero(mask):
            collector.add(QualityIssue(str(sid[i]), str(sh[i]), int(rown[i]), c.name, "outlier",
                                       f"{c.name} = {v[i]:g} (robust z = {z[i]:.1f})", "info"))
    return bad_cells


# =============================================================================
# sentinel values
# =============================================================================
#: magnitudes historians/ERPs commonly use as "no value" placeholders
SENTINEL_MAGNITUDES = (9999.0, 99999.0, 999999.0, 9999.9, 99999.9, 1e9)


def null_sentinels(t: CanonicalTable, df: pd.DataFrame, collector: IssueCollector,
                   group_col: str | None = None) -> int:
    """Set placeholder values (e.g. 9999) to NULL when they are also robust outliers of their column/group.

    Both conditions must hold, so a genuine 9999 in a column where such values are normal is
    kept. Every nulled cell is reported as ``sentinel_value``; the original stays in ``raw.*``.
    """
    if df.empty:
        return 0
    n = 0
    groups = (np.array([str(x) for x in df[group_col].tolist()], dtype=object)
              if group_col and group_col in df.columns else None)
    for c in t.columns.values():
        if c.type != "float" or c.name not in df.columns:
            continue
        pre_col = f"__pre__{c.name}"          # values before unit conversion, when the normalizer kept them
        src = df[pre_col] if pre_col in df.columns else df[c.name]
        v = pd.to_numeric(src, errors="coerce").to_numpy(dtype=float)
        cand = np.isin(np.abs(v), SENTINEL_MAGNITUDES)
        if not cand.any():
            continue
        z = np.zeros_like(v)
        if groups is not None:
            for k in sorted(set(groups[cand].tolist())):
                m = groups == k
                z[m] = _z_against(v[m], cand[m])
        else:
            z = _z_against(v, cand)
        mask = cand & (np.abs(z) > ROBUST_Z)
        if not mask.any():
            continue
        vals = df[c.name].tolist()
        sid, sh, rown = df["_source_id"].tolist(), df["_source_sheet"].tolist(), df["_source_row"].tolist()
        for i in np.flatnonzero(mask):
            collector.add(QualityIssue(str(sid[i]), str(sh[i]), int(rown[i]), c.name, "sentinel_value",
                                       f"{c.name} = {v[i]:g} looks like a 'no value' placeholder (far outside the "
                                       "distribution); set to NULL, original kept in raw", "medium"))
            vals[i] = None
            n += 1
        df[c.name] = vals
    return n


def _z_against(v: np.ndarray, cand: np.ndarray) -> np.ndarray:
    """Robust z of every value against the distribution of the non-candidate values."""
    base = v[~cand & np.isfinite(v)]
    if base.size < 5:
        return np.zeros_like(v)
    med = np.median(base)
    mad = np.median(np.abs(base - med))
    if mad == 0:
        mad = np.mean(np.abs(base - med)) or 1e-9
    return 0.6745 * (v - med) / mad


# =============================================================================
# score
# =============================================================================
QUALITY_WEIGHTS = {"completeness": 0.35, "validity": 0.30, "uniqueness": 0.20, "consistency": 0.15}
QUALITY_FORMULA = ("score = 100*(0.35*completeness + 0.30*validity + 0.20*uniqueness + 0.15*consistency); "
                   "completeness = 1 - missing/cells (mapped columns); validity = 1 - invalid cells/checked cells; "
                   "uniqueness = 1 - duplicate rows/rows; consistency = resolved references/reference values")


def quality_score(*, cells: int, missing: int, checked_cells: int, invalid_cells: int, rows: int, duplicate_rows: int,
                  ref_values: int, ref_resolved: int) -> dict[str, float]:
    comp = 1.0 - missing / cells if cells else 1.0
    val = 1.0 - min(invalid_cells, checked_cells) / checked_cells if checked_cells else 1.0
    uniq = 1.0 - min(duplicate_rows, rows) / rows if rows else 1.0
    cons = ref_resolved / ref_values if ref_values else 1.0
    score = 100.0 * sum(QUALITY_WEIGHTS[k] * v for k, v in
                        {"completeness": comp, "validity": val, "uniqueness": uniq, "consistency": cons}.items())
    return {"completeness": round(comp, 4), "validity": round(val, 4), "uniqueness": round(uniq, 4),
            "consistency": round(cons, 4), "score": round(score, 1)}


def is_blank(v: Any) -> bool:
    return is_missing(v)
