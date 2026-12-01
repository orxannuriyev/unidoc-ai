"""Anomaly detection on sensor readings and KPI time series (deterministic, evidence-linked).

Tool ``anomaly_detect``. Methods (all thresholds are parameters and are reported):

* ``robust_z`` — point anomalies: z = (x − median_B) / σ_B with σ_B = 1.4826·MAD of the
  **baseline window B, which never overlaps the evaluated window W** (default B = the 30 days
  before W). |z| > 3.5 (Iglewicz & Hoaglin) flags a point; consecutive flagged points form one
  episode.
* ``limit`` — readings outside the sensor's documented ``normal_min`` / ``normal_max``.
* ``drift`` — trailing rolling median (default 24 h) expressed in baseline robust σ units;
  |drift_z| ≥ 2 marks a sustained level shift / drift (a slow ramp that single-point z misses).
* ``change_point`` — exact PELT, l2 cost (numpy implementation of the same optimisation as
  ``ruptures.Pelt(model="l2")``, verified equal in the tests, ~100× faster) with a BIC-type penalty
  pen = 2·σ̂²·ln(n), σ̂ = 1.4826·MAD(first differences)/√2; change points whose level shift is
  < ``drift_threshold`` baseline σ are dropped. Each change point reports the mean level before / after.
  Penalty sensitivity (×0.5, ×2) is reported.
* ``isolation_forest`` — multivariate, per equipment (≥ 2 sensors aligned in time), trained on
  the baseline only; reports anomaly **scores and ranks** relative to the baseline score
  distribution (never probabilities).
* ``gaps`` — missing readings: gaps > 2.5 × the median sampling interval, completeness.
* ``unit_sanity`` — declared unit vs the canonical unit of the measure, physically implausible
  values (generic engineering bounds per measure), scale mismatch vs the normal range.
* **precursor** (when an ``event_id`` / ``event_ts`` is given): W = the ``lookback_days`` before
  the event, B = the ``baseline_days`` before W; reports, per sensor of the event's equipment,
  the first sustained robust-z exceedance, the first normal-limit exceedance, the drift onset
  and the first upward/downward change point, each with the lead time before the event.
  Readings taken while the equipment (or its whole line) was recorded as down are excluded by
  default in precursor mode (stopped-machine values are not degradation signals); scans annotate
  such overlaps instead. Temporal precedence only — never presented as proof of causation.

KPI series (``metric``): daily KPI values from the KPI engine (UTC days) are tested with the
same robust z (baseline days vs evaluated days) and change-point detection.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Any, Literal, Sequence

import duckdb
import numpy as np
import pandas as pd
from pydantic import BaseModel, Field, field_validator, model_validator

from nexus.core.evidence import CauseBasis, Finding, FindingStatus, ToolResult
from nexus.core.tooling import tool

from .stats import (
    LINEAGE,
    DataAccess,
    EvidenceBuilder,
    _jsonable,
    finding,
    guarded,
    not_dup,
    qident,
    resolve_access,
    rnd,
    robust_location_scale,
    schema,
    table_columns,
)

__all__ = ["AnomalyParams", "anomaly_detect", "robust_z_scores", "detect_change_points", "find_gaps",
           "PHYSICAL_BOUNDS", "CANONICAL_UNITS"]

Method = Literal["robust_z", "limit", "drift", "change_point", "isolation_forest", "gaps", "unit_sanity"]
ALL_METHODS: tuple[str, ...] = ("robust_z", "limit", "drift", "change_point", "isolation_forest", "gaps", "unit_sanity")

#: generic engineering plausibility bounds per canonical measure (canonical units) — documented assumption
PHYSICAL_BOUNDS: dict[str, tuple[float, float]] = {
    "temperature": (-80.0, 1600.0), "vibration": (0.0, 100.0), "pressure": (-1.01325, 1000.0),
    "current": (0.0, 10000.0), "speed": (0.0, 100000.0), "flow": (0.0, 1.0e6), "humidity": (0.0, 100.0),
}
CANONICAL_UNITS: dict[str, str] = {"temperature": "degC", "vibration": "mm/s", "pressure": "bar", "current": "A",
                                   "speed": "rpm", "flow": "m3/h", "humidity": "%"}
MAX_CHART_POINTS = 1200
MAX_CHARTS = 6


def _lst(v: Any) -> list[str] | None:
    if v is None or v == "" or v == []:
        return None
    if isinstance(v, (list, tuple, set)):
        return [str(x) for x in v if x not in (None, "")] or None
    return [str(v)]


class AnomalyParams(BaseModel):
    """Parameters of the ``anomaly_detect`` tool."""

    target: Literal["auto", "sensor", "kpi"] = Field(default="auto", description="sensor readings or a KPI series")
    sensor_id: list[str] | None = Field(default=None, description="canonical sensor_id(s)")
    equipment: list[str] | None = Field(default=None, description="equipment_id(s): their sensors (or KPI filter)")
    line: list[str] | None = Field(default=None, description="line_id(s)")
    site: list[str] | None = Field(default=None, description="site_id(s)")
    sensor_measure: list[str] | None = Field(default=None, description="sensor measure(s), e.g. vibration, temperature")
    metric: str | None = Field(default=None, description="KPI metric for a KPI time series (target=kpi)")
    product: list[str] | None = Field(default=None, description="product_id(s) (KPI filter)")
    start: datetime | None = Field(default=None, description="evaluated window start (UTC)")
    end: datetime | None = Field(default=None, description="evaluated window end, exclusive (UTC)")
    time_expression: str | None = Field(default=None, description="EN/AZ expression for the evaluated window")
    window_days: float = Field(default=7.0, gt=0, description="evaluated window when no start/end: the last N days")
    baseline_days: float = Field(default=30.0, gt=0, description="baseline = the N days before the evaluated window")
    threshold: float = Field(default=3.5, gt=0, description="robust |z| threshold")
    drift_threshold: float = Field(default=2.0, gt=0, description="rolling-median shift threshold in baseline σ")
    rolling_hours: float = Field(default=24.0, gt=0, description="trailing window of the drift rolling median")
    min_consecutive: int = Field(default=2, ge=1, description="points required for a *sustained* exceedance")
    methods: list[Method] | None = Field(default=None, description="subset of methods (default: all applicable)")
    event_id: str | None = Field(default=None, description="precursor analysis: id of the event (e.g. a failure_id)")
    event_table: str = Field(default="failure", description="table of event_id (failure, downtime_event, ...)")
    event_ts: datetime | None = Field(default=None, description="precursor analysis: event time (with equipment)")
    failure_id: str | None = Field(default=None, description="shortcut: event_id of a failure (event_table='failure')")
    downtime_id: str | None = Field(default=None, description="shortcut: event_id of a downtime (event_table='downtime_event')")
    lookback_days: float = Field(default=7.0, gt=0, description="precursor: days before the event to examine")
    exclude_downtime: bool | None = Field(
        default=None, description="drop readings taken while the equipment (or its whole line) was recorded as down; "
                                  "default: True for precursor analysis, False for scans (overlaps are annotated instead)")
    max_sensors: int = Field(default=40, ge=1, le=500)
    max_anomalies: int = Field(default=60, ge=1, le=1000)

    @field_validator("sensor_id", "equipment", "line", "site", "sensor_measure", "product", mode="before")
    @classmethod
    def _lists(cls, v: Any) -> list[str] | None:
        return _lst(v)

    @model_validator(mode="after")
    def _event_shortcuts(self) -> "AnomalyParams":
        if not self.event_id and self.failure_id:
            self.event_id, self.event_table = self.failure_id, "failure"
        elif not self.event_id and self.downtime_id:
            self.event_id, self.event_table = self.downtime_id, "downtime_event"
        return self


# =========================================================================== numeric primitives


def robust_z_scores(values: Sequence[float] | np.ndarray, baseline: Sequence[float] | np.ndarray
                    ) -> tuple[np.ndarray, float | None, float | None, str]:
    """z = (x − median(baseline)) / robust σ(baseline). NaN z when the baseline is degenerate."""
    med, scale, how = robust_location_scale(baseline)
    x = np.asarray(values, dtype=float)
    if med is None or scale is None:
        return np.full(x.shape, np.nan), med, scale, how
    return (x - med) / scale, med, scale, how


def _runs(mask: np.ndarray, merge_gap: int = 0) -> list[tuple[int, int]]:
    """Index ranges [i0, i1] of True runs; runs separated by ≤ merge_gap False points are merged."""
    idx = np.flatnonzero(mask)
    if idx.size == 0:
        return []
    runs = []
    s = p = int(idx[0])
    for i in idx[1:]:
        i = int(i)
        if i - p <= merge_gap + 1:
            p = i
            continue
        runs.append((s, p))
        s = p = i
    runs.append((s, p))
    return runs


def _first_sustained(mask: np.ndarray, k: int) -> int | None:
    """Index of the first point of the first run of ≥ k consecutive True values."""
    n = 0
    for i, m in enumerate(mask):
        n = n + 1 if m else 0
        if n >= k:
            return i - k + 1
    return None


def _persistent_onset(mask: np.ndarray, k: int, merge_gap: int = 1) -> int | None:
    """Start index of the LAST flagged run if it lasts until the end of the window (a deviation still
    present at the last reading) and has ≥ k flagged points; transient excursions return None."""
    runs = _runs(mask, merge_gap)
    if not runs:
        return None
    i0, i1 = runs[-1]
    if i1 < len(mask) - 1 - merge_gap or int(mask[i0:i1 + 1].sum()) < k:
        return None
    return i0


def pelt_l2(x: np.ndarray, pen: float, min_size: int = 2) -> list[int]:
    """Exact PELT (Killick et al. 2012) for the l2 (mean-shift) cost, vectorised with cumulative sums.

    Same optimisation problem as ``ruptures.Pelt(model="l2", jump=1)``, ~100× faster in pure numpy.
    Returns the change-point indices (start index of each new segment), without the final ``n``.
    """
    x = np.asarray(x, dtype=float)
    n = x.size
    if n < 2 * min_size:
        return []
    c1 = np.concatenate([[0.0], np.cumsum(x)])
    c2 = np.concatenate([[0.0], np.cumsum(x * x)])

    def cost(s: np.ndarray, t: int) -> np.ndarray:
        m = t - s
        sm = c1[t] - c1[s]
        return (c2[t] - c2[s]) - sm * sm / m

    F = np.full(n + 1, np.inf)
    F[0] = -pen
    last = np.zeros(n + 1, dtype=int)
    R = np.array([0], dtype=int)
    for t in range(min_size, n + 1):
        adm = R[t - R >= min_size]
        if adm.size:
            vals = F[adm] + cost(adm, t)
            k = int(np.argmin(vals))
            F[t] = vals[k] + pen
            last[t] = adm[k]
            keep_adm = adm[vals <= F[t]]          # pruning (K = 0 for the l2 cost)
        else:
            keep_adm = adm
        pending = R[t - R < min_size]
        R = np.concatenate([keep_adm, pending, [t]]) if np.isfinite(F[t]) else np.concatenate([keep_adm, pending])
    cps = []
    t = n
    while t > 0:
        s = int(last[t])
        if s > 0:
            cps.append(s)
        t = s
    return sorted(cps)


def detect_change_points(values: Sequence[float] | np.ndarray, *, min_size: int = 5, penalty_scale: float = 1.0,
                         max_points: int = 5000) -> dict[str, Any]:
    """PELT (l2 cost) with a BIC-type penalty 2·σ̂²·ln(n); σ̂ from first differences (robust to level shifts).

    Returns ``{"indices": [...], "penalty": ..., "sigma": ..., "block": b, "sensitivity": {...}}``;
    indices refer to the ORIGINAL series (block-averaged when longer than ``max_points``).
    """
    x = np.asarray(values, dtype=float)
    x = x[np.isfinite(x)]
    n0 = x.size
    out: dict[str, Any] = {"indices": [], "n": n0}
    if n0 < 2 * min_size + 1:
        out["insufficient"] = f"need ≥ {2 * min_size + 1} points"
        return out
    block = int(math.ceil(n0 / max_points)) if n0 > max_points else 1
    if block > 1:
        m = (n0 // block) * block
        xs = x[:m].reshape(-1, block).mean(axis=1)
    else:
        xs = x
    d = np.diff(xs)
    sigma = 1.4826 * float(np.median(np.abs(d - np.median(d)))) / math.sqrt(2) if d.size else 0.0
    if not sigma > 0:
        sigma = float(np.std(xs)) or 0.0
    if not sigma > 0:
        out["insufficient"] = "constant series"
        return out
    n = xs.size
    pen = 2.0 * sigma ** 2 * math.log(n) * penalty_scale
    ms = max(2, min_size // block if block > 1 else min_size)
    bk = pelt_l2(xs, pen, ms)
    sens = {f"x{f:g}": len(pelt_l2(xs, pen * f, ms)) for f in (0.5, 2.0)}
    idx = [int(b * block) for b in bk]
    out.update(indices=idx, penalty=pen, sigma=sigma, block=block, min_size=ms * block,
               sensitivity={"x1": len(idx), **sens},
               penalty_rule="PELT l2, BIC-type penalty 2·σ̂²·ln(n), σ̂ = 1.4826·MAD(diff)/√2"
                            + (f" (block mean of {block})" if block > 1 else ""))
    return out


def find_gaps(ts: Sequence[Any], window: tuple[datetime, datetime] | None = None, factor: float = 2.5,
              interval: float | None = None) -> dict[str, Any]:
    """Gaps longer than ``factor`` × the median sampling interval (seconds) inside ``window``."""
    t = pd.to_datetime(pd.Series(list(ts))).dropna().sort_values().reset_index(drop=True)
    out: dict[str, Any] = {"gaps": []}
    if len(t) < 3:
        out["insufficient"] = "fewer than 3 readings"
        return out
    diffs = t.diff().dt.total_seconds().to_numpy()[1:]
    step = interval or (float(np.median(diffs[diffs > 0])) if (diffs > 0).any() else None)
    if not step:
        out["insufficient"] = "no sampling interval"
        return out
    out["interval_s"] = step
    lim = factor * step
    w0, w1 = (pd.Timestamp(window[0]), pd.Timestamp(window[1])) if window else (t.iloc[0], t.iloc[-1])
    inside = t[(t >= w0) & (t < w1)]
    # gap boundaries inside the window (window edges count only if a neighbour exists beyond them)
    before = t[t < w0]
    after = t[t >= w1]
    seq = ([before.iloc[-1]] if len(before) else []) + list(inside) + ([after.iloc[0]] if len(after) else [])
    for a, b in zip(seq[:-1], seq[1:]):
        dur = (b - a).total_seconds()
        if dur > lim:
            lo, hi = max(a, w0), min(b, w1)
            if hi <= lo:
                continue
            out["gaps"].append({"start": a.isoformat(), "end": b.isoformat(), "hours": rnd(dur / 3600, 2),
                                "missing_points_est": max(0, int(round(dur / step)) - 1)})
    if not len(before) and len(inside) and (inside.iloc[0] - w0).total_seconds() > lim:
        out["leading_gap_hours"] = rnd((inside.iloc[0] - w0).total_seconds() / 3600, 2)
    expected = (w1 - w0).total_seconds() / step
    out["expected_points"] = int(round(expected))
    out["observed_points"] = int(len(inside))
    out["completeness"] = rnd(min(1.0, len(inside) / expected), 4) if expected > 0 else None
    return out


# =========================================================================== main entry


class _LazyEvidence:
    """Defers evidence creation until the anomalies to return are known (avoids hundreds of unused refs).

    ``records`` / ``computation`` / ``absorb`` return placeholder tokens ``@n``; :meth:`finalize`
    materialises only the tokens referenced by the returned structures (in creation order, so ids
    stay deterministic) and rewrites every token to its final ``E#`` id.
    """

    def __init__(self, tool_name: str, version: str | None):
        self.real = EvidenceBuilder(tool_name, version)
        self._pending: list[tuple[str, str, tuple, dict]] = []

    def _push(self, kind: str, a: tuple, kw: dict) -> str:
        tok = f"@{len(self._pending) + 1}"
        self._pending.append((tok, kind, a, kw))
        return tok

    def records(self, table: str, rows: Any, title: str, **kw: Any) -> str | None:
        if rows is None or len(rows) == 0:
            return None
        return self._push("records", (table, rows, title), kw)

    def computation(self, *a: Any, **kw: Any) -> str:
        return self._push("computation", a, kw)

    def absorb(self, other: Sequence[Any]) -> dict[str, str]:
        return {ev.id: self._push("absorb", (ev,), {}) for ev in other}

    @property
    def items(self) -> list[Any]:
        return self.real.items

    def finalize(self, *structures: Any) -> Any:
        used: set[str] = set()
        _collect_tokens(structures, used)
        mapping: dict[str, str] = {}
        for tok, kind, a, kw in self._pending:
            if tok not in used:
                continue
            if kind == "records":
                eid = self.real.records(*a, **kw)
            elif kind == "computation":
                eid = self.real.computation(*a, **kw)
            else:
                eid = self.real.absorb([a[0]])[a[0].id]
            if eid:
                mapping[tok] = eid
        return _remap(structures, mapping)


def _collect_tokens(obj: Any, out: set[str]) -> None:
    if isinstance(obj, str):
        if obj.startswith("@"):
            out.add(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            _collect_tokens(v, out)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _collect_tokens(v, out)
    elif isinstance(obj, Finding):
        out.update(e for e in obj.evidence_ids if e.startswith("@"))


def _remap(obj: Any, m: dict[str, str]) -> Any:
    if isinstance(obj, str):
        return m.get(obj) if obj.startswith("@") else obj
    if isinstance(obj, dict):
        return {k: _remap(v, m) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_remap(v, m) for v in obj if not (isinstance(v, str) and v.startswith("@") and v not in m)]
    if isinstance(obj, tuple):
        return tuple(_remap(v, m) for v in obj)
    if isinstance(obj, Finding):
        return obj.model_copy(update={"evidence_ids": [m.get(e, e) for e in obj.evidence_ids
                                                       if not (e.startswith("@") and e not in m)]})
    return obj


class _Run:
    """Mutable state of one anomaly_detect invocation."""

    def __init__(self, p: AnomalyParams, acc: DataAccess):
        self.p = p
        self.acc = acc
        self.ev = _LazyEvidence("anomaly_detect", acc.version)
        self.anomalies: list[dict[str, Any]] = []
        self.findings: list[Finding] = []
        self.warnings: list[str] = []
        self.charts: list[dict[str, Any]] = []
        self.sensor_summaries: list[dict[str, Any]] = []
        self.chart_ctx: dict[str, tuple] = {}
        self.methods = set(p.methods or ALL_METHODS)


@guarded("anomaly_detect")
def anomaly_detect(ctx: Any, params: AnomalyParams | dict[str, Any]) -> ToolResult:
    """Callable directly (API) and as the ``anomaly_detect`` tool."""
    p = params if isinstance(params, AnomalyParams) else AnomalyParams.model_validate(params)
    acc = resolve_access(ctx)
    run = _Run(p, acc)
    try:
        with acc.connect() as con:
            as_of, as_of_src = acc.as_of(con)
            target = p.target
            if target == "auto":
                target = "kpi" if p.metric and not (p.sensor_id or p.sensor_measure or p.event_id or p.event_ts) else "sensor"
            if target == "kpi":
                return _kpi_anomalies(con, run, as_of)
            return _sensor_anomalies(con, run, as_of, as_of_src)
    except (ValueError, LookupError) as e:
        return ToolResult(tool="anomaly_detect", status="error", summary=str(e))


# --------------------------------------------------------------------------- windows / event


def _resolve_event(con: duckdb.DuckDBPyConnection, p: AnomalyParams) -> dict[str, Any] | None:
    if not p.event_id and not p.event_ts:
        return None
    if p.event_id:
        sch = schema()
        t = sch.tables.get(p.event_table)
        if t is None or not t.time_column:
            raise ValueError(f"event_table '{p.event_table}' is not a canonical table with a time column")
        cols = table_columns(con, p.event_table)
        id_cols = [c for c in t.primary_key if c in cols]
        id_cols += [c.name for c in t.columns.values() if c.type == "id" and c.name in cols and c.name not in id_cols
                    and not c.references]
        if not id_cols:
            raise ValueError(f"{p.event_table} has no id column")
        conds = " OR ".join(f"CAST({qident(c)} AS VARCHAR) = ?" for c in id_cols)
        sel = [qident(t.time_column)] + ([qident("equipment_id")] if "equipment_id" in cols else [])
        sel += [qident(c) for c in LINEAGE if c in cols]
        rows = con.execute(f"SELECT {', '.join(sel)} FROM main.{qident(p.event_table)} WHERE ({conds}) AND "
                           f"{not_dup(cols)} ORDER BY {qident(t.time_column)}",
                           [p.event_id] * len(id_cols)).df()
        if rows.empty:
            raise LookupError(f"{p.event_table} '{p.event_id}' not found")
        r = rows.iloc[0].to_dict()
        ts = pd.Timestamp(r[t.time_column]).to_pydatetime()
        eq = r.get("equipment_id") or (p.equipment[0] if p.equipment else None)
        return {"table": p.event_table, "id": p.event_id, "ts": ts, "equipment_id": eq, "row": r,
                "time_column": t.time_column}
    if not p.equipment and not p.sensor_id:
        raise ValueError("event_ts needs equipment or sensor_id")
    ts = pd.Timestamp(p.event_ts).to_pydatetime().replace(tzinfo=None)
    return {"table": None, "id": None, "ts": ts, "equipment_id": p.equipment[0] if p.equipment else None, "row": None}


def _windows(p: AnomalyParams, as_of: datetime | None, event: dict[str, Any] | None
             ) -> tuple[datetime, datetime, datetime, str]:
    if event:
        w1 = event["ts"]
        w0 = w1 - timedelta(days=p.lookback_days)
        label = f"{p.lookback_days:g} days before the event"
    else:
        from .stats import _window  # noqa: PLC0415

        s, e, label = _window(p, as_of)
        if s is None and e is None:
            if as_of is None:
                raise ValueError("no data as_of; give start/end")
            e = as_of
            s = as_of - timedelta(days=p.window_days)
            label = f"last {p.window_days:g} days to {as_of:%Y-%m-%d %H:%M}"
        elif s is None:
            s = e - timedelta(days=p.window_days)  # type: ignore[operator]
        elif e is None:
            e = as_of if as_of and as_of > s else s + timedelta(days=p.window_days)
        w0, w1 = s, e
        label = label or f"{w0:%Y-%m-%d %H:%M}..{w1:%Y-%m-%d %H:%M}"
    b0 = w0 - timedelta(days=p.baseline_days)
    return b0, w0, w1, label  # type: ignore[return-value]


# --------------------------------------------------------------------------- sensors


def _select_sensors(con: duckdb.DuckDBPyConnection, p: AnomalyParams, event: dict[str, Any] | None
                    ) -> tuple[pd.DataFrame, list[str]]:
    warnings: list[str] = []
    scols = table_columns(con, "sensor")
    equipment = list(p.equipment or [])
    if event and event.get("equipment_id") and not p.sensor_id:
        equipment = [event["equipment_id"]]
    if scols:
        conds, args = [not_dup(scols, "s")], []
        if p.sensor_id:
            conds.append(f"s.sensor_id IN ({', '.join('?' * len(p.sensor_id))})")
            args += p.sensor_id
        if equipment:
            conds.append(f"s.equipment_id IN ({', '.join('?' * len(equipment))})")
            args += equipment
        if p.sensor_measure:
            conds.append(f"lower(s.measure) IN ({', '.join('?' * len(p.sensor_measure))})")
            args += [m.lower() for m in p.sensor_measure]
        if p.line:
            conds.append(f"s.equipment_id IN (SELECT equipment_id FROM main.equipment WHERE line_id IN ({', '.join('?' * len(p.line))}))")
            args += p.line
        if p.site:
            conds.append("s.equipment_id IN (SELECT e.equipment_id FROM main.equipment e JOIN main.line l ON l.line_id = e.line_id "
                         f"WHERE l.site_id IN ({', '.join('?' * len(p.site))}))")
            args += p.site
        want = ["sensor_id", "equipment_id", "measure", "unit", "normal_min", "normal_max"]
        sel = ", ".join(f"s.{qident(c)}" if c in scols else f"NULL AS {qident(c)}" for c in want)
        lin = ", ".join(f"s.{qident(c)}" for c in LINEAGE if c in scols)
        df = con.execute(f"SELECT {sel}{', ' + lin if lin else ''} FROM main.sensor s WHERE {' AND '.join(conds)} "
                         "ORDER BY s.sensor_id", args).df()
    else:
        df = pd.DataFrame(columns=["sensor_id", "equipment_id", "measure", "unit", "normal_min", "normal_max"])
        warnings.append("no sensor master table: sensor metadata (unit, normal range) unavailable")
    if p.sensor_id:
        missing = [s for s in p.sensor_id if s not in set(df["sensor_id"])]
        if missing:
            df = pd.concat([df, pd.DataFrame({"sensor_id": missing})], ignore_index=True)
            warnings.append(f"sensor(s) without master data: {', '.join(missing)}")
    df = df.drop_duplicates("sensor_id").reset_index(drop=True)
    return df, warnings


def _load_readings(con: duckdb.DuckDBPyConnection, sensor_ids: list[str], t0: datetime, t1: datetime) -> pd.DataFrame:
    rcols = table_columns(con, "sensor_reading")
    if not rcols:
        raise LookupError("table main.sensor_reading is not present in this warehouse")
    lin = ", ".join(f"r.{qident(c)}" for c in LINEAGE if c in rcols)
    df = con.execute(
        f"SELECT r.sensor_id, r.ts, r.value{', ' + lin if lin else ''} FROM main.sensor_reading r "
        f"WHERE r.sensor_id IN ({', '.join('?' * len(sensor_ids))}) AND r.ts >= ? AND r.ts < ? AND {not_dup(rcols, 'r')} "
        "ORDER BY r.sensor_id, r.ts", [*sensor_ids, t0, t1]).df()
    df["ts"] = pd.to_datetime(df["ts"])
    df["value"] = pd.to_numeric(df["value"], errors="coerce")
    return df


def _sensor_anomalies(con: duckdb.DuckDBPyConnection, run: _Run, as_of: datetime | None, as_of_src: str) -> ToolResult:
    p = run.p
    event = _resolve_event(con, p)
    b0, w0, w1, wlabel = _windows(p, as_of, event)
    sensors, w = _select_sensors(con, p, event)
    run.warnings += w
    if sensors.empty:
        msg = "no sensors match the selection" + (f" (event equipment {event.get('equipment_id')})" if event else "")
        return ToolResult(tool="anomaly_detect", status="insufficient", summary=msg, warnings=run.warnings,
                          findings=[finding(msg, FindingStatus.insufficient)])
    if len(sensors) > p.max_sensors:
        run.warnings.append(f"{len(sensors)} sensors selected; only the first {p.max_sensors} analysed")
        sensors = sensors.head(p.max_sensors)
    readings = _load_readings(con, list(sensors["sensor_id"]), b0, w1)
    eqs = sorted({str(e) for e in sensors["equipment_id"].dropna()}) if "equipment_id" in sensors else []
    downtime, line_of = _load_downtime(con, eqs, b0, w1)
    exclude = p.exclude_downtime if p.exclude_downtime is not None else bool(event)
    if exclude:
        run.warnings.append("readings taken during recorded downtime of the equipment (or a line-wide stop) are excluded "
                            "from baseline and window (stopped-machine values)")
    event_ev = None
    if event and event.get("row") is not None:
        event_ev = run.ev.records(event["table"], [event["row"]], f"event {event['table']} {event['id']}")
        event["evidence_id"] = event_ev
    precursors: list[dict[str, Any]] = []
    per_sensor_series: dict[str, pd.DataFrame] = {}
    for srow in sensors.to_dict("records"):
        sid = srow["sensor_id"]
        r = readings[readings["sensor_id"] == sid].reset_index(drop=True)
        if exclude and len(r):
            stopped = _stopped_mask(r["ts"], srow.get("equipment_id"), downtime, line_of)
            r = r[~stopped].reset_index(drop=True)
            srow = {**srow, "_excluded_stopped": int(stopped.sum())}
        per_sensor_series[sid] = r
        pre = _analyse_sensor(run, srow, r, b0, w0, w1, event)
        if pre:
            precursors.append(pre)
    if "isolation_forest" in run.methods:
        _isolation_forest(run, sensors, per_sensor_series, b0, w0, w1)

    # ---- ranking / truncation of anomalies
    sev = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    run.anomalies.sort(key=lambda a: (sev.get(a.get("severity") or "low", 3), -(abs(a.get("score") or 0)), a.get("start_ts") or ""))
    total = len(run.anomalies)
    n_with = len({a.get("sensor_id") for a in run.anomalies if a.get("sensor_id")})
    if total > p.max_anomalies:
        run.warnings.append(f"{total} anomalies found; the {p.max_anomalies} most severe are returned")
        run.anomalies = run.anomalies[: p.max_anomalies]
    for i, a in enumerate(run.anomalies, start=1):
        a["id"] = f"A{i}"
    _downtime_context(run, downtime, line_of)
    _build_sensor_charts(run)

    data: dict[str, Any] = {
        "target": "sensor", "window": {"start": w0.isoformat(), "end": w1.isoformat(), "label": wlabel},
        "baseline": {"start": b0.isoformat(), "end": w0.isoformat()}, "as_of": _jsonable(as_of), "as_of_source": as_of_src,
        "methods": sorted(run.methods), "threshold": p.threshold, "drift_threshold": p.drift_threshold,
        "anomalies": run.anomalies, "anomaly_count": total, "sensors": run.sensor_summaries,
    }
    if event:
        earliest = _earliest_precursor(precursors)
        data["event"] = {"table": event["table"], "id": event["id"], "ts": event["ts"].isoformat(),
                         "equipment_id": event.get("equipment_id"), "evidence_id": event_ev}
        data["precursors"] = precursors
        data["earliest_precursor"] = earliest
        _precursor_findings(run, event, precursors, earliest)
    n_sens = len(sensors)
    if not event:
        if total:
            run.findings.insert(0, finding(
                f"{total} anomalies on {n_with} of {n_sens} sensors in {wlabel} (robust |z| > {p.threshold:g} vs the "
                f"{p.baseline_days:g}-day baseline, limit exceedances, drift, change points, gaps)",
                FindingStatus.verified, sorted({e for a in run.anomalies[:10] for e in a.get("evidence_ids", [])})[:10]))
        else:
            run.findings.insert(0, finding(f"No anomalies on {n_sens} sensors in {wlabel} with the configured methods "
                                           f"(robust |z| > {p.threshold:g}).", FindingStatus.verified,
                                           [s.get("baseline_evidence_id") for s in run.sensor_summaries][:5]))
    coverage = {"sensors_analysed": n_sens, "readings_loaded": int(len(readings)),
                "readings_in_window": int(((readings["ts"] >= w0) & (readings["ts"] < w1)).sum()) if len(readings) else 0,
                "baseline_excludes_window": True, "duplicates_excluded": True}
    summary = run.findings[0].claim if run.findings else f"{total} anomalies"
    status = "ok" if len(readings) else "insufficient"
    if not len(readings):
        summary = f"no sensor readings in {b0:%Y-%m-%d}..{w1:%Y-%m-%d} for the selected sensors"
        run.findings = [finding(summary, FindingStatus.insufficient)]
    data, findings, charts = run.ev.finalize(_jsonable(data), run.findings, run.charts[:MAX_CHARTS])
    return ToolResult(tool="anomaly_detect", status=status, summary=summary, data=data, evidence=run.ev.items,
                      findings=findings, warnings=run.warnings, coverage=coverage, charts=charts)


def _load_downtime(con: duckdb.DuckDBPyConnection, eqs: list[str], t0: datetime, t1: datetime
                   ) -> tuple[pd.DataFrame, dict[str, str]]:
    """Downtime rows of the given equipment or of their lines overlapping [t0, t1) (end = end_ts, else
    start + duration_min) and the equipment -> line mapping."""
    dcols = table_columns(con, "downtime_event")
    ecols = table_columns(con, "equipment")
    empty = pd.DataFrame()
    if not dcols or not eqs or "start_ts" not in dcols:
        return empty, {}
    line_of: dict[str, str] = {}
    if "line_id" in ecols:
        rows = con.execute(f"SELECT equipment_id, line_id FROM main.equipment WHERE equipment_id IN "
                           f"({', '.join('?' * len(eqs))}) AND {not_dup(ecols)}", eqs).fetchall()
        line_of = {str(a): str(b) for a, b in rows if b is not None}
    lines = sorted(set(line_of.values()))
    want = [c for c in ("downtime_id", "equipment_id", "line_id", "start_ts", "end_ts", "duration_min", "category",
                        "reason_code") if c in dcols]
    lin = [c for c in LINEAGE if c in dcols]
    cond = [f"equipment_id IN ({', '.join('?' * len(eqs))})"] if "equipment_id" in dcols else []
    args: list[Any] = list(eqs) if cond else []
    if lines and "line_id" in dcols:
        cond.append(f"line_id IN ({', '.join('?' * len(lines))})")
        args += lines
    if not cond:
        return empty, line_of
    dur = "to_minutes(CAST(coalesce(duration_min, 0) AS BIGINT))" if "duration_min" in dcols else "INTERVAL 0 MINUTE"
    end_expr = f"coalesce(end_ts, start_ts + {dur})" if "end_ts" in dcols else f"start_ts + {dur}"
    dt = con.execute(f"SELECT {', '.join(qident(c) for c in want + lin)}, {end_expr} AS __end FROM main.downtime_event "
                     f"WHERE ({' OR '.join(cond)}) AND {not_dup(dcols)} AND start_ts < ? AND {end_expr} >= ?",
                     [*args, t1, t0]).df()
    if dt.empty:
        return dt, line_of
    dt["start_ts"] = pd.to_datetime(dt["start_ts"])
    dt["__end"] = pd.to_datetime(dt["__end"])
    if "equipment_id" not in dt:
        dt["equipment_id"] = None
    if "line_id" not in dt:
        dt["line_id"] = None
    return dt, line_of


def _stopped_mask(ts: pd.Series, eq: Any, dt: pd.DataFrame, line_of: dict[str, str]) -> np.ndarray:
    """Readings taken while the equipment itself (or its whole line: line-level rows without equipment)
    was recorded as down."""
    mask = np.zeros(len(ts), dtype=bool)
    if dt.empty or eq is None:
        return mask
    own = dt["equipment_id"].astype(str) == str(eq)
    line_wide = dt["equipment_id"].isna() & (dt["line_id"].astype(str) == line_of.get(str(eq), "\0"))
    t = ts.to_numpy()
    for s0, s1 in zip(dt.loc[own | line_wide, "start_ts"].to_numpy(), dt.loc[own | line_wide, "__end"].to_numpy()):
        if s1 > s0:
            mask |= (t >= s0) & (t <= s1)
    return mask


def _downtime_context(run: _Run, dt: pd.DataFrame, line_of: dict[str, str]) -> None:
    """Annotate anomalies that overlap a recorded downtime of the same equipment or of its line
    (readings of a stopped machine are expected to deviate from the running baseline)."""
    if dt.empty or not run.anomalies:
        return
    for a in run.anomalies:
        eq = a.get("equipment_id")
        if not eq or not a.get("start_ts"):
            continue
        a0, a1 = pd.Timestamp(a["start_ts"]), pd.Timestamp(a.get("end_ts") or a["start_ts"])
        same_eq = dt["equipment_id"].astype(str) == str(eq)
        same_line = dt["line_id"].astype(str) == line_of.get(str(eq), "\0")
        hit = dt[(same_eq | same_line) & (dt["start_ts"] <= a1) & (dt["__end"] >= a0)]
        if hit.empty:
            continue
        rid = run.ev.records("downtime_event", hit, f"downtime overlapping anomaly {a.get('id')}",
                             preview_cols=[c for c in ("downtime_id", "equipment_id", "line_id", "start_ts", "category",
                                                       "reason_code") if c in hit])
        a["during_downtime"] = [{"downtime_id": _jsonable(r.get("downtime_id")), "equipment_id": _jsonable(r.get("equipment_id")),
                                 "line_id": _jsonable(r.get("line_id")), "start_ts": _jsonable(r.get("start_ts")),
                                 "end_ts": _jsonable(r.get("__end")), "category": _jsonable(r.get("category")),
                                 "reason_code": _jsonable(r.get("reason_code"))} for r in hit.head(5).to_dict("records")]
        a["context"] = "overlaps recorded downtime of this equipment or its line (stopped-machine readings expected)"
        a["context_evidence_ids"] = [rid] if rid else []


def _severity(z: float) -> str:
    a = abs(z)
    return "critical" if a >= 10 else "high" if a >= 6 else "medium" if a >= 3.5 else "low"


def _rows_for(r: pd.DataFrame, idx: Sequence[int], z: np.ndarray | None = None, cap: int = 50) -> pd.DataFrame:
    sub = r.iloc[list(idx)]
    if len(sub) > cap and z is not None:
        zz = np.abs(z[list(idx)])
        keep = np.argsort(-zz)[:cap]
        sub = sub.iloc[sorted(keep)]
    elif len(sub) > cap:
        sub = sub.iloc[:cap]
    return sub


def _analyse_sensor(run: _Run, s: dict[str, Any], r: pd.DataFrame, b0: datetime, w0: datetime, w1: datetime,
                    event: dict[str, Any] | None) -> dict[str, Any] | None:
    p = run.p
    sid = s["sensor_id"]
    measure = (s.get("measure") or None)
    unit = s.get("unit") or None
    nmin = s.get("normal_min")
    nmax = s.get("normal_max")
    nmin = None if nmin is None or (isinstance(nmin, float) and math.isnan(nmin)) else float(nmin)
    nmax = None if nmax is None or (isinstance(nmax, float) and math.isnan(nmax)) else float(nmax)
    base = r[(r["ts"] >= b0) & (r["ts"] < w0)]
    base_vals = base["value"].dropna().to_numpy(dtype=float)
    win_mask = ((r["ts"] >= w0) & (r["ts"] < w1)).to_numpy()
    win = r[win_mask]
    summ: dict[str, Any] = {"sensor_id": sid, "equipment_id": s.get("equipment_id"), "measure": measure, "unit": unit,
                            "normal_min": nmin, "normal_max": nmax, "baseline_n": int(base_vals.size),
                            "window_n": int(len(win)), "anomalies": 0,
                            "readings_excluded_during_downtime": s.get("_excluded_stopped", 0)}
    run.sensor_summaries.append(summ)
    label = f"{sid}" + (f" ({measure})" if measure else "")
    z_all, med, scale, how = robust_z_scores(r["value"].to_numpy(dtype=float), base_vals)
    summ.update(baseline_median=rnd(med), baseline_robust_sd=rnd(scale), scale_method=how)
    base_id = run.ev.computation(
        f"Baseline of {label}: {b0:%Y-%m-%d %H:%M}..{w0:%Y-%m-%d %H:%M}",
        "median_B = median(values in baseline window B); σ_B = 1.4826·MAD_B (fallback 1.2533·meanAD); "
        "z = (x − median_B)/σ_B; B does not overlap the evaluated window",
        {"sensor_id": sid, "baseline_start": b0, "baseline_end": w0, "n": int(base_vals.size), "normal_min": nmin,
         "normal_max": nmax, "unit": unit},
        {"median": med, "robust_sd": scale, "method": how}, row_count=int(base_vals.size))
    summ["baseline_evidence_id"] = base_id
    if len(win) == 0:
        if "gaps" in run.methods:
            g = find_gaps(r["ts"], (w0, w1))
            _add_gap_anomalies(run, s, g, base_id, r)
        run.warnings.append(f"{sid}: no readings in the evaluated window")
        return _precursor_entry(s, event, None, None, None, None, base_id, run, med, scale, "no readings in window")
    if base_vals.size < 10:
        run.warnings.append(f"{sid}: only {base_vals.size} baseline readings — robust z / drift not computed")
    win_idx = np.flatnonzero(win_mask)
    z = z_all
    chart_marks: list[dict[str, Any]] = []
    anomalies_before = len(run.anomalies)

    persist: dict[str, Any] = {}
    # --- robust z episodes
    first_z_ts = None
    if "robust_z" in run.methods and scale is not None and base_vals.size >= 10:
        flag = np.zeros(len(r), dtype=bool)
        flag[win_idx] = np.abs(z[win_idx]) > p.threshold
        for i0, i1 in _runs(flag, merge_gap=1):
            idx = [i for i in range(i0, i1 + 1) if flag[i]]
            pk = max(idx, key=lambda i: abs(z[i]))
            rows = _rows_for(r, idx, z)
            rid = run.ev.records("sensor_reading", rows, f"{label} readings with |robust z| > {p.threshold:g}",
                                 total=len(idx), preview_cols=["ts", "value"])
            a = _anomaly(sid, s, "robust_z", r, idx, pk, float(z[pk]), med, scale, [rid, base_id],
                         f"{len(idx)} reading(s) with |z| > {p.threshold:g}; peak z={z[pk]:.1f}")
            run.anomalies.append(a)
            chart_marks.append({"kind": "anomaly", "x": a["peak_ts"], "y": a["peak_value"], "label": f"z={z[pk]:.1f}",
                                "evidence_ids": [rid], "_a": a})
        wf = flag[win_idx]
        k = _first_sustained(wf, p.min_consecutive)
        if k is not None:
            first_z_ts = r["ts"].iloc[win_idx[k]]
        k = _persistent_onset(wf, p.min_consecutive, 1)
        if k is not None:
            persist["robust"] = r["ts"].iloc[win_idx[k]]
            persist["direction"] = "up" if float(np.median(z[win_idx[k:]])) > 0 else "down"
    # --- documented normal limits
    first_limit_ts = None
    if "limit" in run.methods and (nmin is not None or nmax is not None):
        v = r["value"].to_numpy(dtype=float)
        over = np.zeros(len(r), dtype=bool)
        if nmax is not None:
            over |= v > nmax
        if nmin is not None and not (nmin == 0 and measure in ("vibration",)):
            over |= v < nmin
        lflag = np.zeros(len(r), dtype=bool)
        lflag[win_idx] = over[win_idx]
        for i0, i1 in _runs(lflag, merge_gap=1):
            idx = [i for i in range(i0, i1 + 1) if lflag[i]]
            pk = max(idx, key=lambda i: abs(v[i] - (nmax if nmax is not None and v[i] > nmax else (nmin or 0))))
            rows = _rows_for(r, idx, np.abs(v - (nmax or 0)))
            rid = run.ev.records("sensor_reading", rows, f"{label} readings outside normal range [{nmin}, {nmax}]",
                                 total=len(idx), preview_cols=["ts", "value"])
            a = _anomaly(sid, s, "limit", r, idx, pk, float(z[pk]) if np.isfinite(z[pk]) else None, med, scale,
                         [rid, base_id], f"{len(idx)} reading(s) outside the documented normal range [{nmin}, {nmax}] {unit or ''}".strip())
            a["limit"] = nmax if nmax is not None and v[pk] > nmax else nmin
            a["severity"] = "high"
            run.anomalies.append(a)
            chart_marks.append({"kind": "anomaly", "x": a["peak_ts"], "y": a["peak_value"], "label": "outside normal range",
                                "evidence_ids": [rid], "_a": a})
        first = np.flatnonzero(lflag)
        if first.size:
            first_limit_ts = r["ts"].iloc[int(first[0])]
        k = _persistent_onset(lflag[win_idx], 1, 1)
        if k is not None:
            persist["limit"] = r["ts"].iloc[win_idx[k]]
    # --- drift (trailing rolling median in baseline σ units)
    drift_onset_ts = None
    if "drift" in run.methods and scale is not None and base_vals.size >= 10:
        ser = r.set_index("ts")["value"]
        step = _median_step(r["ts"])
        min_p = max(3, int(0.5 * p.rolling_hours * 3600 / step)) if step else 3
        rm = ser.rolling(f"{p.rolling_hours}h", min_periods=min_p).median().to_numpy()
        dz = (rm - med) / scale
        dflag = np.zeros(len(r), dtype=bool)
        dflag[win_idx] = np.abs(np.nan_to_num(dz[win_idx])) >= p.drift_threshold
        for i0, i1 in _runs(dflag, merge_gap=2):
            idx = [i for i in range(i0, i1 + 1) if dflag[i]]
            pk = max(idx, key=lambda i: abs(dz[i]))
            # contributing readings: the trailing window ending at the onset + the peak
            lo_t = r["ts"].iloc[i0] - pd.Timedelta(hours=p.rolling_hours)
            contrib = list(np.flatnonzero(((r["ts"] >= lo_t) & (r["ts"] <= r["ts"].iloc[i1])).to_numpy()))
            rows = _rows_for(r, contrib, np.abs(z) if np.isfinite(z).any() else None)
            rid = run.ev.records("sensor_reading", rows, f"{label} readings in the drift episode", total=len(contrib),
                                 preview_cols=["ts", "value"])
            a = _anomaly(sid, s, "drift", r, idx, pk, float(dz[pk]), med, scale, [rid, base_id],
                         f"{p.rolling_hours:g} h rolling median shifted {dz[pk]:+.1f} baseline σ "
                         f"(level {rm[pk]:.3g} vs baseline median {med:.3g})")
            a["rolling_median_at_peak"] = rnd(rm[pk])
            a["severity"] = "medium" if abs(dz[pk]) < 6 else "high"
            run.anomalies.append(a)
        k = _first_sustained(dflag[win_idx], 1)
        if k is not None:
            drift_onset_ts = r["ts"].iloc[win_idx[k]]
        k = _persistent_onset(dflag[win_idx], 1, 2)
        if k is not None:
            persist["drift"] = r["ts"].iloc[win_idx[k]]
    # --- change points (on baseline + window: needs context before W)
    cp_list: list[dict[str, Any]] = []
    if "change_point" in run.methods:
        vals = r["value"].to_numpy(dtype=float)
        ok = np.isfinite(vals)
        rr = r[ok].reset_index(drop=True)
        cp = detect_change_points(rr["value"].to_numpy(dtype=float), min_size=max(5, int(len(rr) / 200)))
        if "insufficient" not in cp and cp["indices"]:
            bounds = [0] + cp["indices"] + [len(rr)]
            unit_sd = scale if scale else cp["sigma"]
            minshift = p.drift_threshold * unit_sd
            dropped = 0
            for j, ci in enumerate(cp["indices"]):
                before = float(rr["value"].iloc[bounds[j]:ci].mean())
                after = float(rr["value"].iloc[ci:bounds[j + 2]].mean())
                ts_c = rr["ts"].iloc[ci]
                if abs(after - before) < (minshift or 0):
                    dropped += 1
                    continue
                if not (w0 <= ts_c < w1):
                    continue
                rows = rr.iloc[max(0, ci - 3): ci + 3]
                rid = run.ev.records("sensor_reading", rows, f"{label} readings around the change point at {ts_c:%Y-%m-%d %H:%M}",
                                     preview_cols=["ts", "value"])
                cpd = {"ts": ts_c.isoformat(), "level_before": rnd(before), "level_after": rnd(after),
                       "shift": rnd(after - before), "shift_sd": rnd((after - before) / unit_sd) if unit_sd else None}
                cp_list.append(cpd)
                a = {"sensor_id": sid, "equipment_id": s.get("equipment_id"), "measure": measure, "method": "change_point",
                     "start_ts": ts_c.isoformat(), "end_ts": ts_c.isoformat(), "peak_ts": ts_c.isoformat(),
                     "peak_value": rnd(rr["value"].iloc[ci]), "score": cpd["shift_sd"], "direction": "up" if after > before else "down",
                     "baseline_median": rnd(med), "baseline_robust_sd": rnd(scale), "n_points": 1,
                     "level_before": cpd["level_before"], "level_after": cpd["level_after"],
                     "severity": "medium" if abs(cpd["shift_sd"] or 0) < 6 else "high",
                     "detail": f"mean level {before:.3g} → {after:.3g} ({cp['penalty_rule']})",
                     "evidence_ids": [rid, base_id]}
                run.anomalies.append(a)
                chart_marks.append({"kind": "cursor", "x": ts_c.isoformat(), "label": f"change {before:.3g}→{after:.3g}",
                                    "evidence_ids": [rid], "_a": a})
            summ["change_point_method"] = {"penalty": rnd(cp["penalty"]), "rule": cp["penalty_rule"],
                                           "sensitivity": cp["sensitivity"], "dropped_small_shifts": dropped}
    # --- gaps / unit sanity
    if "gaps" in run.methods:
        g = find_gaps(r["ts"], (w0, w1))
        summ["completeness"] = g.get("completeness")
        _add_gap_anomalies(run, s, g, base_id, r)
    if "unit_sanity" in run.methods:
        _unit_sanity(run, s, r, win_mask, base_id)
    summ["anomalies"] = len(run.anomalies) - anomalies_before
    run.chart_ctx[sid] = (s, r, med, scale, nmin, nmax, w0, chart_marks, event)
    if event:
        return _precursor_entry(s, event, first_z_ts, first_limit_ts, drift_onset_ts, cp_list, base_id, run, med, scale,
                                None, r, persist)
    return None


def _median_step(ts: pd.Series) -> float | None:
    d = pd.to_datetime(ts).diff().dt.total_seconds().dropna()
    d = d[d > 0]
    return float(d.median()) if len(d) else None


def _anomaly(sid: str, s: dict[str, Any], method: str, r: pd.DataFrame, idx: Sequence[int], pk: int, score: float | None,
             med: float | None, scale: float | None, eids: list[str | None], detail: str) -> dict[str, Any]:
    v = float(r["value"].iloc[pk])
    return {"sensor_id": sid, "equipment_id": s.get("equipment_id"), "measure": s.get("measure"), "method": method,
            "start_ts": r["ts"].iloc[idx[0]].isoformat(), "end_ts": r["ts"].iloc[idx[-1]].isoformat(),
            "peak_ts": r["ts"].iloc[pk].isoformat(), "peak_value": rnd(v), "score": rnd(score, 3),
            "direction": "up" if med is None or v >= med else "down", "baseline_median": rnd(med),
            "baseline_robust_sd": rnd(scale), "n_points": len(idx), "unit": s.get("unit"),
            "severity": _severity(score) if score is not None else "medium", "detail": detail,
            "evidence_ids": [e for e in eids if e]}


def _add_gap_anomalies(run: _Run, s: dict[str, Any], g: dict[str, Any], base_id: str, r: pd.DataFrame) -> None:
    sid = s["sensor_id"]
    for gp in g.get("gaps", []):
        a0, a1 = pd.Timestamp(gp["start"]), pd.Timestamp(gp["end"])
        rows = r[(r["ts"] == a0) | (r["ts"] == a1)]
        rid = run.ev.records("sensor_reading", rows, f"{sid} readings bounding a {gp['hours']} h gap",
                             preview_cols=["ts", "value"])
        cid = run.ev.computation(f"Sensor gap {sid}", "gap = consecutive readings further apart than 2.5 × median "
                                 "sampling interval; missing ≈ round(gap/interval) − 1",
                                 {"interval_s": g.get("interval_s")}, gp)
        run.anomalies.append({"sensor_id": sid, "equipment_id": s.get("equipment_id"), "measure": s.get("measure"),
                              "method": "gap", "start_ts": gp["start"], "end_ts": gp["end"], "peak_ts": None,
                              "peak_value": None, "score": None, "n_points": gp["missing_points_est"], "severity": "low",
                              "detail": f"no readings for {gp['hours']} h (~{gp['missing_points_est']} missing)",
                              "evidence_ids": [e for e in (rid, cid) if e]})


def _unit_sanity(run: _Run, s: dict[str, Any], r: pd.DataFrame, win_mask: np.ndarray, base_id: str) -> None:
    sid, measure, unit = s["sensor_id"], (s.get("measure") or "").lower() or None, s.get("unit")
    if measure in CANONICAL_UNITS and unit and str(unit).strip() != CANONICAL_UNITS[measure]:
        cid = run.ev.computation(f"Unit check {sid}", "declared unit vs canonical unit of the measure",
                                 {"measure": measure, "declared_unit": unit}, {"canonical_unit": CANONICAL_UNITS[measure]})
        run.anomalies.append({"sensor_id": sid, "equipment_id": s.get("equipment_id"), "measure": measure,
                              "method": "unit_sanity", "start_ts": None, "end_ts": None, "peak_ts": None, "peak_value": None,
                              "score": None, "n_points": 0, "severity": "medium",
                              "detail": f"declared unit '{unit}' is not the canonical '{CANONICAL_UNITS[measure]}' for {measure}",
                              "evidence_ids": [cid]})
    if measure in PHYSICAL_BOUNDS:
        lo, hi = PHYSICAL_BOUNDS[measure]
        v = r["value"].to_numpy(dtype=float)
        bad = win_mask & ((v < lo) | (v > hi))
        if bad.any():
            idx = list(np.flatnonzero(bad))
            rid = run.ev.records("sensor_reading", r.iloc[idx[:50]], f"{sid} physically implausible values",
                                 total=len(idx), preview_cols=["ts", "value"])
            cid = run.ev.computation(f"Plausibility bounds for {measure}", "value outside generic engineering bounds "
                                     "for the measure (canonical units) — assumption, not a sensor specification",
                                     {"measure": measure, "bounds": [lo, hi]}, {"violations": len(idx)})
            run.anomalies.append({"sensor_id": sid, "equipment_id": s.get("equipment_id"), "measure": measure,
                                  "method": "unit_sanity", "start_ts": r["ts"].iloc[idx[0]].isoformat(),
                                  "end_ts": r["ts"].iloc[idx[-1]].isoformat(), "peak_ts": r["ts"].iloc[idx[0]].isoformat(),
                                  "peak_value": rnd(v[idx[0]]), "score": None, "n_points": len(idx), "severity": "high",
                                  "detail": f"{len(idx)} value(s) outside plausible {measure} range [{lo}, {hi}]",
                                  "evidence_ids": [e for e in (rid, cid) if e]})
    nmin, nmax = s.get("normal_min"), s.get("normal_max")
    try:
        nmin_f, nmax_f = float(nmin), float(nmax)
    except (TypeError, ValueError):
        return
    if math.isnan(nmin_f) or math.isnan(nmax_f) or nmax_f <= 0:
        return
    wv = r.loc[win_mask, "value"].dropna()
    if len(wv) < 10:
        return
    ref = max(abs(nmin_f), abs(nmax_f))
    ratio = float(np.median(np.abs(wv))) / ref if ref else None
    if ratio is not None and (ratio > 10 or ratio < 0.01):
        cid = run.ev.computation(f"Scale check {sid}", "ratio = median(|value| in window) / max(|normal_min|, |normal_max|); "
                                 "flag when > 10 or < 0.01 (possible unit conversion problem)",
                                 {"normal_min": nmin_f, "normal_max": nmax_f, "n": len(wv)}, {"ratio": ratio})
        run.anomalies.append({"sensor_id": sid, "equipment_id": s.get("equipment_id"), "measure": measure,
                              "method": "unit_sanity", "start_ts": None, "end_ts": None, "peak_ts": None, "peak_value": None,
                              "score": rnd(ratio), "n_points": int(len(wv)), "severity": "medium",
                              "detail": f"typical magnitude is {ratio:.3g}× the documented normal range — possible unit mismatch",
                              "evidence_ids": [cid]})


def _downsample(r: pd.DataFrame, keep_ts: set[str]) -> pd.DataFrame:
    if len(r) <= MAX_CHART_POINTS:
        return r
    step = int(math.ceil(len(r) / MAX_CHART_POINTS))
    sel = np.zeros(len(r), dtype=bool)
    sel[::step] = True
    iso = r["ts"].map(lambda t: t.isoformat())
    sel |= iso.isin(keep_ts).to_numpy()
    return r[sel]


def _build_sensor_charts(run: _Run) -> None:
    """Charts for the sensors with the highest-ranked returned anomalies (marks only for returned ones)."""
    kept = {id(a): a for a in run.anomalies}
    order: list[str] = []
    for a in run.anomalies:
        sid = a.get("sensor_id")
        if sid and sid in run.chart_ctx and sid not in order:
            order.append(sid)
    if not order:  # nothing anomalous: show the first sensors' series for context
        order = list(run.chart_ctx)[:2]
    for sid in order[:MAX_CHARTS]:
        s, r, med, scale, nmin, nmax, w0, marks, event = run.chart_ctx[sid]
        ms = []
        for m in marks:
            a = m.get("_a")
            if id(a) not in kept:
                continue
            mm = {k: v for k, v in m.items() if k != "_a"}
            mm["anomaly_id"] = a["id"]
            mm["label"] = f"{a['id']} {m['label']}"
            ms.append(mm)
        _sensor_chart(run, s, r, med, scale, nmin, nmax, w0, ms, event)


def _sensor_chart(run: _Run, s: dict[str, Any], r: pd.DataFrame, med: float | None, scale: float | None,
                  nmin: float | None, nmax: float | None, w0: datetime, marks: list[dict[str, Any]],
                  event: dict[str, Any] | None) -> None:
    if len(run.charts) >= MAX_CHARTS or r.empty:
        return
    keep = {m["x"] for m in marks if m.get("x")}
    d = _downsample(r[["ts", "value"]], keep).reset_index(drop=True)
    data = [{"ts": t.isoformat(), "value": rnd(v)} for t, v in zip(d["ts"], d["value"])]
    ann: list[dict[str, Any]] = []
    if med is not None and scale is not None:
        ann.append({"kind": "band", "y0": rnd(med - run.p.threshold * scale), "y1": rnd(med + run.p.threshold * scale),
                    "label": f"baseline median ± {run.p.threshold:g}σ"})
    if nmax is not None:
        ann.append({"kind": "threshold", "y": nmax, "label": "normal_max"})
    if nmin is not None and nmin != 0:
        ann.append({"kind": "threshold", "y": nmin, "label": "normal_min"})
    ann.append({"kind": "cursor", "x": w0.isoformat(), "label": "evaluated window start"})
    if event:
        ann.append({"kind": "cursor", "x": event["ts"].isoformat(), "label": f"event {event.get('id') or ''}".strip(),
                    "evidence_ids": [event["evidence_id"]] if event.get("evidence_id") else []})
    ann += marks[:100]
    pos = {row["ts"]: i for i, row in enumerate(data)}
    point_ev = {str(pos[m["x"]]): m.get("evidence_ids", []) for m in marks if m.get("x") in pos}
    title = f"{s['sensor_id']}" + (f" — {s.get('measure')}" if s.get("measure") else "")
    run.charts.append({"type": "line", "title": title, "x": "ts", "y": ["value"], "unit": s.get("unit"), "data": data,
                       "series": [], "evidence_ids": sorted({e for m in marks for e in m.get("evidence_ids", []) if e})[:20],
                       "annotations": ann, "point_evidence": point_ev})


# --------------------------------------------------------------------------- isolation forest


def _isolation_forest(run: _Run, sensors: pd.DataFrame, series: dict[str, pd.DataFrame], b0: datetime, w0: datetime,
                      w1: datetime) -> None:
    from sklearn.ensemble import IsolationForest  # noqa: PLC0415

    for eq, grp in sensors.groupby("equipment_id", dropna=True):
        sids = [x for x in grp["sensor_id"] if x in series and len(series[x])]
        if len(sids) < 2:
            continue
        frames = []
        steps = [s for s in (_median_step(series[x]["ts"]) for x in sids) if s]
        if not steps:
            continue
        step = max(steps)
        freq = f"{int(step)}s"
        for x in sids:
            d = series[x][["ts", "value"]].copy()
            d["t"] = d["ts"].dt.floor(freq)
            frames.append(d.groupby("t")["value"].mean().rename(x))
        m = pd.concat(frames, axis=1).dropna()
        base = m[(m.index >= b0) & (m.index < w0)]
        win = m[(m.index >= w0) & (m.index < w1)]
        if len(base) < 50 or len(win) == 0:
            run.warnings.append(f"isolation forest skipped for {eq}: {len(base)} complete baseline rows (need ≥ 50)")
            continue
        med = base.median()
        sc = (1.4826 * (base - med).abs().median()).replace(0, np.nan)
        sc = sc.fillna(base.std().replace(0, np.nan)).fillna(1.0)
        zb = (base - med) / sc
        zw = (win - med) / sc
        model = IsolationForest(n_estimators=100, random_state=0, contamination="auto").fit(zb.to_numpy())
        sb = -model.score_samples(zb.to_numpy())
        sw = -model.score_samples(zw.to_numpy())
        thr = float(np.quantile(sb, 0.995))
        pct = np.array([float((sb < v).mean()) for v in sw])
        flag = sw > thr
        cid = run.ev.computation(
            f"Isolation forest for {eq} ({len(sids)} sensors)",
            "IsolationForest(100 trees, seed 0) on robust-standardised sensor vectors, trained on the baseline only; "
            "anomaly score = −score_samples; flagged when above the baseline 99.5th percentile (a rank, not a probability)",
            {"equipment_id": eq, "sensors": sids, "baseline_rows": len(base), "window_rows": len(win), "resample": freq},
            {"baseline_p995_score": thr, "flagged_rows": int(flag.sum())})
        order = np.argsort(-sw)
        runs = _runs(flag, merge_gap=1)
        for i0, i1 in runs:
            idx = list(range(i0, i1 + 1))
            pk = max(idx, key=lambda i: sw[i])
            t = win.index[pk]
            contrib = zw.iloc[pk].abs().sort_values(ascending=False)
            rows = pd.concat([series[x][(series[x]["ts"] >= win.index[i0]) & (series[x]["ts"] < win.index[i1] + pd.Timedelta(freq))]
                              for x in sids])
            rid = run.ev.records("sensor_reading", rows, f"{eq} sensor readings in a multivariate anomaly",
                                 preview_cols=["sensor_id", "ts", "value"])
            run.anomalies.append({
                "sensor_id": None, "equipment_id": eq, "measure": "multivariate", "method": "isolation_forest",
                "start_ts": win.index[i0].isoformat(), "end_ts": win.index[i1].isoformat(), "peak_ts": t.isoformat(),
                "peak_value": None, "score": rnd(sw[pk], 4), "rank": int(np.flatnonzero(order == pk)[0]) + 1,
                "baseline_percentile": rnd(pct[pk], 4), "n_points": len(idx), "severity": "medium",
                "top_contributors": [{"sensor_id": k, "robust_z": rnd(zw.iloc[pk][k], 2)} for k in contrib.index[:3]],
                "detail": f"multivariate pattern more isolated than {100 * pct[pk]:.1f}% of baseline points "
                          f"(top: {', '.join(contrib.index[:2])})",
                "evidence_ids": [e for e in (rid, cid) if e]})


# --------------------------------------------------------------------------- precursor


def _precursor_entry(s: dict[str, Any], event: dict[str, Any] | None, first_z: Any, first_limit: Any, drift: Any,
                     cps: list[dict[str, Any]] | None, base_id: str, run: _Run, med: float | None, scale: float | None,
                     note: str | None, r: pd.DataFrame | None = None,
                     persist: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Per-sensor precursor summary. ``first_*`` = first occurrence in the lookback window (may be a
    transient excursion); ``persistent_onset`` = start of the deviation that is still present at the
    last reading before the event — only persistent signals count as precursors."""
    if not event:
        return None
    ets = pd.Timestamp(event["ts"])
    persist = persist or {}

    def lead(t: Any) -> float | None:
        return rnd((ets - pd.Timestamp(t)).total_seconds() / 3600, 2) if t is not None else None

    def ev_for(t: Any, what: str) -> str | None:
        if t is None or r is None:
            return None
        rows = r[(r["ts"] >= pd.Timestamp(t)) & (r["ts"] < pd.Timestamp(t) + pd.Timedelta(hours=6))].head(12)
        return run.ev.records("sensor_reading", rows, f"{s['sensor_id']} readings at the {what}",
                              preview_cols=["ts", "value"])

    first_cp = (cps or [None])[0]
    pers = {k: persist.get(k) for k in ("robust", "limit", "drift")}
    entry = {"sensor_id": s["sensor_id"], "measure": s.get("measure"), "unit": s.get("unit"),
             "baseline_median": rnd(med), "baseline_robust_sd": rnd(scale), "normal_min": s.get("normal_min"),
             "normal_max": s.get("normal_max"),
             "first_sustained_robust_exceedance": _jsonable(first_z), "lead_time_h_robust": lead(first_z),
             "first_normal_limit_exceedance": _jsonable(first_limit), "lead_time_h_limit": lead(first_limit),
             "drift_onset": _jsonable(drift), "lead_time_h_drift": lead(drift),
             "persistent_onset": {k: _jsonable(v) for k, v in pers.items()},
             "persistent_lead_time_h": {k: lead(v) for k, v in pers.items()},
             "direction": persist.get("direction"),
             "first_change_point": first_cp, "lead_time_h_change_point": lead(first_cp["ts"]) if first_cp else None,
             "baseline_evidence_id": base_id, "note": note,
             "readings_excluded_during_downtime": s.get("_excluded_stopped", 0)}
    entry["evidence_robust"] = ev_for(pers["robust"], "onset of the persistent robust-z exceedance")
    entry["evidence_limit"] = ev_for(pers["limit"] or first_limit, "normal-limit exceedance")
    entry["evidence_drift"] = ev_for(pers["drift"], "onset of the persistent drift")
    # precursor = a point-level deviation (robust z, normal limit, drift) still present at the last reading
    # before the event; transient excursions and change points alone are reported but do not count
    signals = [v for v in pers.values() if v is not None]
    entry["has_precursor"] = bool(signals)
    entry["earliest_signal"] = _jsonable(min(pd.Timestamp(x) for x in signals)) if signals else None
    entry["lead_time_h"] = lead(min(pd.Timestamp(x) for x in signals)) if signals else None
    return entry


