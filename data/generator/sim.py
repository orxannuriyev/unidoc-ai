"""Discrete-event simulation of a multi-site manufacturing enterprise.

The simulation produces the *true state of the world* as canonical pandas
DataFrames (``SimState``).  Source files are later rendered from this state by
``writers.py`` (with each source system's quirks) and the ground truth is
computed from it by ``ground_truth.py`` -- never from the rendered files and
never with any code from ``backend/nexus``.

Time handling: all timestamps inside the simulation are **UTC-naive**
``datetime`` objects.  Local wall time = UTC + site offset (fixed offsets; the
modelled regions do not observe DST).  Shifts are 3 x 8 h starting at local
midnight.  "Day" for production/inventory/orders means the *local* calendar day.

Model summary
-------------
* Every production line is a serial chain of equipment; any stop of a chain
  member, or of a utility that SUPPLIES a chain member, stops the whole line.
* Line stops are disjoint in time per line (sampling rejects overlaps), so the
  line downtime log is additive.
* Breakdowns follow a Poisson process per asset with a mode mix; some modes have
  sensor precursors (accelerating drift over N days before the failure).
* Minor stops (5-60 min) follow a Poisson process per asset per day.
* Preventive maintenance windows are planned downtime (excluded from planned
  production time, i.e. not an availability loss).
* MES runs = one run per line per shift. planned_time = 480 - planned stops;
  run_time = planned_time - unplanned stops (exact overlaps);
  produced = run_time/60 * nominal_rate * performance; good = produced - scrap.
* Inventory: daily, end of local day, + good production - FIFO shipments.
* Orders: customer demand with mild feedback to stock; strict FIFO fulfilment by
  (due_date, order_date, order_id); no partial shipments, no early shipments.
"""
from __future__ import annotations

import heapq
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd

from .model import EquipmentSpec, ForcedFailure, LineSpec, VariantSpec

SHIFT_MIN = 480


def c_to_unit(value: np.ndarray | float, unit: str) -> np.ndarray | float:
    """Canonical -> source unit (canonical: degC, bar, mm/s, A)."""
    if unit in ("°F", "degF", "F"):
        return value * 9.0 / 5.0 + 32.0
    if unit in ("psi",):
        return value * 14.5037738
    if unit in ("MPa",):
        return value / 10.0
    return value


def unit_to_c(value: np.ndarray | float, unit: str) -> np.ndarray | float:
    if unit in ("°F", "degF", "F"):
        return (value - 32.0) * 5.0 / 9.0
    if unit in ("psi",):
        return value / 14.5037738
    if unit in ("MPa",):
        return value * 10.0
    return value


@dataclass
class SimState:
    spec: VariantSpec
    origin_utc: datetime
    n_minutes: int
    sites: pd.DataFrame
    lines: pd.DataFrame
    equipment: pd.DataFrame
    dependencies: pd.DataFrame
    components: pd.DataFrame
    sensors: pd.DataFrame
    operators: pd.DataFrame
    products: pd.DataFrame
    customers: pd.DataFrame
    downtime: pd.DataFrame
    work_orders: pd.DataFrame
    runs: pd.DataFrame
    inspections: pd.DataFrame
    inventory: pd.DataFrame
    orders: pd.DataFrame
    finance: pd.DataFrame
    sensor_readings: pd.DataFrame
    precursors: list[dict[str, Any]]
    failures: pd.DataFrame
    scenario_info: dict[str, Any] = field(default_factory=dict)
    issues: list[dict[str, Any]] = field(default_factory=list)
    counterfactual: dict[str, Any] = field(default_factory=dict)


