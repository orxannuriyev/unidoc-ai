"""What-if scenario simulation (``scenario_simulate`` tool) — deterministic baseline + seeded Monte Carlo.

The model is generic over the canonical schema and built only from recorded data:

* **Failure process** of a target asset (or line): empirical inter-arrival times of its unplanned stop
  incidents (bootstrap; renewal process with an equilibrium start), empirical stop durations
  (bootstrap). One recorded incident -> exponential intervals with mean = observed span; none -> no
  stochastic failures (scenarios that force an outage still work).
* **Affected lines**: the asset's own production line plus every line reached through recorded
  FEEDS / SUPPLIES_UTILITY dependencies.
* **Line economics**: per-run good output per run-minute (bootstrap over recent runs), product mix,
  scheduled fraction of calendar time, daily good output — all from MES runs before the horizon.
* **Demand**: known open orders (unshipped, due in the horizon, backlog first) plus, for days after the
  last known due date, a replay of the orders due in the preceding window of equal length.
* **Fulfilment**: daily stock balance per product (latest snapshot + production - lost output); orders ship
  FIFO by due date, full quantities only.

Scenario kinds: ``baseline``, ``downtime`` (forced outage of H hours), ``failure_recurrence`` (k extra
failures), ``redundancy`` (a backup covers the asset's consumers after ``switchover_min``),
``pm_interval`` (planned-maintenance frequency change; its effect on failures must be supplied as
``improvement_pct`` — it is not estimable from data), ``mtbf_improvement`` (intervals x (1 + pct)),
``line_rate`` (rate change %), ``demand`` (order quantity change %). Every output is labelled
SIMULATED with its assumptions; financials use financial_parameter / product prices only.
"""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any, Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field, field_validator

from nexus.core.evidence import CauseBasis, ChartSpec, Finding, FindingStatus, ToolResult
from nexus.core.tooling import tool

from .impact import (
    EvidenceBook,
    FinancialParameters,
    InvestigationData,
    as_of_local_date,
    dependency_closure,
    group_incidents,
    is_null,
    iso,
    line_economics,
    merge_intervals,
    num,
    recs,
    rnd,
    select_downtime,
    to_date,
    to_dt,
    to_local,
)

__all__ = ["ScenarioSpec", "SimParams", "scenario_simulate"]

ScenarioKind = Literal["baseline", "downtime", "failure_recurrence", "redundancy", "pm_interval", "mtbf_improvement",
                       "line_rate", "demand"]
METRICS = ["asset_downtime_h", "line_stop_h", "lost_good_units", "downtime_cost", "lost_margin", "late_orders",
           "service_level", "fill_rate", "days_below_safety_stock"]


class ScenarioSpec(BaseModel):
    name: str | None = None
    kind: ScenarioKind = "baseline"
    equipment: str | None = Field(default=None, description="asset the scenario acts on (default: the model target)")
    line: str | None = Field(default=None, description="line for line_rate (default: all affected lines)")
    products: list[str] | None = Field(default=None, description="products for demand (default: all affected products)")
    hours: float | None = Field(default=None, ge=0, description="downtime: outage length in hours")
    at_day: float = Field(default=0.0, ge=0, description="downtime: day offset of the forced outage in the horizon")
    occurrences: int | None = Field(default=None, ge=0, le=100, description="failure_recurrence: extra failures")
    improvement_pct: float | None = Field(default=None, ge=-90, le=500,
                                          description="mtbf_improvement / pm_interval: % change of MTBF (assumption)")
    pm_interval_change_pct: float | None = Field(default=None, ge=-90, le=500,
                                                 description="pm_interval: % change of the PM interval (+ = less often)")
    rate_change_pct: float | None = Field(default=None, ge=-100, le=500)
    demand_change_pct: float | None = Field(default=None, ge=-100, le=500)
    switchover_min: float = Field(default=0.0, ge=0, description="redundancy: minutes lost per failure before the backup takes over")

    def label(self) -> str:
        return self.name or self.kind