def _earliest_precursor(pre: list[dict[str, Any]]) -> dict[str, Any] | None:
    cands = [p for p in pre if p.get("has_precursor")]
    if not cands:
        return None
    best = max(cands, key=lambda p: p.get("lead_time_h") or 0)
    return {"sensor_id": best["sensor_id"], "measure": best.get("measure"), "earliest_signal": best["earliest_signal"],
            "lead_time_h": best["lead_time_h"], "direction": best.get("direction")}


def _precursor_findings(run: _Run, event: dict[str, Any], pre: list[dict[str, Any]], earliest: dict[str, Any] | None) -> None:
    p = run.p
    ename = f"{event['table'] or 'event'} {event['id'] or ''}".strip() + f" at {event['ts']:%Y-%m-%d %H:%M}"
    note = ("Temporal precedence only: the signal preceded the event in time; this is not proof that it caused or "
            "predicted the event.")
    if not earliest:
        run.findings.append(finding(f"No persistent precursor signal on {len(pre)} sensor(s) of {event.get('equipment_id')} "
                                    f"in the {p.lookback_days:g} days before {ename} (robust |z| > {p.threshold:g}, normal "
                                    "limits, drift).", FindingStatus.verified,
                                    [x.get("baseline_evidence_id") for x in pre] + [event.get("evidence_id")]))
        return
    for x in sorted(pre, key=lambda e: -(e.get("lead_time_h") or 0)):
        if not x.get("has_precursor"):
            continue
        po, pl = x["persistent_onset"], x["persistent_lead_time_h"]
        parts = []
        if po.get("robust"):
            parts.append(f"robust z {'>' if x.get('direction') != 'down' else '<'} "
                         f"{'' if x.get('direction') != 'down' else '-'}{p.threshold:g} vs the baseline median "
                         f"{x['baseline_median']} (≥{p.min_consecutive} consecutive readings) from {po['robust']} "
                         f"({pl['robust']} h before)")
        if po.get("drift"):
            parts.append(f"{p.rolling_hours:g} h rolling-median drift ≥ {p.drift_threshold:g}σ from {po['drift']} "
                         f"({pl['drift']} h before)")
        if po.get("limit"):
            parts.append(f"outside the normal range [{x.get('normal_min')}, {x.get('normal_max')}] from {po['limit']} "
                         f"({pl['limit']} h before)")
        claim = (f"{x['sensor_id']} ({x.get('measure') or 'sensor'}) deviated {x.get('direction') or ''} persistently "
                 f"until {ename}: " + "; ".join(parts)).replace("  ", " ")
        eids = [x.get("evidence_robust"), x.get("evidence_limit"), x.get("evidence_drift"), x.get("baseline_evidence_id"),
                event.get("evidence_id")]
        run.findings.append(finding(claim, FindingStatus.inferred, eids, CauseBasis.temporal, note))