class Simulator:
    def __init__(self, spec: VariantSpec):
        self.spec = spec
        self.rng = np.random.default_rng(spec.seed)
        self.cost_scale = float(spec.extra.get("cost_scale", 1.0))
        self.days: list[date] = [d.date() for d in pd.date_range(spec.start, spec.end, freq="D")]
        starts = [datetime.combine(spec.start, datetime.min.time()) - timedelta(hours=s.tz_offset_h) for s in spec.sites]
        ends = [datetime.combine(spec.end + timedelta(days=1), datetime.min.time()) - timedelta(hours=s.tz_offset_h)
                for s in spec.sites]
        self.origin = min(starts)
        self.n_min = int((max(ends) - self.origin).total_seconds() // 60)
        self.prod_lines = [ln for ln in spec.lines if not ln.is_utility]
        # minute-resolution occupancy per line: 0 free, 1 planned stop, 2 unplanned stop
        self.occ: dict[str, np.ndarray] = {ln.line_id: np.zeros(self.n_min, dtype=np.int8) for ln in spec.lines}
        # equipment own downtime (for sensors of utilities)
        self.eq_down: dict[str, np.ndarray] = {e.equipment_id: np.zeros(self.n_min, dtype=np.int8) for e in spec.equipment}
        self.events: list[dict[str, Any]] = []     # line-level stop rows
        self.failures: list[dict[str, Any]] = []   # equipment failures (one per breakdown)
        self.wos: list[dict[str, Any]] = []
        self.precursors: list[dict[str, Any]] = []
        self.issues: list[dict[str, Any]] = []

    # ------------------------------------------------------------------ utils
    def m(self, t_utc: datetime) -> int:
        return int((t_utc - self.origin).total_seconds() // 60)

    def t(self, minute: int) -> datetime:
        return self.origin + timedelta(minutes=int(minute))

    def site_bounds(self, site_id: str) -> tuple[int, int]:
        s = self.spec.site(site_id)
        a = datetime.combine(self.spec.start, datetime.min.time()) - timedelta(hours=s.tz_offset_h)
        b = datetime.combine(self.spec.end + timedelta(days=1), datetime.min.time()) - timedelta(hours=s.tz_offset_h)
        return self.m(a), self.m(b)

    def to_utc(self, local: datetime, site_id: str) -> datetime:
        return local - timedelta(hours=self.spec.site(site_id).tz_offset_h)

    def affected_lines(self, eq: EquipmentSpec) -> list[str]:
        line = self.spec.line(eq.line_id)
        if line.is_utility:
            out: list[str] = []
            for c in eq.supplies:
                lid = self.spec.eq(c).line_id
                if lid not in out:
                    out.append(lid)
            return out
        return [eq.line_id]

    def is_free(self, lines: list[str], a: int, b: int) -> bool:
        if a < 0 or b > self.n_min or b <= a:
            return False
        return all(not self.occ[lid][a:b].any() for lid in lines)

    # ------------------------------------------------------------ book events
    def book_stop(self, eq: EquipmentSpec, a: int, b: int, *, kind: str, category: str, reason_code: str,
                  description: str | None = None, failure_key: int | None = None, scenario: str | None = None,
                  lines: list[str] | None = None) -> None:
        lines = lines if lines is not None else self.affected_lines(eq)
        val = 1 if category == "planned" else 2
        for lid in lines:
            self.occ[lid][a:b] = val
            self.events.append(dict(
                line_id=lid, equipment_id=eq.equipment_id, start=self.t(a), end=self.t(b), duration_min=b - a,
                category=category, reason_code=reason_code, kind=kind, description=description,
                failure_key=failure_key, scenario=scenario, a=a, b=b,
            ))
        self.eq_down[eq.equipment_id][a:b] = 1

    def add_failure(self, eq: EquipmentSpec, a: int, b: int, mode: str, component: str, reason_code: str, *,
                    scenario: str | None = None, description: str | None = None, wo_notes: str | None = None,
                    documented_cause: str | None = None, precursor: str | None = None, precursor_days: float = 3.0,
                    precursor_gain: float = 2.5, parts_cost: float | None = None, severity: str = "high") -> int:
        key = len(self.failures)
        self.failures.append(dict(
            failure_key=key, equipment_id=eq.equipment_id, component_id=f"{eq.equipment_id}-{component}",
            failure_mode=mode, start=self.t(a), end=self.t(b), duration_min=b - a, scenario=scenario,
            reason_code=reason_code, documented_cause=documented_cause, severity=severity,
        ))
        self.book_stop(eq, a, b, kind="failure", category="unplanned", reason_code=reason_code,
                       description=description or mode, failure_key=key, scenario=scenario)
        if precursor:
            self.precursors.append(dict(equipment_id=eq.equipment_id, measure=precursor, t_fail=self.t(a),
                                        days=precursor_days, gain=precursor_gain, scenario=scenario, failure_key=key))
        # corrective work order
        rng = self.rng
        created = a + int(rng.integers(2, 11))
        started = created + int(rng.integers(5, 31))
        completed = b - int(rng.integers(5, 16))
        if completed <= started + 10:
            completed = started + 10
        crew = 1 if (b - a) < 120 else 2
        labor = round(max(0.5, (completed - started) / 60.0 * crew) * 2) / 2
        if parts_cost is None:
            fm = next((f for f in eq.failure_modes if f.mode == mode), None)
            lo, hi = fm.parts_cost if fm else (100.0, 600.0)
            parts_cost = round(float(rng.uniform(lo, hi)) * self.cost_scale, 2)
        self.wos.append(dict(
            equipment_id=eq.equipment_id, wo_type="corrective", priority="P1" if severity in ("high", "critical") else "P2",
            created=self.t(created), started=self.t(started), completed=self.t(completed),
            technician=str(rng.choice(self.spec.technicians)), labor_hours=labor, parts_cost=parts_cost,
            failure_mode=mode, component_id=f"{eq.equipment_id}-{component}", notes=wo_notes,
            failure_key=key, scenario=scenario,
        ))
        return key

    # -------------------------------------------------------------- the model
    def run(self) -> SimState:
        spec = self.spec
        sc = spec.scenarios
        # 1. forced scenario failures (fixed times)
        for ff in sc.forced:
            eq = spec.eq(ff.equipment_id)
            site_id = spec.site_of_eq(eq.equipment_id).site_id
            a = self.m(self.to_utc(ff.start_local, site_id))
            b = a + ff.duration_min
            if not self.is_free(self.affected_lines(eq), a, b):
                raise RuntimeError(f"forced failure {ff.sid} overlaps another event")
            self.add_failure(eq, a, b, ff.mode, ff.component, ff.reason_code, scenario=ff.sid,
                             description=ff.description, wo_notes=ff.wo_notes, documented_cause=ff.documented_cause,
                             precursor=ff.precursor, precursor_days=ff.precursor_days,
                             precursor_gain=ff.precursor_gain, parts_cost=ff.parts_cost, severity="critical")
        # 2. planned maintenance windows
        self._plan_pm()
        # 3. recurring failure mode
        for rf in sc.recurring:
            self._recurring(rf)
        # 4. random breakdowns
        for eq in spec.equipment:
            self._random_failures(eq)
        # 5. minor stops
        for eq in spec.equipment:
            self._minor_stops(eq)
        # 6. utility inspections (no downtime)
        self._utility_inspections()

        runs = self._production_runs()
        inspections = self._inspections(runs)
        orders, inventory, cf = self._orders_and_inventory(runs)
        downtime = self._downtime_frame()
        wos = self._wo_frame()
        sensors_df, readings = self._sensors()
        state = SimState(
            spec=spec, origin_utc=self.origin, n_minutes=self.n_min,
            sites=self._sites_frame(), lines=self._lines_frame(), equipment=self._equipment_frame(),
            dependencies=self._dependency_frame(), components=self._components_frame(), sensors=sensors_df,
            operators=self.operators, products=self._products_frame(), customers=self._customers_frame(),
            downtime=downtime, work_orders=wos, runs=runs, inspections=inspections, inventory=inventory,
            orders=orders, finance=pd.DataFrame(spec.finance), sensor_readings=readings,
            precursors=self.precursors, failures=self.failure_df, issues=self.issues, counterfactual=cf,
        )
        return state

    # ............................................................. PM windows
    def _plan_pm(self) -> None:
        spec = self.spec
        for ln in self.prod_lines:
            site = spec.site(ln.site_id)
            eq = spec.eq(ln.pm_asset) if ln.pm_asset else next(e for e in spec.equipment if e.line_id == ln.line_id)
            for i, d in enumerate(self.days):
                if (i - ln.pm_offset_days) % ln.pm_interval_days != 0 or i < ln.pm_offset_days:
                    continue
                local = datetime.combine(d, datetime.min.time()) + timedelta(hours=ln.pm_start_hour)
                a = self.m(local - timedelta(hours=site.tz_offset_h))
                b = a + int(ln.pm_hours * 60)
                if not self.is_free([ln.line_id], a, b):
                    continue
                self.book_stop(eq, a, b, kind="pm", category="planned", reason_code="PM", lines=[ln.line_id])
                created = a - 2 * 24 * 60
                self.wos.append(dict(
                    equipment_id=eq.equipment_id, wo_type="preventive", priority="P3",
                    created=self.t(created), started=self.t(a + 5), completed=self.t(b - 10),
                    technician=str(self.rng.choice(spec.technicians)),
                    labor_hours=round(ln.pm_hours * 2 * 2) / 2,
                    parts_cost=round(float(self.rng.uniform(80, 400)) * self.cost_scale, 2), failure_mode=None,
                    component_id=None,
                    notes=spec.pm_wo_asset_note or None, failure_key=None, scenario=None,
                ))

            # next PM windows just after the period: work orders already created -> open at as-of
            for i in range(len(self.days), len(self.days) + ln.pm_interval_days):
                if (i - ln.pm_offset_days) % ln.pm_interval_days != 0:
                    continue
                d = spec.start + timedelta(days=i)
                local = datetime.combine(d, datetime.min.time()) + timedelta(hours=ln.pm_start_hour)
                a = self.m(local - timedelta(hours=site.tz_offset_h))
                if a - 7 * 1440 >= self.n_min:
                    continue
                self.wos.append(dict(
                    equipment_id=eq.equipment_id, wo_type="preventive", priority="P3",
                    created=self.t(a - 7 * 1440), started=self.t(a + 5),
                    completed=self.t(a + int(ln.pm_hours * 60) - 10),
                    technician=str(self.rng.choice(spec.technicians)), labor_hours=None, parts_cost=None,
                    failure_mode=None, component_id=None, notes=spec.pm_wo_asset_note or None, failure_key=None,
                    scenario=None,
                ))

    def _recurring(self, rf) -> None:
        spec = self.spec
        eq = spec.eq(rf.equipment_id)
        site = spec.site_of_eq(eq.equipment_id)
        d = rf.first
        while d <= spec.end:
            local = datetime.combine(d, datetime.min.time()) + timedelta(minutes=int(self.rng.integers(0, 24 * 60)))
            dur = int(self.rng.integers(rf.repair_min[0], rf.repair_min[1] + 1))
            placed = False
            for _ in range(48):
                a = self.m(local - timedelta(hours=site.tz_offset_h))
                if self.is_free(self.affected_lines(eq), a, a + dur):
                    self.add_failure(eq, a, a + dur, rf.mode, rf.component, rf.reason_code, scenario=rf.sid,
                                     description=None, wo_notes=rf.wo_notes or None, documented_cause=rf.documented_cause or None,
                                     severity="medium",
                                     parts_cost=round(float(self.rng.uniform(60, 180)) * self.cost_scale, 2))
                    placed = True
                    break
                local += timedelta(minutes=37)
            if not placed:
                raise RuntimeError(f"could not place recurring failure {rf.sid} on {d}")
            d = d + timedelta(days=int(self.rng.integers(rf.interval_days[0], rf.interval_days[1] + 1)))

    def _random_failures(self, eq: EquipmentSpec) -> None:
        if not eq.failure_modes or eq.failure_rate_per_1000h <= 0:
            return
        site = self.spec.site_of_eq(eq.equipment_id)
        lo, hi = self.site_bounds(site.site_id)
        hours = (hi - lo) / 60.0
        n = int(self.rng.poisson(eq.failure_rate_per_1000h * hours / 1000.0))
        weights = np.array([f.weight for f in eq.failure_modes], dtype=float)
        weights /= weights.sum()
        protected = self._protected_windows()
        for _ in range(n):
            fm = eq.failure_modes[int(self.rng.choice(len(eq.failure_modes), p=weights))]
            dur = int(np.clip(round(fm.repair_median_min * float(np.exp(self.rng.normal(0, fm.repair_sigma)))), 45, 900))
            for _try in range(40):
                a = int(self.rng.integers(lo + 60, hi - dur - 60))
                pre = int(fm.precursor_days * 1440) if fm.precursor else 0
                if any(not (a + dur < pa or a - pre > pb) for pa, pb in protected):
                    continue
                if self.is_free(self.affected_lines(eq), a, a + dur):
                    self.add_failure(eq, a, a + dur, fm.mode, fm.component, fm.reason_code,
                                     precursor=fm.precursor, precursor_days=fm.precursor_days,
                                     precursor_gain=fm.precursor_gain, severity="high")
                    break

    def _protected_windows(self) -> list[tuple[int, int]]:
        """Keep random breakdowns away from scenario windows (precursor ramps + events) so the
        scenarios stay clean and attributable."""
        out = []
        for ff in self.spec.scenarios.forced:
            site_id = self.spec.site_of_eq(ff.equipment_id).site_id
            a = self.m(self.to_utc(ff.start_local, site_id))
            out.append((a - int((ff.precursor_days + 1) * 1440), a + ff.duration_min + 1440))
        return out

    def _minor_stops(self, eq: EquipmentSpec) -> None:
        if eq.minor_stop_per_day <= 0:
            return
        site = self.spec.site_of_eq(eq.equipment_id)
        lines = self.affected_lines(eq)
        for d in self.days:
            k = int(self.rng.poisson(eq.minor_stop_per_day))
            day0 = self.m(datetime.combine(d, datetime.min.time()) - timedelta(hours=site.tz_offset_h))
            for _ in range(k):
                dur = int(np.clip(round(eq.minor_stop_median_min * float(np.exp(self.rng.normal(0, 0.45)))), 5, 60))
                code, txt = eq.minor_reasons[int(self.rng.integers(0, len(eq.minor_reasons)))]
                for _try in range(6):
                    a = day0 + int(self.rng.integers(0, 1440 - dur))
                    if self.is_free(lines, a, a + dur):
                        self.book_stop(eq, a, a + dur, kind="minor", category="unplanned", reason_code=code,
                                       description=txt if self.rng.random() < 0.6 else None)
                        break

    def _utility_inspections(self) -> None:
        for ln in self.spec.lines:
            if not ln.is_utility:
                continue
            site = self.spec.site(ln.site_id)
            for eq in [e for e in self.spec.equipment if e.line_id == ln.line_id]:
                for d in self.days:
                    if d.day != 10:
                        continue
                    local = datetime.combine(d, datetime.min.time()) + timedelta(hours=10)
                    a = self.m(local - timedelta(hours=site.tz_offset_h))
                    self.wos.append(dict(
                        equipment_id=eq.equipment_id, wo_type="inspection", priority="P4",
                        created=self.t(a - 3 * 1440), started=self.t(a), completed=self.t(a + 60),
                        technician=str(self.rng.choice(self.spec.technicians)), labor_hours=1.0, parts_cost=0.0,
                        failure_mode=None, component_id=None, notes=None, failure_key=None, scenario=None,
                    ))

    # ......................................................... production runs
    def _build_operators(self) -> None:
        spec = self.spec
        rows = []
        rng = self.rng
        used: set[str] = set()
        self.lead: dict[tuple[str, int], str] = {}
        self.relief: dict[str, list[str]] = {}
        fmt = spec.id_formats.get("operator", "OP-{site}-{n:03d}")

        def name() -> str:
            for _ in range(200):
                nm = f"{rng.choice(spec.first_names)} {rng.choice(spec.last_names)}"
                if nm not in used:
                    used.add(nm)
                    return nm
            raise RuntimeError("name pool exhausted")

        for site in spec.sites:
            n = 0
            lines = [ln for ln in self.prod_lines if ln.site_id == site.site_id]
            for k, code in enumerate(spec.shift_codes):
                for ln in lines:
                    n += 1
                    oid = fmt.format(site=site.site_id, n=n)
                    rows.append(dict(operator_id=oid, name=name(), site_id=site.site_id, role="Line lead",
                                     shift=code))
                    self.lead[(ln.line_id, k)] = oid
            self.relief[site.site_id] = []
            for _ in range(spec.relief_operators_per_site):
                n += 1
                oid = fmt.format(site=site.site_id, n=n)
                rows.append(dict(operator_id=oid, name=name(), site_id=site.site_id, role="Relief operator",
                                 shift="Rotating"))
                self.relief[site.site_id].append(oid)
        self.operators = pd.DataFrame(rows)

    def _lots(self, ln: LineSpec) -> dict[date, tuple[str, str]]:
        spec = self.spec
        spikes = [s for s in spec.scenarios.lot_spikes if s.line_id == ln.line_id]
        out: dict[date, tuple[str, str]] = {}
        i = 0
        seq = 0
        while i < len(self.days):
            d = self.days[i]
            spike = next((s for s in spikes if s.start <= d <= s.end), None)
            if spike:
                span = (spike.end - d).days + 1
                for j in range(span):
                    out[self.days[i + j]] = (spike.lot_id, spike.supplier)
                i += span
                continue
            span = int(self.rng.integers(ln.lot_days[0], ln.lot_days[1] + 1))
            nxt = next((s.start for s in spikes if s.start > d), None)
            if nxt is not None:
                span = min(span, (nxt - d).days)
            seq += 1
            lot = f"{ln.lot_prefix}-{d:%y%m}-{seq:03d}"
            sup = str(self.rng.choice(ln.suppliers)) if ln.suppliers else ""
            for j in range(span):
                if i + j < len(self.days):
                    out[self.days[i + j]] = (lot, sup)
            i += span
        return out

    def _production_runs(self) -> pd.DataFrame:
        spec = self.spec
        self._build_operators()
        rows = []
        for ln in self.prod_lines:
            site = spec.site(ln.site_id)
            lots = self._lots(ln)
            occ = self.occ[ln.line_id]
            spikes = [s for s in spec.scenarios.lot_spikes if s.line_id == ln.line_id]
            for di, d in enumerate(self.days):
                prod = ln.products[(di // ln.block_days) % len(ln.products)]
                for k, code in enumerate(spec.shift_codes):
                    local = datetime.combine(d, datetime.min.time()) + timedelta(hours=8 * k)
                    a = self.m(local - timedelta(hours=site.tz_offset_h))
                    seg = occ[a:a + SHIFT_MIN]
                    planned_stop = int((seg == 1).sum())
                    unplanned = int((seg == 2).sum())
                    planned_time = SHIFT_MIN - planned_stop
                    run_time = planned_time - unplanned
                    perf = float(np.clip(self.rng.normal(ln.base_perf, ln.perf_sd), 0.55, 0.99))
                    produced = int(round(run_time / 60.0 * ln.nominal_rate * perf))
                    spike = next((s for s in spikes if s.start <= d <= s.end), None)
                    if spike:
                        rate = float(np.clip(spike.defect_rate * np.exp(self.rng.normal(0, 0.15)), 0, 0.5))
                    else:
                        rate = float(np.clip(ln.base_defect * np.exp(self.rng.normal(0, 0.3)), 0, 0.2))
                    scrap = int(self.rng.binomial(produced, rate)) if produced > 0 else 0
                    good = produced - scrap
                    op = self.lead[(ln.line_id, k)]
                    if self.rng.random() < 0.1:
                        op = str(self.rng.choice(self.relief[site.site_id]))
                    lot, sup = lots[d]
                    rows.append(dict(
                        line_id=ln.line_id, site_id=site.site_id, product_id=prod, shift=code, shift_index=k,
                        operator_id=op, start=self.t(a), end=self.t(a + SHIFT_MIN), local_date=d,
                        planned_time_min=planned_time, run_time_min=run_time,
                        planned_qty=int(round(planned_time / 60.0 * ln.nominal_rate * ln.target_perf)),
                        produced_qty=produced, good_qty=good, scrap_qty=scrap, defect_rate_true=rate,
                        material_lot=lot, supplier=sup, scenario=spike.sid if spike else None,
                        tz_offset_h=site.tz_offset_h,
                    ))
        runs = pd.DataFrame(rows).sort_values(["start", "line_id"], kind="stable").reset_index(drop=True)
        fmt_run = spec.id_formats.get("run", "RUN-{n:06d}")
        fmt_batch = spec.id_formats.get("batch", "B{d:%y%m%d}-{line}{shift}")
        runs["run_id"] = [fmt_run.format(n=i + 1) for i in range(len(runs))]
        runs["batch_id"] = [
            fmt_batch.format(d=r.local_date, line=spec.line(r.line_id).line_id.split("-")[-1], shift=r.shift,
                             site=r.site_id)
            for r in runs.itertuples()
        ]
        return runs

    def _inspections(self, runs: pd.DataFrame) -> pd.DataFrame:
        spec = self.spec
        rows = []
        spikes = {s.line_id: s for s in spec.scenarios.lot_spikes}
        fmt = spec.id_formats.get("inspection", "QC-{n:06d}")
        n = 0
        for r in runs.itertuples():
            if r.produced_qty <= 0:
                continue
            ln = spec.line(r.line_id)
            n += 1
            sample = ln.sample_size
            defects = int(self.rng.binomial(sample, r.defect_rate_true))
            rate = defects / sample
            result = "pass" if rate < 0.04 else ("conditional" if rate < 0.08 else "fail")
            sp = spikes.get(r.line_id)
            if defects == 0:
                dtype = None
            elif sp and r.scenario == sp.sid:
                dtype = sp.defect_type
            else:
                names = [t for t, _ in ln.defect_types]
                w = np.array([x for _, x in ln.defect_types], dtype=float)
                dtype = names[int(self.rng.choice(len(names), p=w / w.sum()))]
            rows.append(dict(
                inspection_id=fmt.format(n=n), batch_id=r.batch_id, run_id=r.run_id, product_id=r.product_id,
                line_id=r.line_id, site_id=r.site_id, local_date=r.local_date, inspected_qty=sample,
                defect_qty=defects, defect_type=dtype, result=result,
                inspector=str(self.rng.choice(spec.inspectors)), scenario=r.scenario,
            ))
        return pd.DataFrame(rows)

    # ...................................................... orders/inventory
    @staticmethod
    def fulfil(orders: list[dict[str, Any]], prod: dict[date, int], days: list[date], init: int
               ) -> tuple[dict[int, date], dict[date, int]]:
        """Strict FIFO by (due, order_date, seq). Ships only on/after due date, full qty only."""
        heap = [(o["due_date"], o["order_date"], o["seq"], i) for i, o in enumerate(orders)]
        heapq.heapify(heap)
        inv = init
        ship: dict[int, date] = {}
        close: dict[date, int] = {}
        for d in days:
            inv += prod.get(d, 0)
            while heap and heap[0][0] <= d:
                i = heap[0][3]
                q = orders[i]["qty"]
                if q <= inv:
                    inv -= q
                    ship[i] = d
                    heapq.heappop(heap)
                else:
                    break
            close[d] = inv
        return ship, close

    def _make_orders(self, rng: np.random.Generator, p, created: date, total: float, seq0: int,
                     customers: list, due_fixed: date | None = None) -> list[dict[str, Any]]:
        out = []
        remaining = total
        w = np.array([c.weight for c in customers], dtype=float)
        w /= w.sum()
        seq = seq0
        while remaining > p.order_size[0] * 0.5:
            q = int(rng.integers(p.order_size[0], p.order_size[1] + 1))
            q = int(round(min(q, max(remaining, p.order_size[0])) / 10.0) * 10)
            if q <= 0:
                break
            cust = customers[int(rng.choice(len(customers), p=w))]
            if due_fixed is None:
                due = created + timedelta(days=int(rng.integers(2, 9)))
                due = max(due, self.spec.start)
                od = created
            else:
                due = due_fixed
                od = due_fixed - timedelta(days=int(rng.integers(2, 8)))
            out.append(dict(product_id=p.product_id, customer_id=cust.customer_id, qty=q, order_date=od,
                            due_date=due, unit_price=round(p.unit_price * cust.price_factor, 2), seq=seq,
                            currency=p.currency))
            seq += 1
            remaining -= q
        return out

    def _orders_and_inventory(self, runs: pd.DataFrame):
        spec = self.spec
        days = self.days
        all_orders: list[dict[str, Any]] = []
        inv_rows = []
        cf_info: dict[str, Any] = {}
        good_by = runs.groupby(["product_id", "local_date"])["good_qty"].sum()
        seq_global = 0
        self.prod_by: dict[str, dict[date, int]] = {}
        self.ss: dict[str, int] = {}
        self.init_inv: dict[str, int] = {}
        for p in spec.products:
            prod = {d: int(good_by.get((p.product_id, d), 0)) for d in days}
            self.prod_by[p.product_id] = prod
            D = sum(prod.values()) / len(days) * 0.985
            ss = int(round(p.safety_stock_days * D / 100.0) * 100)
            target = p.target_days * D
            init = int(round(target / 10.0) * 10)
            self.ss[p.product_id] = ss
            self.init_inv[p.product_id] = init
            customers = [c for c in spec.customers if c.site_id == p.site_id]
            orders: list[dict[str, Any]] = []
            # initial backlog created during the week before the period
            for k in range(7, 0, -1):
                created = spec.start - timedelta(days=k)
                tot = D * float(np.exp(self.rng.normal(0, 0.1)))
                new = self._make_orders(self.rng, p, created, tot, seq_global, customers)
                seq_global += len(new)
                orders.extend(new)
            # day loop with feedback from stock (hidden mechanism keeping stock realistic)
            heap = [(o["due_date"], o["order_date"], o["seq"], i) for i, o in enumerate(orders)]
            heapq.heapify(heap)
            inv = init
            for d in days:
                inv += prod[d]
                while heap and heap[0][0] <= d:
                    i = heap[0][3]
                    if orders[i]["qty"] <= inv:
                        inv -= orders[i]["qty"]
                        heapq.heappop(heap)
                    else:
                        break
                if d >= spec.as_of:
                    continue
                f = float(np.clip(1.0 + 0.45 * (inv - target) / max(target, 1.0), 0.55, 1.45))
                tot = D * f * float(np.exp(self.rng.normal(0, 0.12)))
                new = self._make_orders(self.rng, p, d, tot, seq_global, customers)
                seq_global += len(new)
                for o in new:
                    orders.append(o)
                    heapq.heappush(heap, (o["due_date"], o["order_date"], o["seq"], len(orders) - 1))
            all_orders.extend(orders)

        # shortage shaping for headline scenarios
        for ff in spec.scenarios.forced:
            if ff.shortage:
                all_orders, info = self._shape_shortage(ff, runs, all_orders)
                cf_info[ff.sid] = info

        # final fulfilment & ids
        all_orders.sort(key=lambda o: (o["order_date"], o["seq"]))
        fmt = spec.id_formats.get("order", "SO-{n:06d}")
        for n, o in enumerate(all_orders):
            o["order_id"] = fmt.format(n=n + 1)
        ship_all: dict[str, date | None] = {}
        for p in spec.products:
            po = [o for o in all_orders if o["product_id"] == p.product_id]
            prod = self.prod_by[p.product_id]
            ship, close = self.fulfil(po, prod, days, self.init_inv[p.product_id])
            for i, o in enumerate(po):
                ship_all[o["order_id"]] = ship.get(i)
            for d in days:
                inv_rows.append(dict(snapshot_date=d, product_id=p.product_id, warehouse=spec.site(p.site_id).warehouse,
                                     on_hand_qty=close[d], safety_stock=self.ss[p.product_id], uom=p.uom,
                                     site_id=p.site_id))
        odf = pd.DataFrame(all_orders)
        odf["ship_date"] = odf["order_id"].map(ship_all)
        odf["uom"] = odf["product_id"].map({p.product_id: p.uom for p in spec.products})

        def status(r) -> str:
            if r.ship_date is not None and not pd.isna(r.ship_date):
                return "shipped"
            return "backorder" if r.due_date <= spec.as_of else "open"

        odf["status"] = [status(r) for r in odf.itertuples()]
        odf["site_id"] = odf["product_id"].map({p.product_id: p.site_id for p in spec.products})
        for sid, info in cf_info.items():
            seqs = set(info.pop("attributed_seqs"))
            info["attributed_order_ids"] = sorted(odf.loc[odf["seq"].isin(seqs), "order_id"].tolist())
        return odf, pd.DataFrame(inv_rows), cf_info

    def _lost_good(self, ff: ForcedFailure, runs: pd.DataFrame) -> tuple[dict[str, dict[date, int]], list[dict]]:
        """Good units lost per product/day because of the failure: for each affected run,
        overlap_minutes * good_qty / run_time_min (the run's own good-output rate)."""
        spec = self.spec
        eq = spec.eq(ff.equipment_id)
        site_id = spec.site_of_eq(eq.equipment_id).site_id
        a = self.m(self.to_utc(ff.start_local, site_id))
        b = a + ff.duration_min
        lost: dict[str, dict[date, int]] = {}
        detail = []
        for r in runs[runs.line_id.isin(self.affected_lines(eq))].itertuples():
            ra, rb = self.m(r.start), self.m(r.end)
            ov = max(0, min(b, rb) - max(a, ra))
            if ov <= 0:
                continue
            if r.run_time_min > 0:
                rate = r.good_qty / r.run_time_min
            else:
                ln = spec.line(r.line_id)
                rate = ln.nominal_rate / 60.0 * ln.base_perf * (1 - ln.base_defect)
            units = int(round(ov * rate))
            lost.setdefault(r.product_id, {}).setdefault(r.local_date, 0)
            lost[r.product_id][r.local_date] += units
            detail.append(dict(run_id=r.run_id, line_id=r.line_id, product_id=r.product_id, overlap_min=ov,
                               run_time_min=r.run_time_min, good_qty=r.good_qty, lost_good_units=units))
        return lost, detail

    def _late_set(self, orders: list[dict], ship: dict[int, date]) -> set[int]:
        out = set()
        for i, o in enumerate(orders):
            if o["due_date"] > self.spec.as_of:
                continue
            s = ship.get(i)
            if s is None or s > o["due_date"]:
                out.add(o["seq"])
        return out

    def _shape_shortage(self, ff: ForcedFailure, runs: pd.DataFrame, all_orders: list[dict]):
        """Shape the order book around the headline failure (event day E) so that
        (a) without the failure every order due in the window would ship on time, and
        (b) with the failure the product drops below safety stock on E (it was >= safety stock on E-1)
            and 2..8 orders become late, at least one of them due on E.
        Totals are constructed from the stock balance and then verified by re-running the FIFO
        fulfilment for both worlds. This is a property of the synthetic *world*, decided before
        any file is written; the ground truth is read back from the resulting state."""
        spec = self.spec
        lost, detail = self._lost_good(ff, runs)
        pid = max(lost, key=lambda k: sum(lost[k].values()))
        p = spec.product(pid)
        E = ff.start_local.date()
        Em1, Ep1 = E - timedelta(days=1), E + timedelta(days=1)
        window = [d for d in (Em1, E, Ep1) if spec.start <= d <= spec.as_of]
        prod = self.prod_by[pid]
        prod_cf = dict(prod)
        for d, u in lost[pid].items():
            prod_cf[d] = prod_cf.get(d, 0) + u
        L = sum(lost[pid].values())
        ss = self.ss[pid]
        init = self.init_inv[pid]
        keep = [o for o in all_orders if not (o["product_id"] == pid and o["due_date"] in window)]
        others = [o for o in keep if o["product_id"] == pid]
        customers = [c for c in spec.customers if c.site_id == p.site_id]
        base_seq = max(o["seq"] for o in all_orders) + 1
        _, close0 = self.fulfil(others, prod, self.days, init)
        before = close0[Em1 - timedelta(days=1)]
        for k in range(20000):
            rng = np.random.default_rng([spec.seed, 7919, k])
            A = ss * float(rng.uniform(1.02, 1.6))
            tot = {Em1: max(0.0, before + prod.get(Em1, 0) - A)}
            T = L * float(rng.uniform(0.2, 0.6)) if Ep1 in window else 0.0
            tot[E] = A + prod.get(E, 0) + float(rng.uniform(0.1, 0.9)) * max(L - T, 0.0)
            if Ep1 in window:
                tot[Ep1] = T + prod.get(Ep1, 0) * float(rng.uniform(0.8, 1.0))
            new = []
            seq = base_seq
            for d in window:
                made = self._make_orders(rng, p, d, tot[d], seq, customers, due_fixed=d)
                seq += len(made)
                new.extend(made)
            po = others + new
            ship_a, close_a = self.fulfil(po, prod, self.days, init)
            ship_c, close_c = self.fulfil(po, prod_cf, self.days, init)
            if not (close_a[Em1] >= ss and close_a[E] < ss):
                continue
            late_a = self._late_set(po, ship_a)
            late_c = self._late_set(po, ship_c)
            attributed = late_a - late_c
            in_window_cf = {o["seq"] for o in po if o["due_date"] in window} & late_c
            if len(attributed) < 2 or len(attributed) > 8 or in_window_cf or not late_c <= late_a:
                continue
            if not any(o["due_date"] <= E for o in po if o["seq"] in attributed):
                continue
            info = dict(
                product_id=pid, event_local_date=E.isoformat(), window_due_dates=[d.isoformat() for d in window],
                lost_good_by_day={d.isoformat(): u for d, u in lost[pid].items()}, lost_detail=detail,
                safety_stock=ss, close_actual={d.isoformat(): close_a[d] for d in window},
                close_counterfactual={d.isoformat(): close_c[d] for d in window},
                attributed_seqs=sorted(attributed), late_counterfactual_count=len(late_c), trial=k,
            )
            return keep + new, info
        raise RuntimeError(f"could not shape shortage for {ff.sid}")

    # ............................................................... frames
    def _downtime_frame(self) -> pd.DataFrame:
        spec = self.spec
        df = pd.DataFrame(self.events).sort_values(["start", "line_id"], kind="stable").reset_index(drop=True)
        df["site_id"] = df["line_id"].map(lambda x: spec.line(x).site_id)
        df["tz_offset_h"] = df["site_id"].map(lambda x: spec.site(x).tz_offset_h)
        fmt = spec.id_formats.get("downtime", "DT-{site}-{n:05d}")
        ids = []
        counters: dict[str, int] = {}
        for r in df.itertuples():
            counters[r.site_id] = counters.get(r.site_id, 0) + 1
            ids.append(fmt.format(site=r.site_id, n=counters[r.site_id]))
        df["downtime_id"] = ids
        return df

    def _wo_frame(self) -> pd.DataFrame:
        spec = self.spec
        df = pd.DataFrame(self.wos).sort_values(["created", "equipment_id"], kind="stable").reset_index(drop=True)
        fmt = spec.id_formats.get("wo", "WO-{n:05d}")
        df["wo_id"] = [fmt.format(n=i + 1) for i in range(len(df))]
        df["site_id"] = df["equipment_id"].map(lambda x: spec.site_of_eq(x).site_id)
        df["tz_offset_h"] = df["site_id"].map(lambda x: spec.site(x).tz_offset_h)
        # status as of the end of the as-of day; WOs not finished by then are open
        end_utc = {s.site_id: datetime.combine(spec.as_of + timedelta(days=1), datetime.min.time())
                   - timedelta(hours=s.tz_offset_h) for s in spec.sites}
        status, comp, started = [], [], []
        for r in df.itertuples():
            lim = end_utc[r.site_id]
            if r.completed is not None and r.completed <= lim:
                status.append("completed")
                comp.append(r.completed)
                started.append(r.started)
            elif r.started is not None and r.started <= lim:
                status.append("in_progress")
                comp.append(None)
                started.append(r.started)
            else:
                status.append("open")
                comp.append(None)
                started.append(None)
        df["status"] = status
        df["completed_true"] = df["completed"]
        df["completed"] = comp
        df["started"] = started
        df["completion_blanked"] = False
        df["scenario_missing"] = None
        # S6: completed work orders whose completion timestamp is missing in the export
        for md in spec.scenarios.missing:
            cand = df[(df.status == "completed") & df.scenario.isna()
                      & df.wo_type.isin(["corrective", "preventive"])].index.to_numpy()
            pick = self.rng.choice(cand, size=md.wo_missing_completion, replace=False)
            df.loc[sorted(pick), "completion_blanked"] = True
            df.loc[sorted(pick), "scenario_missing"] = md.sid
        # link failures
        fdf = pd.DataFrame(self.failures)
        fmt_f = spec.id_formats.get("failure", "FL-{n:05d}")
        fk = df[df["failure_key"].notna()]
        key_to_wo = {int(k): w for k, w in zip(fk["failure_key"], fk["wo_id"])}
        fdf["wo_id"] = [key_to_wo.get(int(k)) for k in fdf["failure_key"]]
        fdf = fdf.sort_values("start", kind="stable").reset_index(drop=True)
        fdf["failure_id"] = [fmt_f.format(n=i + 1) for i in range(len(fdf))]
        self.failure_df = fdf
        k2f = {int(k): f for k, f in zip(fdf["failure_key"], fdf["failure_id"])}
        df["failure_id"] = [k2f.get(int(k)) if pd.notna(k) else None for k in df["failure_key"]]
        return df

    def _sites_frame(self) -> pd.DataFrame:
        return pd.DataFrame([dict(site_id=s.site_id, name=s.name, enterprise=s.enterprise, city=s.city,
                                  country=s.country, timezone=s.tz_name, tz_offset_h=s.tz_offset_h)
                             for s in self.spec.sites])

    def _lines_frame(self) -> pd.DataFrame:
        return pd.DataFrame([dict(line_id=ln.line_id, site_id=ln.site_id, name=ln.name, product_family=ln.family,
                                  nominal_rate_per_hour=ln.nominal_rate, shifts_per_day=0 if ln.is_utility else 3,
                                  mes_code=ln.mes_code, aliases=", ".join(ln.aliases), is_utility=ln.is_utility)
                             for ln in self.spec.lines])

    def _equipment_frame(self) -> pd.DataFrame:
        spec = self.spec
        return pd.DataFrame([dict(
            equipment_id=e.equipment_id, line_id=e.line_id, site_id=spec.site_of_eq(e.equipment_id).site_id,
            name=e.name, equipment_type=e.eq_type, manufacturer=e.manufacturer, model=e.model,
            criticality=e.criticality, install_date=e.install_date, process_step=e.step, rated_rate=e.rated_rate,
            aliases=", ".join(e.registry_aliases), cmms_code=e.cmms_code, local_name=e.local_name,
            local_code=e.local_code,
        ) for e in spec.equipment])

    def _dependency_frame(self) -> pd.DataFrame:
        rows = []
        for ln in self.prod_lines:
            chain = sorted([e for e in self.spec.equipment if e.line_id == ln.line_id], key=lambda e: e.step or 0)
            for x, y in zip(chain, chain[1:]):
                rows.append(dict(from_equipment_id=x.equipment_id, to_equipment_id=y.equipment_id,
                                 dependency_type="feeds"))
        for e in self.spec.equipment:
            for c in e.supplies:
                rows.append(dict(from_equipment_id=e.equipment_id, to_equipment_id=c,
                                 dependency_type="supplies_utility"))
        return pd.DataFrame(rows)

    def _components_frame(self) -> pd.DataFrame:
        rows = []
        for e in self.spec.equipment:
            for suf, nm, typ in e.components:
                rows.append(dict(component_id=f"{e.equipment_id}-{suf}", equipment_id=e.equipment_id, name=nm,
                                 component_type=typ))
        return pd.DataFrame(rows)

    def _products_frame(self) -> pd.DataFrame:
        return pd.DataFrame([dict(product_id=p.product_id, name=p.name, family=p.family, uom=p.uom,
                                  unit_price=p.unit_price, unit_cost=p.unit_cost, currency=p.currency,
                                  site_id=p.site_id, line_id=p.line_id) for p in self.spec.products])

    def _customers_frame(self) -> pd.DataFrame:
        return pd.DataFrame([dict(customer_id=c.customer_id, name=c.name, segment=c.segment, city=c.city,
                                  country=c.country, site_id=c.site_id) for c in self.spec.customers])

    # ............................................................... sensors
    def _sensors(self) -> tuple[pd.DataFrame, pd.DataFrame]:
        spec = self.spec
        n_h = self.n_min // 60
        hours = pd.date_range(self.origin, periods=n_h, freq="h")
        sens_rows = []
        frames = []
        line_down = {lid: (occ > 0).reshape(n_h, 60).mean(axis=1) for lid, occ in self.occ.items()}
        for e in spec.equipment:
            if not e.sensors:
                continue
            site = spec.site_of_eq(e.equipment_id)
            lo, hi = self.site_bounds(site.site_id)
            line = spec.line(e.line_id)
            if line.is_utility:
                down = self.eq_down[e.equipment_id].reshape(n_h, 60).mean(axis=1)
            else:
                down = line_down[e.line_id]
            running = 1.0 - down
            local = hours + pd.Timedelta(hours=site.tz_offset_h)
            hod = local.hour.to_numpy()
            doy = local.dayofyear.to_numpy()
            for s in e.sensors:
                sid = f"{e.equipment_id}-{s.suffix}"
                lim = (lambda x: None if x is None else round(float(c_to_unit(x, s.source_unit)), 1))
                sens_rows.append(dict(sensor_id=sid, equipment_id=e.equipment_id, measure=s.measure,
                                      unit=s.source_unit, normal_min=lim(s.normal_min), normal_max=lim(s.normal_max),
                                      normal_min_c=s.normal_min, normal_max_c=s.normal_max, site_id=site.site_id))
                v = s.base + self.rng.normal(0, s.noise, n_h)
                if s.daily_amp:
                    v = v + s.daily_amp * np.sin(2 * np.pi * (hod - 9) / 24.0)
                if s.seasonal_amp:
                    v = v + s.seasonal_amp * np.cos(2 * np.pi * (doy - 200) / 365.0)
                for p in self.precursors:
                    if p["equipment_id"] != e.equipment_id or p["measure"] != s.measure:
                        continue
                    tf = pd.Timestamp(p["t_fail"])
                    t0 = tf - pd.Timedelta(days=p["days"])
                    hrs = hours.to_numpy()
                    mask = (hrs >= t0.to_datetime64()) & (hrs < tf.to_datetime64())
                    frac = ((hrs[mask] - t0.to_datetime64()) / np.timedelta64(1, "h")) / (p["days"] * 24.0)
                    v[mask] = v[mask] + (p["gain"] - 1.0) * s.base * frac ** 2
                if s.idle is not None:
                    v = s.idle + (v - s.idle) * running + self.rng.normal(0, s.noise * 0.3, n_h) * (1 - running)
                v_src = np.round(c_to_unit(v, s.source_unit), 2)
                mask_site = np.zeros(n_h, dtype=bool)
                mask_site[lo // 60:hi // 60] = True
                frames.append(pd.DataFrame(dict(sensor_id=sid, ts=hours[mask_site], value=v_src[mask_site],
                                                unit=s.source_unit, site_id=site.site_id,
                                                equipment_id=e.equipment_id, measure=s.measure)))
        readings = pd.concat(frames, ignore_index=True)
        readings["glitch"] = False
        readings["in_gap"] = False
        for md in spec.scenarios.missing:
            gap = (readings.site_id == md.sensor_gap_site) & (readings.ts >= md.sensor_gap_start_utc) & (
                readings.ts < md.sensor_gap_end_utc)
            readings.loc[gap, "in_gap"] = True
        # glitches (impossible values) away from scenario windows
        protected = []
        for p in self.precursors:
            if p["scenario"]:
                protected.append((pd.Timestamp(p["t_fail"]) - pd.Timedelta(days=p["days"] + 2),
                                  pd.Timestamp(p["t_fail"]) + pd.Timedelta(days=2)))
        cand = readings.index[~readings.in_gap].to_numpy()
        picks: list[int] = []
        while len(picks) < spec.sensor_glitches:
            i = int(self.rng.choice(cand))
            ts = readings.at[i, "ts"]
            if i in picks or any(a <= ts <= b for a, b in protected):
                continue
            picks.append(i)
        readings.loc[picks, "glitch"] = True
        readings.loc[picks, "value"] = 9999.0
        return pd.DataFrame(sens_rows), readings


def simulate(spec: VariantSpec) -> SimState:
    return Simulator(spec).run()