class SimParams(BaseModel):
    """Parameters of the ``scenario_simulate`` tool."""

    equipment: str | None = Field(default=None, description="target asset whose failure process is modelled")
    line: str | None = Field(default=None, description="target line (all its unplanned stops) when no asset is given")
    scenarios: list[ScenarioSpec] = Field(default_factory=list, description="scenarios compared with the baseline")
    horizon_days: float = Field(default=30.0, ge=1, le=365)
    n_runs: int = Field(default=1000, ge=10, le=20000)
    seed: int = 42
    start: datetime | None = Field(default=None, description="horizon start (UTC naive; default as_of)")
    history_days: float | None = Field(default=None, gt=0, description="history used for distributions (default all)")
    language: Literal["en", "az"] = "en"

    @field_validator("scenarios", mode="before")
    @classmethod
    def _sc(cls, v: Any) -> Any:
        if isinstance(v, dict):
            return [v]
        return v or []


# =============================================================================== model


class _Model:
    def __init__(self, data: InvestigationData, p: SimParams, ev: EvidenceBook):
        self.data, self.p, self.ev = data, p, ev
        self.warnings: list[str] = []
        self.assumptions: list[str] = []
        self.evidence_ids: list[str] = []
        self.target = p.equipment or next((s.equipment for s in p.scenarios if s.equipment), None)
        self.target_line = p.line if not self.target else None
        as_of = data.as_of()
        self.start = to_dt(p.start) or as_of or datetime.utcnow().replace(microsecond=0)
        self.H = float(p.horizon_days)

    # ---------------------------------------------------------------- build
    def build(self) -> bool:
        d = self.data
        if not self.target and not self.target_line:
            return False
        hist_start = self.start - timedelta(days=self.p.history_days) if self.p.history_days else None
        if self.target:
            dt, _ = select_downtime(d, equipment=[self.target], start=hist_start, end=self.start, category="unplanned")
        else:
            dt, _ = select_downtime(d, line=[self.target_line], start=hist_start, end=self.start, category="unplanned")
        dt = dt[dt["_start"] < self.start]
        inc = group_incidents(dt)
        self.incidents = inc
        starts = sorted(i.start for i in inc)
        self.repairs = [i.max_minutes for i in inc if i.max_minutes > 0]
        self.intervals = [(b - a).total_seconds() / 86400.0 for a, b in zip(starts, starts[1:])]
        span_start = hist_start or self._data_start()
        self.span_days = max(1.0, (self.start - span_start).total_seconds() / 86400.0) if span_start else None
        if not self.repairs and self.target:
            wo = d.table("maintenance_work_order", ["wo_id", "wo_type", "started_ts", "completed_ts", "created_ts"],
                         "equipment_id = ? AND created_ts < ?", [self.target, self.start])
            for r in recs(wo):
                s, e = to_dt(r.started_ts) or to_dt(r.created_ts), to_dt(r.completed_ts)
                if str(r.wo_type or "").lower() == "corrective" and s and e and e > s:
                    self.repairs.append((e - s).total_seconds() / 60.0)
            if self.repairs:
                self.assumptions.append("No stop records for the asset: repair durations from corrective work orders "
                                        "(started -> completed).")
        if len(starts) >= 2:
            self.interval_mode = "bootstrap"
        elif len(starts) == 1 and self.span_days:
            self.interval_mode = "exponential"
            self.assumptions.append(f"Only one recorded failure: exponential intervals with mean = history span "
                                    f"({self.span_days:.0f} d).")
        else:
            self.interval_mode = "none"
            self.warnings.append("no recorded unplanned stops for the target: no stochastic failures in the baseline")
        if len(dt):
            self.evidence_ids.append(self.ev.records("downtime_event", dt, f"Unplanned stop history of "
                                                     f"{self.target or self.target_line} (failure process)",
                                                     ["equipment_id", "line_id", "start_ts", "duration_min", "reason_code"]))
        # affected lines
        lines: list[str] = []
        if self.target:
            info, dep_rows = dependency_closure(d, self.target, "downstream")
            for n in info:
                ln = (d.equipment_row(n) or {}).get("line_id")
                if not is_null(ln) and str(ln) not in lines and num((d.line_row(ln) or {}).get("nominal_rate_per_hour")):
                    lines.append(str(ln))
            if len(dep_rows):
                self.evidence_ids.append(self.ev.records("equipment_dependency", dep_rows, f"Dependencies of {self.target}"))
        else:
            lines = [self.target_line]
        self.lines = lines
        if not lines:
            self.warnings.append("no production line depends on the target: production effects are zero")
        self.econ: dict[str, dict[str, Any]] = {}
        fin = FinancialParameters(d)
        self.cost_rate: dict[str, float | None] = {}
        for l in lines:
            e = line_economics(d, l, before=self.start, lookback_days=28)
            self.econ[l] = e
            if len(e["records"]):
                self.evidence_ids.append(self.ev.records("production_run", e["records"], f"MES runs of {l} (last 28 days)",
                                                         ["run_id", "product_id", "start_ts", "run_time_min", "good_qty"]))
            if e["good_per_run_min"] is None:
                self.warnings.append(f"no usable MES runs for {l} before the horizon: its lost output is unknown")
            rate, row, notes = fin.rate_per_hour([l, d.site_of_line(l)])
            self.warnings += notes
            self.cost_rate[l] = rate
            if row is not None:
                self.evidence_ids.append(self.ev.records("financial_parameter", [row], f"Downtime cost rate for {l}"))
            else:
                self.warnings.append(f"downtime_cost_per_hour unavailable for {l}: downtime cost not simulated for it")
        # products
        mix_by_line = {l: self.econ[l]["product_mix"] for l in lines}
        self.products = sorted({pid for m in mix_by_line.values() for pid in m})
        self.margin: dict[str, float | None] = {}
        for pid in self.products:
            pr = d.product_row(pid) or {}
            pr_p, pr_c = num(pr.get("unit_price")), num(pr.get("unit_cost"))
            self.margin[pid] = (pr_p - pr_c) if (pr_p is not None and pr_c is not None) else None
            if pr:
                self.evidence_ids.append(self.ev.records("product", [pr], f"Price / cost of {pid}"))
        # daily production per product (good units/day) by line
        self.daily: dict[str, dict[str, float]] = {}
        for l in lines:
            gpd = self.econ[l]["good_per_day"] or 0.0
            self.daily[l] = {pid: gpd * share for pid, share in mix_by_line[l].items()}
        tz, _ = d.scope_tz(lines, [])
        self.tz = tz
        self.start_d = as_of_local_date(self.start, tz) if self.start else None
        self._inventory()
        self._orders()
        self._pm()
        self.intervals_np = np.asarray(self.intervals, dtype=float)
        self.repairs_np = np.asarray(self.repairs, dtype=float)
        return True

    def _data_start(self) -> datetime | None:
        try:
            v = self.data.con.execute("SELECT min(start_ts) FROM main.production_run").fetchone()[0]
        except Exception:
            v = None
        return to_dt(v)

    def _inventory(self) -> None:
        self.stock0: dict[str, float] = {}
        self.safety: dict[str, float | None] = {}
        for pid in self.products:
            snaps = self.data.table("inventory_snapshot", ["product_id", "warehouse", "snapshot_date", "on_hand_qty",
                                                           "safety_stock"], "product_id = ? AND snapshot_date <= ?",
                                    [pid, self.start_d], order="snapshot_date DESC")
            if not len(snaps):
                self.stock0[pid] = 0.0
                self.safety[pid] = None
                self.warnings.append(f"no inventory snapshot for {pid}: starting stock assumed 0")
                continue
            last_d = snaps["snapshot_date"].iloc[0]
            cur = snaps[snaps["snapshot_date"] == last_d]
            self.stock0[pid] = float(pd.to_numeric(cur["on_hand_qty"], errors="coerce").fillna(0).sum())
            ss = pd.to_numeric(cur["safety_stock"], errors="coerce")
            self.safety[pid] = float(ss.sum()) if ss.notna().any() else None
            self.evidence_ids.append(self.ev.records("inventory_snapshot", cur, f"Starting stock of {pid} ({to_date(last_d)})"))

    def _orders(self) -> None:
        self.orders: list[dict[str, Any]] = []
        if not self.products or self.start_d is None or not self.data.has("sales_order"):
            return
        H = int(math.ceil(self.H))
        ph = ",".join("?" for _ in self.products)
        o = self.data.table("sales_order", ["order_id", "product_id", "qty", "due_date", "ship_date", "status"],
                            f"product_id IN ({ph}) AND due_date >= ? AND due_date < ?",
                            [*self.products, self.start_d - timedelta(days=max(H, 30)), self.start_d + timedelta(days=H)])
        known, used = [], []
        for r in o.to_dict("records"):
            st = str(r.get("status") or "").lower()
            if "cancel" in st or "void" in st:
                continue
            due, ship, qty = to_date(r["due_date"]), to_date(r["ship_date"]), num(r["qty"])
            if due is None or qty is None:
                continue
            unshipped = ship is None or ship > self.start_d
            if due >= self.start_d and unshipped:
                known.append({"order_id": str(r["order_id"]), "product_id": str(r["product_id"]), "qty": qty,
                              "due": (due - self.start_d).days, "backlog": False, "replay": False})
                used.append(r)
            elif due < self.start_d and ship is None:
                known.append({"order_id": str(r["order_id"]), "product_id": str(r["product_id"]), "qty": qty,
                              "due": 0, "backlog": True, "replay": False})
                used.append(r)
        last_known = defaultdict(lambda: -1)
        for k in known:
            if not k["backlog"]:
                last_known[k["product_id"]] = max(last_known[k["product_id"]], k["due"])
        for r in o.to_dict("records"):
            due, qty = to_date(r["due_date"]), num(r["qty"])
            if due is None or qty is None or due >= self.start_d:
                continue
            off = (due - self.start_d).days + H     # replay one horizon later
            if 0 <= off < H and off > last_known[str(r["product_id"])]:
                known.append({"order_id": f"replay:{r['order_id']}", "product_id": str(r["product_id"]), "qty": qty,
                              "due": off, "backlog": False, "replay": True})
                used.append(r)
        known.sort(key=lambda x: (x["due"], x["order_id"]))
        self.orders = known
        if used:
            self.evidence_ids.append(self.ev.records("sales_order", used, "Orders used as horizon demand (known + replay)",
                                                     ["order_id", "product_id", "qty", "due_date", "ship_date", "status"]))
        n_rep = sum(1 for k in known if k["replay"])
        if n_rep:
            self.assumptions.append(f"Demand after the last known due date replays the orders of the previous "
                                    f"{H} days ({n_rep} replayed orders).")

    def _pm(self) -> None:
        """Planned stops of the target (for pm_interval): frequency and mean duration from history."""
        self.pm_per_day, self.pm_mean_min = 0.0, 0.0
        if not self.target:
            return
        dt, _ = select_downtime(self.data, equipment=[self.target], end=self.start, category="planned")
        inc = group_incidents(dt) if len(dt) else []
        if inc and self.span_days:
            self.pm_per_day = len(inc) / self.span_days
            self.pm_mean_min = float(np.mean([i.max_minutes for i in inc]))
            self.evidence_ids.append(self.ev.records("downtime_event", dt, f"Planned stops of {self.target}"))

    # ---------------------------------------------------------------- summary
    def inputs(self) -> dict[str, Any]:
        return {
            "target": self.target or self.target_line, "horizon_start": iso(self.start), "horizon_days": self.H,
            "history_incidents": len(self.incidents), "interval_mode": self.interval_mode,
            "intervals_days": {"n": len(self.intervals), "mean": rnd(float(np.mean(self.intervals)), 3) if self.intervals else None,
                               "median": rnd(float(np.median(self.intervals)), 3) if self.intervals else None},
            "repair_min": {"n": len(self.repairs), "mean": rnd(float(np.mean(self.repairs)), 2) if self.repairs else None,
                           "p50": rnd(float(np.median(self.repairs)), 2) if self.repairs else None,
                           "max": rnd(float(np.max(self.repairs)), 2) if self.repairs else None},
            "affected_lines": self.lines,
            "line_economics": {l: {k: (rnd(v, 4) if isinstance(v, float) else v) for k, v in e.items()
                                   if k not in ("records", "per_run_good_rate")} | {"runs_sampled": len(e["per_run_good_rate"])}
                               for l, e in self.econ.items()},
            "cost_rate_per_h": self.cost_rate, "margin_per_unit": self.margin, "start_stock": self.stock0,
            "safety_stock": self.safety, "orders_in_horizon": len(self.orders),
            "pm": {"per_day": rnd(self.pm_per_day, 5), "mean_min": rnd(self.pm_mean_min, 2)},
        }