# --------------------------------------------------------------------------- KPI series


def _kpi_anomalies(con: duckdb.DuckDBPyConnection, run: _Run, as_of: datetime | None) -> ToolResult:
    from nexus.analytics.kpi import KpiEngine, KpiParams, to_tool_result  # noqa: PLC0415

    p = run.p
    if not p.metric:
        raise ValueError("target=kpi needs a metric")
    b0, w0, w1, wlabel = _windows(p, as_of, None)
    engine = KpiEngine(con, as_of=as_of, warehouse_version=run.acc.version, timezone="UTC")
    res = engine.compute(KpiParams(metric=p.metric, site=p.site, line=p.line, equipment=p.equipment, product=p.product,
                                   start=b0, end=w1, time_grain="day"))
    if res.status != "ok" or not res.breakdown:
        msg = f"KPI '{p.metric}' series unavailable: " + "; ".join(res.missing_inputs + res.warnings or [res.status])
        return ToolResult(tool="anomaly_detect", status="insufficient", summary=msg,
                          findings=[finding(msg, FindingStatus.insufficient)], warnings=res.warnings)
    kev = to_tool_result(res, warehouse_version=run.acc.version).evidence
    mp = run.ev.absorb(kev)
    kpi_ids = list(mp.values())
    ser = pd.DataFrame(res.breakdown)
    ser["period"] = pd.to_datetime(ser["period"])
    ser["value"] = pd.to_numeric(ser["value"], errors="coerce")
    days = pd.date_range(pd.Timestamp(b0).normalize(), pd.Timestamp(w1 - timedelta(seconds=1)).normalize(), freq="D")
    ser = ser.set_index("period").reindex(days).rename_axis("period").reset_index()
    base = ser[(ser["period"] < pd.Timestamp(w0).normalize())]
    win = ser[(ser["period"] >= pd.Timestamp(w0).normalize())]
    z, med, scale, how = robust_z_scores(win["value"].to_numpy(dtype=float), base["value"].dropna().to_numpy(dtype=float))
    bid = run.ev.computation(f"{res.label} daily baseline", "median_B, σ_B = 1.4826·MAD over baseline days (UTC days); "
                             "z = (x − median_B)/σ_B", {"metric": p.metric, "baseline_days": int(base["value"].notna().sum()),
                                                        "filters": res.filters},
                             {"median": med, "robust_sd": scale, "method": how})
    marks = []
    if "robust_z" in run.methods and scale is not None and base["value"].notna().sum() >= 7:
        for (_, row), zz in zip(win.iterrows(), z):
            if np.isfinite(zz) and abs(zz) > p.threshold:
                a = {"series": p.metric, "method": "robust_z", "start_ts": row["period"].isoformat(),
                     "end_ts": row["period"].isoformat(), "peak_ts": row["period"].isoformat(),
                     "peak_value": rnd(row["value"]), "score": rnd(zz, 3), "direction": "up" if zz > 0 else "down",
                     "baseline_median": rnd(med), "baseline_robust_sd": rnd(scale), "n_points": 1, "severity": _severity(zz),
                     "detail": f"{res.label} {row['value']:.4g} {res.unit} vs baseline median {med:.4g} (z={zz:.1f})",
                     "evidence_ids": [bid] + kpi_ids}
                run.anomalies.append(a)
                marks.append({"kind": "anomaly", "x": a["peak_ts"], "y": a["peak_value"], "label": f"z={zz:.1f}",
                              "evidence_ids": [bid]})
    elif scale is None or base["value"].notna().sum() < 7:
        run.warnings.append("fewer than 7 baseline days with a value (or constant baseline): robust z not computed")
    missing_days = [d.date().isoformat() for d, v in zip(win["period"], win["value"]) if pd.isna(v)]
    if "gaps" in run.methods and missing_days:
        run.anomalies.append({"series": p.metric, "method": "gap", "start_ts": missing_days[0], "end_ts": missing_days[-1],
                              "n_points": len(missing_days), "severity": "low",
                              "detail": f"{len(missing_days)} day(s) without a KPI value: {', '.join(missing_days[:10])}",
                              "evidence_ids": kpi_ids[:1]})
    if "change_point" in run.methods:
        s2 = ser.dropna(subset=["value"]).reset_index(drop=True)
        cp = detect_change_points(s2["value"].to_numpy(dtype=float), min_size=3)
        if "insufficient" not in cp:
            bounds = [0] + cp["indices"] + [len(s2)]
            for j, ci in enumerate(cp["indices"]):
                before = float(s2["value"].iloc[bounds[j]:ci].mean())
                after = float(s2["value"].iloc[ci:bounds[j + 2]].mean())
                t = s2["period"].iloc[ci]
                if (scale and abs(after - before) < p.drift_threshold * scale) or not (pd.Timestamp(w0).normalize() <= t < pd.Timestamp(w1)):
                    continue
                run.anomalies.append({"series": p.metric, "method": "change_point", "start_ts": t.isoformat(),
                                      "end_ts": t.isoformat(), "peak_ts": t.isoformat(), "peak_value": rnd(s2["value"].iloc[ci]),
                                      "level_before": rnd(before), "level_after": rnd(after),
                                      "score": rnd((after - before) / scale, 3) if scale else None,
                                      "direction": "up" if after > before else "down", "n_points": 1, "severity": "medium",
                                      "detail": f"mean level {before:.4g} → {after:.4g} {res.unit} ({cp['penalty_rule']})",
                                      "evidence_ids": [bid] + kpi_ids})
                marks.append({"kind": "cursor", "x": t.isoformat(), "label": f"change {before:.4g}→{after:.4g}"})
    for i, a in enumerate(run.anomalies, start=1):
        a["id"] = f"A{i}"
    data = {"target": "kpi", "metric": p.metric, "label": res.label, "unit": res.unit,
            "window": {"start": w0.isoformat(), "end": w1.isoformat(), "label": wlabel},
            "baseline": {"start": b0.isoformat(), "end": w0.isoformat(), "median": rnd(med), "robust_sd": rnd(scale)},
            "series": [{"period": d.date().isoformat(), "value": rnd(v)} for d, v in zip(ser["period"], ser["value"])],
            "anomalies": run.anomalies, "anomaly_count": len(run.anomalies), "timezone": "UTC"}
    pos = {row["period"]: i for i, row in enumerate(data["series"])}
    chart = {"type": "line", "title": f"{res.label} per day", "x": "period", "y": ["value"], "unit": res.unit,
             "data": data["series"], "series": [], "evidence_ids": [bid] + kpi_ids[:1],
             "annotations": ([{"kind": "band", "y0": rnd(med - p.threshold * scale), "y1": rnd(med + p.threshold * scale),
                               "label": f"baseline median ± {p.threshold:g}σ"}] if med is not None and scale else [])
             + [{"kind": "cursor", "x": pd.Timestamp(w0).date().isoformat(), "label": "evaluated window start"}] + marks,
             "point_evidence": {str(pos[m["x"][:10]]): m.get("evidence_ids", []) for m in marks if m["x"][:10] in pos}}
    n = len(run.anomalies)
    claim = (f"{n} anomalous day(s)/change(s) in {res.label} during {wlabel} vs the {p.baseline_days:g}-day baseline "
             f"(median {rnd(med)} {res.unit}, robust |z| > {p.threshold:g})" if n else
             f"No anomalous days in {res.label} during {wlabel} (robust |z| > {p.threshold:g} vs baseline median {rnd(med)} {res.unit})")
    run.findings.append(finding(claim, FindingStatus.verified, [bid] + kpi_ids[:2]))
    run.warnings += res.warnings
    data, findings, charts = run.ev.finalize(_jsonable(data), run.findings, [chart])
    return ToolResult(tool="anomaly_detect", status="ok", summary=claim, data=data, evidence=run.ev.items,
                      findings=findings, warnings=run.warnings, charts=charts,
                      coverage={"days_in_series": len(ser), "days_with_value": int(ser["value"].notna().sum()),
                                "baseline_excludes_window": True, **(res.coverage or {})})


@tool("anomaly_detect",
      "Detect anomalies in sensor readings (robust z / MAD vs a baseline that excludes the evaluated window, normal-limit "
      "exceedances, rolling-median drift, PELT change points with before/after levels, per-equipment isolation-forest "
      "scores, sensor gaps, unit sanity) or in a daily KPI series. With event_id (e.g. a failure) it finds precursor "
      "signals in the lookback window and their lead time. Returns anomalies with timestamps, values, baseline, method "
      "and the contributing sensor_reading records.",
      AnomalyParams, category="analytics")
def anomaly_detect_tool(ctx: Any, params: AnomalyParams) -> ToolResult:
    return anomaly_detect(ctx, params)