# =============================================================================== one run


def _sample_interval(m: _Model, rng: np.random.Generator | None) -> float | None:
    if m.interval_mode == "bootstrap":
        return float(m.intervals_np[rng.integers(len(m.intervals_np))]) if rng is not None else float(np.mean(m.intervals))
    if m.interval_mode == "exponential":
        return float(rng.exponential(m.span_days)) if rng is not None else float(m.span_days)
    return None


def _sample_repair(m: _Model, rng: np.random.Generator | None) -> float:
    if not m.repairs:
        return 0.0
    return float(m.repairs_np[rng.integers(len(m.repairs_np))]) if rng is not None else float(np.mean(m.repairs))


def _run_once(m: _Model, sc: ScenarioSpec, rng: np.random.Generator | None) -> dict[str, float | None]:
    H = m.H
    Hmin = H * 1440.0
    mtbf_factor = 1.0
    if sc.kind in ("mtbf_improvement", "pm_interval") and sc.improvement_pct is not None:
        mtbf_factor = 1.0 + sc.improvement_pct / 100.0
    # ---- asset outage events (start_min, dur_min)
    events: list[tuple[float, float]] = []
    first = _sample_interval(m, rng)
    if first is not None:
        t = (rng.uniform(0, 1) if rng is not None else 0.5) * first * mtbf_factor * 1440.0
        guard = 0
        while t < Hmin and guard < 10_000:
            events.append((t, _sample_repair(m, rng)))
            nxt = _sample_interval(m, rng)
            if nxt is None or nxt <= 0:
                break
            t += nxt * mtbf_factor * 1440.0
            guard += 1
    if sc.kind == "downtime" and sc.hours:
        events.append((sc.at_day * 1440.0, sc.hours * 60.0))
    if sc.kind == "failure_recurrence" and sc.occurrences:
        for k in range(sc.occurrences):
            ts = (rng.uniform(0, Hmin) if rng is not None else (k + 0.5) * Hmin / sc.occurrences)
            events.append((ts, _sample_repair(m, rng)))
    asset_min = sum(max(0.0, min(s + d, Hmin) - s) for s, d in events if s < Hmin)
    # ---- line effect
    line_events = [(s, min(d, sc.switchover_min) if sc.kind == "redundancy" else d) for s, d in events]
    pm_extra = 0.0
    if sc.kind == "pm_interval" and sc.pm_interval_change_pct is not None and m.pm_per_day > 0:
        freq_new = m.pm_per_day / (1.0 + sc.pm_interval_change_pct / 100.0)
        pm_extra = (freq_new - m.pm_per_day) * H * m.pm_mean_min      # + more planned stop minutes
    lost_good = 0.0
    line_stop_min = 0.0
    nd = int(math.ceil(H))
    cost: float | None = None if any(m.cost_rate.get(l) is None for l in m.lines) else 0.0
    lost_by_prod_day: dict[str, np.ndarray] = defaultdict(lambda: np.zeros(nd))
    for l in m.lines:
        e = m.econ[l]
        iv = merge_intervals((datetime.min + timedelta(minutes=s), datetime.min + timedelta(minutes=min(s + d, Hmin)))
                             for s, d in line_events if s < Hmin and d > 0)
        stop_min = sum((b - a).total_seconds() / 60.0 for a, b in iv) + pm_extra
        line_stop_min += stop_min
        if cost is not None:
            cost += stop_min / 60.0 * float(m.cost_rate[l])
        rate = e["good_per_run_min"]
        if rate is None:
            continue
        if rng is not None and e["per_run_good_rate"]:
            pr = e["per_run_good_rate"]
            rate = float(pr[rng.integers(len(pr))])
        factor = 1.0 + (sc.rate_change_pct or 0.0) / 100.0 if (sc.kind == "line_rate" and (sc.line in (None, l))) else 1.0
        sched = e["scheduled_fraction"] if e["scheduled_fraction"] is not None else 1.0
        sched = min(1.0, max(0.0, sched))
        lg = stop_min * sched * rate * factor
        lost_good += lg
        # allocate to days and products
        for a, b in iv:
            s_min = (a - datetime.min).total_seconds() / 60.0
            e_min = (b - datetime.min).total_seconds() / 60.0
            dd = int(s_min // 1440)
            while s_min < e_min and dd < nd:
                seg_end = min(e_min, (dd + 1) * 1440.0)
                for pid, share in e["product_mix"].items():
                    lost_by_prod_day[pid][dd] += (seg_end - s_min) * sched * rate * factor * share
                s_min = seg_end
                dd += 1
        if pm_extra:
            for pid, share in e["product_mix"].items():
                lost_by_prod_day[pid] += pm_extra * sched * rate * factor * share / nd
    margin: float | None = 0.0
    tot_by_prod = {pid: float(arr.sum()) for pid, arr in lost_by_prod_day.items()}
    for pid, q in tot_by_prod.items():
        if m.margin.get(pid) is None:
            margin = None
            break
        margin += q * m.margin[pid]
    # ---- fulfilment
    late, due_n, due_qty, on_time_qty, below_days = _fulfil(m, sc, lost_by_prod_day)
    return {"asset_downtime_h": asset_min / 60.0, "line_stop_h": line_stop_min / 60.0, "lost_good_units": lost_good,
            "downtime_cost": cost, "lost_margin": margin, "late_orders": float(late),
            "service_level": (1.0 - late / due_n) if due_n else None,
            "fill_rate": (on_time_qty / due_qty) if due_qty else None, "days_below_safety_stock": float(below_days)}


def _fulfil(m: _Model, sc: ScenarioSpec, lost: dict[str, np.ndarray]) -> tuple[int, int, float, float, int]:
    H = int(math.ceil(m.H))
    rate_f = {l: (1.0 + (sc.rate_change_pct or 0.0) / 100.0) if (sc.kind == "line_rate" and sc.line in (None, l)) else 1.0
              for l in m.lines}
    prod = defaultdict(float)
    for l in m.lines:
        for pid, q in m.daily.get(l, {}).items():
            prod[pid] += q * rate_f[l]
    dem_f = 1.0
    stock = dict(m.stock0)
    pending: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for o in m.orders:
        q = o["qty"]
        if sc.kind == "demand" and (sc.products is None or o["product_id"] in sc.products):
            q = q * (1.0 + (sc.demand_change_pct or 0.0) / 100.0)
        pending[o["product_id"]].append({**o, "qty": q, "shipped": None})
    below = 0
    ptr = {pid: 0 for pid in pending}
    for d in range(H):
        for pid in m.products:
            arr = lost.get(pid)
            stock[pid] = stock.get(pid, 0.0) + prod.get(pid, 0.0) - (float(arr[d]) if arr is not None and d < len(arr) else 0.0)
            lst = pending.get(pid)
            if lst:
                i = ptr[pid]
                while i < len(lst) and lst[i]["due"] <= d and stock[pid] >= lst[i]["qty"]:
                    stock[pid] -= lst[i]["qty"]   # FIFO by due date: a blocked order blocks later ones
                    lst[i]["shipped"] = d
                    i += 1
                ptr[pid] = i
            ss = m.safety.get(pid)
            if ss is not None and stock[pid] < ss:
                below += 1
    late = due_n = 0
    due_qty = on_time_qty = 0.0
    for pid, lst in pending.items():
        for o in lst:
            if o["backlog"]:
                continue
            due_n += 1
            due_qty += o["qty"]
            if o["shipped"] is not None and o["shipped"] <= o["due"]:
                on_time_qty += o["qty"]
            else:
                late += 1
    del dem_f
    return late, due_n, due_qty, on_time_qty, below


# =============================================================================== tool


@tool("scenario_simulate",
      "What-if simulation (deterministic baseline + seeded Monte Carlo over empirical failure intervals and repair "
      "durations): asset downtime of H hours, failure recurrence, adding a redundant/backup asset, PM interval / MTBF "
      "change, line rate change, demand change. Returns P10/P50/P90 of lost units, costs, late orders and service "
      "level per scenario side by side, with explicit assumptions. Results are SIMULATED.",
      SimParams, category="investigation")
def scenario_simulate(ctx: Any, params: SimParams | dict[str, Any]) -> ToolResult:
    p = params if isinstance(params, SimParams) else SimParams.model_validate(params or {})
    data = InvestigationData(ctx)
    try:
        return _simulate(data, p)
    finally:
        data.close()


def _pct(vals: list[float | None]) -> dict[str, float | None]:
    xs = [v for v in vals if v is not None]
    if not xs or len(xs) < len(vals):
        return {"p10": None, "p50": None, "p90": None, "mean": None, "unavailable_runs": len(vals) - len(xs)}
    a = np.asarray(xs, dtype=float)
    return {"p10": rnd(float(np.percentile(a, 10)), 4), "p50": rnd(float(np.percentile(a, 50)), 4),
            "p90": rnd(float(np.percentile(a, 90)), 4), "mean": rnd(float(a.mean()), 4)}


def _simulate(data: InvestigationData, p: SimParams) -> ToolResult:
    ev = EvidenceBook("scenario_simulate", data.version)
    m = _Model(data, p, ev)
    if not m.build():
        msg = "scenario_simulate needs a target equipment or line"
        return ToolResult(tool="scenario_simulate", status="insufficient", summary=msg,
                          findings=[Finding(id="F1", claim=msg, status=FindingStatus.insufficient)])
    scenarios = [ScenarioSpec(name="baseline", kind="baseline")]
    for s in p.scenarios:
        if s.kind == "baseline":
            continue
        if s.equipment and m.target and s.equipment != m.target:
            m.warnings.append(f"scenario '{s.label()}' names {s.equipment} but the model target is {m.target}; "
                              "it is applied to the target")
        if s.kind == "pm_interval" and s.improvement_pct is None:
            m.warnings.append(f"scenario '{s.label()}': the effect of a PM interval change on failures is not estimable "
                              "from the data; only the planned-stop time changes (pass improvement_pct to assume one)")
        if s.kind == "redundancy" and not m.lines:
            m.warnings.append(f"scenario '{s.label()}': no dependent production line, redundancy has no effect")
        scenarios.append(s)
    names = []
    for s in scenarios:
        n = s.label()
        k = 2
        while n in names:
            n = f"{s.label()} ({k})"
            k += 1
        names.append(n)
    inputs = m.inputs()
    model_eid = ev.computation("Simulation model inputs (empirical)",
                               "renewal process: intervals ~ bootstrap(empirical) x MTBF factor, repairs ~ bootstrap(empirical); "
                               "lost good = stop_min x scheduled_fraction x good_per_run_min x rate factor; daily FIFO fulfilment",
                               inputs, {"n_runs": p.n_runs, "seed": p.seed})
    results = []
    base_samples: dict[str, list[float | None]] = {}
    for name, sc in zip(names, scenarios):
        rng = np.random.default_rng(p.seed)          # common random numbers across scenarios
        samples: dict[str, list[float | None]] = {k: [] for k in METRICS}
        for _ in range(p.n_runs):
            r = _run_once(m, sc, rng)
            for k in METRICS:
                samples[k].append(r[k])
        det = _run_once(m, sc, None)
        stats = {k: _pct(v) for k, v in samples.items()}
        if name == "baseline":
            base_samples = samples
        delta = {}
        for k in METRICS:
            a, b = samples[k], base_samples.get(k)
            if b and all(x is not None for x in a) and all(x is not None for x in b):
                diff = np.asarray(a, float) - np.asarray(b, float)
                delta[k] = {"p10": rnd(float(np.percentile(diff, 10)), 4), "p50": rnd(float(np.percentile(diff, 50)), 4),
                            "p90": rnd(float(np.percentile(diff, 90)), 4), "mean": rnd(float(diff.mean()), 4)}
            else:
                delta[k] = None
        results.append({"scenario": name, "spec": sc.model_dump(exclude_none=True), "deterministic": {k: rnd(v, 4) for k, v in det.items()},
                        "monte_carlo": stats, "delta_vs_baseline": delta if name != "baseline" else None})
    res_eid = ev.computation("Simulated scenario outcomes (SIMULATED)", "P10/P50/P90 over Monte Carlo runs; "
                             "delta = paired difference vs baseline (common random numbers)",
                             {"scenarios": [r["spec"] for r in results], "n_runs": p.n_runs, "seed": p.seed},
                             [{"scenario": r["scenario"], **{k: r["monte_carlo"][k]["p50"] for k in METRICS}} for r in results])
    eids = [model_eid, res_eid, *m.evidence_ids]
    m.assumptions += [
        "Failures follow a renewal process with empirical intervals; the first failure time uses an equilibrium start.",
        "A stop of the target stops every dependent production line for the stop duration (no buffers); lost output is "
        "scaled by the line's scheduled fraction of calendar time.",
        "Orders ship FIFO by due date in full quantities; production per day = recent average good output x product mix.",
        "Results are SIMULATED (model-based), not observed; compare scenarios by their difference to the baseline.",
    ]
    findings = []
    unit_cur = None
    for r in results:
        mc = r["monte_carlo"]
        claim = (f"SIMULATED {r['scenario']}: lost good units P50 {mc['lost_good_units']['p50']:,.0f} "
                 f"(P10 {mc['lost_good_units']['p10']:,.0f} – P90 {mc['lost_good_units']['p90']:,.0f}); late orders P50 "
                 f"{mc['late_orders']['p50']:,.0f}" if mc["lost_good_units"]["p50"] is not None else
                 f"SIMULATED {r['scenario']}: lost output unavailable (no line rate data)")
        if mc["downtime_cost"]["p50"] is not None:
            claim += f"; downtime cost P50 {mc['downtime_cost']['p50']:,.0f}"
        if r["delta_vs_baseline"] and r["delta_vs_baseline"].get("lost_good_units"):
            claim += f"; vs baseline Δ lost good units P50 {r['delta_vs_baseline']['lost_good_units']['p50']:+,.0f}"
        findings.append(Finding(id=f"F{len(findings) + 1}", claim=claim + ".", status=FindingStatus.inferred,
                                evidence_ids=[res_eid, model_eid], basis=CauseBasis.hypothesis,
                                notes="simulated; see assumptions"))
    chart_rows = []
    for r in results:
        for k in ("lost_good_units", "late_orders", "downtime_cost"):
            s = r["monte_carlo"][k]
            chart_rows.append({"scenario": r["scenario"], "metric": k, "p10": s["p10"], "p50": s["p50"], "p90": s["p90"]})
    charts = [ChartSpec(type="bar", title="Scenario comparison (SIMULATED, P50 with P10–P90 band)", x="scenario",
                        y=["p50"], data=chart_rows, evidence_ids=[res_eid],
                        annotations=[{"kind": "band", "low": "p10", "high": "p90"}]).model_dump()]
    charts[0]["series"] = ["metric"]
    summary = f"SIMULATED {len(results)} scenario(s) for {m.target or m.target_line} over {p.horizon_days:g} days " \
              f"({p.n_runs} runs, seed {p.seed}): " + "; ".join(
                  f"{r['scenario']}: lost good P50 {_f(r['monte_carlo']['lost_good_units']['p50'])}, late P50 "
                  f"{_f(r['monte_carlo']['late_orders']['p50'])}" for r in results)
    del unit_cur
    return ToolResult(tool="scenario_simulate", status="ok", summary=summary,
                      data={"simulated": True, "model": inputs, "scenarios": results, "metrics": METRICS,
                            "assumptions": m.assumptions, "n_runs": p.n_runs, "seed": p.seed},
                      evidence=ev.items, findings=findings, warnings=list(dict.fromkeys(m.warnings)),
                      coverage={"history_incidents": len(m.incidents), "affected_lines": m.lines,
                                "orders_in_horizon": len(m.orders), "interval_mode": m.interval_mode},
                      charts=charts)


def _f(v: float | None) -> str:
    return "n/a" if v is None else f"{v:,.0f}"
