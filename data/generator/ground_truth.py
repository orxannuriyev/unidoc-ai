"""Ground truth computed from the SIMULATION STATE (never from rendered files, never with backend code).

Outputs (in ``<variant>/ground_truth/``):
  * ``scenarios.json``        injected scenarios with causal chains, entities, expected impacts, evidence locators
  * ``facts.json``            atomic, machine-checkable facts (kind + params + value + formula)
  * ``entity_alias_truth.json`` every raw identifier string -> canonical id (ambiguous ones flagged)
  * ``data_issues.json``      every injected data issue with file/sheet/row
  * ``conventions.json``      processing conventions + file dialects needed to reproduce the facts

Fact values are the numbers a correct system should obtain from the RAW FILES when it follows the
stated conventions (dedupe exact duplicates, UTC/unit normalisation, KPI formulas, exclusion of
sentinel values, missing completion timestamps excluded).  Where the "true world" value differs
(e.g. a completion timestamp that exists in reality but is missing in the export) it is given in
``alt_values.simulation_truth``.
"""
from __future__ import annotations

import dataclasses
from collections import defaultdict
from datetime import date, datetime, timedelta
from typing import Any

import numpy as np
import pandas as pd

from .model import VariantSpec
from .sim import SimState, unit_to_c
from .writers import Writer

KPI_DEF = {
    "availability": "sum(run_time_min) / sum(planned_time_min)",
    "performance": "sum(produced_qty) / sum(run_time_min/60 * nominal_rate_per_hour)",
    "quality": "sum(good_qty) / sum(produced_qty)",
    "oee": "availability * performance * quality (each aggregated as ratio of sums over the runs in scope)",
}


def r4(x: float) -> float:
    return float(round(float(x), 6))


class GroundTruth:
    def __init__(self, st: SimState, w: Writer):
        self.st, self.w = st, w
        self.spec: VariantSpec = st.spec
        self.facts: list[dict[str, Any]] = []
        spec = self.spec
        self.off = {s.site_id: s.tz_offset_h for s in spec.sites}
        self.prod_lines = [ln for ln in spec.lines if not ln.is_utility]
        runs = st.runs.copy()
        runs["month"] = runs.local_date.map(lambda d: f"{d:%Y-%m}")
        runs["month_utc"] = runs.start.map(lambda d: f"{d:%Y-%m}")
        self.runs = runs
        dt = st.downtime.copy()
        dt["local_start"] = [r.start + timedelta(hours=int(r.tz_offset_h)) for r in dt.itertuples()]
        dt["local_date"] = dt.local_start.map(lambda x: x.date())
        dt["utc_date"] = dt.start.map(lambda x: x.date())
        dt["month"] = dt.local_date.map(lambda d: f"{d:%Y-%m}")
        dt["month_utc"] = dt.utc_date.map(lambda d: f"{d:%Y-%m}")
        self.dt = dt
        self.months = sorted(runs.month.unique())
        self.period_hours = (spec.end - spec.start).days * 24 + 24

    # ------------------------------------------------------------------ util
    def add(self, kind: str, params: dict[str, Any], value: Any, *, unit: str | None = None, formula: str = "",
            category: str = "", scenario: str | None = None, tolerance: float | None = None, files: list[str] = (),
            alt: dict[str, Any] | None = None, evidence: list[dict[str, Any]] | None = None,
            verify: bool = True, note: str = "", question: str = "") -> str:
        fid = f"F{len(self.facts) + 1:03d}"
        if isinstance(value, float):
            value = r4(value)
        self.facts.append(dict(
            id=fid, category=category or kind, kind=kind, params=params, value=value, unit=unit, formula=formula,
            tolerance=tolerance, scenario=scenario, source_files=list(files), alt_values=alt or {},
            evidence=evidence or [], verifiable_by_script=verify, note=note, question_hint=question,
        ))
        return fid

    def file_of(self, dataset: str) -> list[str]:
        return sorted({fs.file + (f"#{fs.sheet}" if fs.sheet else "") for fs in self.spec.files
                       if fs.dataset == dataset})

    def loc(self, dataset: str, key: str) -> list[dict[str, Any]]:
        return list(self.w.locators.get(dataset, {}).get(str(key), []))

    def sensor_loc(self, sensor_id: str, ts: datetime) -> dict[str, Any] | None:
        r = self.st.sensor_readings
        kept = r[~r.in_gap].reset_index(drop=True)
        m = kept.index[(kept.sensor_id == sensor_id) & (kept.ts == pd.Timestamp(ts))]
        if len(m) == 0:
            return None
        fs = next(f for f in self.spec.files if f.dataset == "sensor_reading")
        return dict(file=fs.file, row=int(m[0]) + 1, row_index=int(m[0]), sensor=sensor_id, ts=str(ts))

    def kpis(self, runs: pd.DataFrame, line_id: str) -> dict[str, float]:
        nom = self.spec.line(line_id).nominal_rate
        pl, rt = runs.planned_time_min.sum(), runs.run_time_min.sum()
        pr, gd = runs.produced_qty.sum(), runs.good_qty.sum()
        a = rt / pl if pl else float("nan")
        p = pr / (rt / 60.0 * nom) if rt else float("nan")
        q = gd / pr if pr else float("nan")
        return dict(availability=a, performance=p, quality=q, oee=a * p * q)

    def finance(self, parameter: str, scope_candidates: list[str]) -> dict[str, Any] | None:
        f = self.st.finance
        for sc in scope_candidates:
            m = f[(f.parameter == parameter) & (f.scope == sc)]
            if len(m):
                r = m.iloc[0]
                return dict(value=float(r.value), unit=r.unit, scope=sc, key=f"{parameter}@{sc}")
        return None

    def line_scopes(self, line_id: str) -> list[str]:
        ln = self.spec.line(line_id)
        return [x for x in [ln.line_id, ln.mes_code, *ln.aliases, ln.name] if x]

    def site_scopes(self, site_id: str) -> list[str]:
        s = self.spec.site(site_id)
        return [s.site_id, *s.aliases, s.name, "*"]

    def late_orders(self, o: pd.DataFrame) -> pd.DataFrame:
        a = self.spec.as_of
        return o[(o.due_date <= a) & (o.ship_date.isna() | (o.ship_date.map(lambda x: x if x else a) > o.due_date))]

    # ------------------------------------------------------------------ facts
    def build_facts(self) -> None:
        spec, st = self.spec, self.st
        mes = self.file_of("production_run")
        dtf = self.file_of("downtime")
        # 1. monthly KPIs
        for ln in self.prod_lines:
            for mth in self.months:
                k_loc = self.kpis(self.runs[(self.runs.line_id == ln.line_id) & (self.runs.month == mth)], ln.line_id)
                k_utc = self.kpis(self.runs[(self.runs.line_id == ln.line_id) & (self.runs.month_utc == mth)],
                                  ln.line_id)
                for metric in ("oee", "availability", "performance", "quality"):
                    self.add("kpi_month", dict(line_id=ln.line_id, month=mth, metric=metric, basis="local"),
                             k_loc[metric], unit="ratio", formula=KPI_DEF[metric], category="kpi", tolerance=5e-4,
                             files=mes + ["asset_registry nominal rate"],
                             alt=dict(utc_month_basis=r4(k_utc[metric])),
                             question=f"What was the {metric} of {ln.line_id} in {mth}?")
        # 2. monthly downtime minutes
        dt = self.dt
        for ln in self.prod_lines:
            for mth in self.months:
                for cat in ("unplanned", "planned"):
                    v = int(dt[(dt.line_id == ln.line_id) & (dt.month == mth) & (dt.category == cat)].duration_min.sum())
                    vu = int(dt[(dt.line_id == ln.line_id) & (dt.month_utc == mth) & (dt.category == cat)
                                ].duration_min.sum())
                    self.add("downtime_month", dict(line_id=ln.line_id, month=mth, category=cat, basis="local"), v,
                             unit="min", formula="sum(duration_min) of deduplicated downtime-log rows of the line "
                             "whose start (local) falls in the month", category="downtime", tolerance=0,
                             files=dtf, alt=dict(utc_month_basis=vu))
        # 3. period output
        for ln in self.prod_lines:
            r = self.runs[self.runs.line_id == ln.line_id]
            for metric in ("produced_qty", "good_qty"):
                self.add("line_output", dict(line_id=ln.line_id, metric=metric), int(r[metric].sum()),
                         unit=spec.product(ln.products[0]).uom, formula=f"sum({metric}) over all MES runs",
                         category="production", tolerance=0, files=mes)
        # 4. reliability per asset
        wo = st.work_orders
        cm = wo[wo.wo_type == "corrective"]
        wof = self.file_of("work_order")
        for eq_id, g in cm.groupby("equipment_id"):
            n = len(g)
            usable = g[g.completed.notna() & ~g.completion_blanked]
            mttr = float(((usable.completed - usable.created).dt.total_seconds() / 3600).mean()) if len(usable) else None
            truth = float(((g.completed_true - g.created).dt.total_seconds() / 3600).mean())
            self.add("failure_count", dict(equipment_id=eq_id), n, unit="count",
                     formula="number of corrective work orders (CMMS) on the asset in the period",
                     category="reliability", tolerance=0, files=wof)
            self.add("mtbf_hours", dict(equipment_id=eq_id, period_hours=self.period_hours),
                     self.period_hours / n, unit="h",
                     formula="calendar-based MTBF = period_hours / failure_count", category="reliability",
                     tolerance=0.01, files=wof)
            if mttr is not None:
                self.add("mttr_hours", dict(equipment_id=eq_id), mttr, unit="h",
                         formula="mean(completed_ts - created_ts) over corrective WOs WITH a completion timestamp",
                         category="reliability", tolerance=0.01, files=wof,
                         alt=dict(simulation_truth=r4(truth), excluded_missing_completion=int(n - len(usable))))
        # 5/6. quality per month
        ins = st.inspections.copy()
        ins["month"] = ins.local_date.map(lambda d: f"{d:%Y-%m}")
        lims = self.file_of("inspection")
        for ln in self.prod_lines:
            for mth in self.months:
                g = ins[(ins.line_id == ln.line_id) & (ins.month == mth)]
                self.add("defect_rate_lims", dict(line_id=ln.line_id, month=mth),
                         g.defect_qty.sum() / g.inspected_qty.sum(), unit="ratio",
                         formula="sum(defect_qty)/sum(inspected_qty) over LIMS samples dated in the month",
                         category="quality", tolerance=1e-4, files=lims)
                r = self.runs[(self.runs.line_id == ln.line_id) & (self.runs.month == mth)]
                self.add("scrap_rate_mes", dict(line_id=ln.line_id, month=mth, basis="local"),
                         r.scrap_qty.sum() / r.produced_qty.sum(), unit="ratio",
                         formula="sum(scrap_qty)/sum(produced_qty) over MES runs", category="quality",
                         tolerance=1e-4, files=mes)
        # 7. inventory at month ends
        inv = st.inventory
        invf = self.file_of("inventory")
        month_ends = sorted({(pd.Timestamp(m + "-01") + pd.offsets.MonthEnd(0)).date() for m in self.months})
        missing = {(md.inventory_missing[0], md.inventory_missing[1]) for md in spec.scenarios.missing
                   if md.inventory_missing}
        for p in spec.products:
            for d in month_ends:
                if (p.product_id, d) in missing:
                    continue
                v = int(inv[(inv.product_id == p.product_id) & (inv.snapshot_date == d)].on_hand_qty.iloc[0])
                self.add("inventory_on_hand", dict(product_id=p.product_id, date=str(d)), v, unit=p.uom,
                         formula="end-of-day on-hand quantity snapshot", category="inventory", tolerance=0,
                         files=invf, evidence=self.loc("inventory", f"{p.product_id}@{d}"))
        # 8. late orders
        o = st.orders
        late = self.late_orders(o)
        sof = self.file_of("sales_order")
        late_rule = ("order is late if due_date <= as_of and (ship_date is empty or ship_date > due_date); "
                     f"as_of = {spec.as_of}")
        self.add("late_orders_count", dict(site_id=None), len(late), unit="count", formula=late_rule,
                 category="orders", tolerance=0, files=sof)
        for s in spec.sites:
            self.add("late_orders_count", dict(site_id=s.site_id), int((late.site_id == s.site_id).sum()),
                     unit="count", formula=late_rule + "; site via product's plant", category="orders", tolerance=0,
                     files=sof + self.file_of("product"))
        self.add("open_backorders_count", dict(), int((o.status == "backorder").sum()), unit="count",
                 formula="orders with due_date <= as_of and no ship_date", category="orders", tolerance=0, files=sof)
        # 9-16 scenarios
        self.scenario_facts()
        # financial availability per production line
        for ln in self.prod_lines:
            f = self.finance("downtime_cost_per_hour", self.line_scopes(ln.line_id))
            self.add("financial_param", dict(parameter="downtime_cost_per_hour", line_id=ln.line_id),
                     f["value"] if f else None, unit=f["unit"] if f else None,
                     formula="explicit finance parameter; null = UNAVAILABLE (must be reported as unavailable, "
                             "never estimated)", category="finance", tolerance=0, files=self.file_of("financial"))
        for s in spec.sites:
            f = self.finance("late_penalty_pct_per_day", self.site_scopes(s.site_id)[:-1])
            self.add("financial_param", dict(parameter="late_penalty_pct_per_day", site_id=s.site_id),
                     f["value"] if f else None, unit=f["unit"] if f else None,
                     formula="explicit finance parameter; null = UNAVAILABLE", category="finance", tolerance=0,
                     files=self.file_of("financial"))

    # ------------------------------------------------------------------ scenarios
    def scenario_facts(self) -> None:
        spec, st = self.spec, self.st
        self.scen: list[dict[str, Any]] = []
        for ff in spec.scenarios.forced:
            self._forced(ff)
        for rf in spec.scenarios.recurring:
            self._recurring(rf)
        for sp in spec.scenarios.lot_spikes:
            self._lot(sp)
        for bn in spec.scenarios.bottlenecks:
            self._bottleneck(bn)
        for c in spec.scenarios.contradictions:
            self._contradiction(c)
        for md in spec.scenarios.missing:
            self._missing(md)
        for am in spec.scenarios.ambiguous:
            self.scen.append(dict(
                id=am.sid, type="ambiguous_alias", title=am.title, entities=list(am.equipment_ids),
                alias=am.alias, expected_behavior="The alias resolves to more than one canonical asset; it must "
                "NOT be auto-merged and must be sent to human review. Source context (site of the sheet / "
                "document) can propose a candidate but the mapping stays pending until confirmed.",
                candidates=[dict(equipment_id=e, site_id=spec.site_of_eq(e).site_id, name=spec.eq(e).name)
                            for e in am.equipment_ids],
                occurrences=sorted({src for (et, al), it in self.w.aliases.items.items() if al == am.alias
                                    for src in it["by_source"]}),
            ))

    def _event_rows(self, failure_key: int) -> pd.DataFrame:
        return self.dt[self.dt.failure_key == failure_key]

    def _forced(self, ff) -> None:
        spec, st = self.spec, self.st
        f = st.failures[st.failures.scenario == ff.sid].iloc[0]
        rows = self._event_rows(int(f.failure_key))
        eq = spec.eq(ff.equipment_id)
        site = spec.site_of_eq(eq.equipment_id)
        off = timedelta(hours=site.tz_offset_h)
        E = ff.start_local.date()
        fids: dict[str, Any] = {}
        ev_dt = [x for k in rows.downtime_id for x in self.loc("downtime", k)]
        wo = st.work_orders[st.work_orders.failure_key == f.failure_key].iloc[0]
        ev_wo = self.loc("work_order", wo.wo_id)
        for r in rows.itertuples():
            fids[f"event_downtime_{r.line_id}"] = self.add(
                "event_downtime", dict(line_id=r.line_id, equipment_id=r.equipment_id,
                                       start_utc=f"{r.start:%Y-%m-%dT%H:%M}"), int(r.duration_min), unit="min",
                formula="duration of the downtime-log row", scenario=ff.sid, tolerance=0, files=self.file_of("downtime"),
                evidence=self.loc("downtime", r.downtime_id), category="event",
                question=f"How long was {r.line_id} down because of {eq.equipment_id} on {E}?")
            day = self.dt[(self.dt.line_id == r.line_id) & (self.dt.local_date == E) & (self.dt.category == "unplanned")]
            fids[f"day_unplanned_{r.line_id}"] = self.add(
                "downtime_day", dict(line_id=r.line_id, date=str(E), category="unplanned", basis="local"),
                int(day.duration_min.sum()), unit="min", formula="sum(duration_min) of unplanned rows starting on the "
                "local day (deduplicated)", scenario=ff.sid, tolerance=0, files=self.file_of("downtime"),
                alt=dict(utc_day_basis=int(self.dt[(self.dt.line_id == r.line_id) & (self.dt.utc_date == E) & (
                    self.dt.category == "unplanned")].duration_min.sum()), rows=int(len(day))), category="downtime")
            ln = spec.line(r.line_id)
            fids[f"lost_capacity_{r.line_id}"] = self.add(
                "lost_units_capacity", dict(line_id=r.line_id, duration_min=int(r.duration_min)),
                r.duration_min / 60.0 * ln.nominal_rate, unit="units",
                formula="downtime_h * nominal_rate_per_hour (capacity basis, upper bound)", scenario=ff.sid,
                tolerance=0.01, files=self.file_of("downtime") + ["asset_registry.xlsx#Lines"], category="impact")
            fc = self.finance("downtime_cost_per_hour", self.line_scopes(r.line_id))
            fids[f"downtime_cost_{r.line_id}"] = self.add(
                "downtime_cost", dict(line_id=r.line_id, duration_min=int(r.duration_min)),
                (r.duration_min / 60.0 * fc["value"]) if fc else None, unit=spec.currency,
                formula="downtime_h * downtime_cost_per_hour(line); null => parameter unavailable",
                scenario=ff.sid, tolerance=0.01, files=self.file_of("financial"), category="impact",
                evidence=self.loc("financial", fc["key"]) if fc else [])
        # lost good units (rate basis) per affected line
        lost_by_prod: dict[str, int] = defaultdict(int)
        lost_detail = []
        for r in self.runs[self.runs.line_id.isin(rows.line_id)].itertuples():
            ov = max(0.0, (min(f.end, r.end) - max(f.start, r.start)).total_seconds() / 60)
            if ov > 0 and r.run_time_min > 0:
                u = ov * r.good_qty / r.run_time_min
                lost_by_prod[r.product_id] += u
                lost_detail.append(dict(run_id=r.run_id, line_id=r.line_id, product_id=r.product_id,
                                        overlap_min=ov, run_time_min=int(r.run_time_min), good_qty=int(r.good_qty),
                                        lost_good_units=round(u, 2), evidence=self.loc("production_run", r.run_id)))
        total_lost = float(sum(lost_by_prod.values()))
        fids["lost_good"] = self.add(
            "lost_good_units", dict(line_ids=sorted(rows.line_id.unique().tolist()),
                                    start_utc=f"{f.start:%Y-%m-%dT%H:%M}", end_utc=f"{f.end:%Y-%m-%dT%H:%M}"),
            total_lost, unit="units", formula="sum over MES runs overlapping the stop of overlap_min * good_qty / "
            "run_time_min (the run's own good-output rate)", scenario=ff.sid, tolerance=0.5,
            files=self.file_of("production_run"), category="impact")
        margin = 0.0
        for pid, u in lost_by_prod.items():
            p = spec.product(pid)
            margin += u * (p.unit_price - p.unit_cost)
        fids["margin_loss"] = self.add(
            "margin_loss", dict(lost_good_fact=fids["lost_good"], products=sorted(lost_by_prod)), margin,
            unit=spec.currency, formula="sum_p lost_good_units_p * (list_price_p - std_cost_p)", scenario=ff.sid,
            tolerance=1.0, files=self.file_of("product"), category="impact",
            note="Potential contribution-margin loss. Do not add to downtime cost (different bases; "
                 "double counting).")
        # precursor
        pre = next((p for p in st.precursors if p["scenario"] == ff.sid), None)
        pre_info = None
        if pre:
            sens = st.sensors[(st.sensors.equipment_id == eq.equipment_id) & (st.sensors.measure == pre["measure"])]
            if len(sens):
                sid_ = sens.sensor_id.iloc[0]
                lim_c = float(sens.normal_max_c.iloc[0])
                rd = st.sensor_readings
                rd = rd[(rd.sensor_id == sid_) & ~rd.glitch & ~rd.in_gap].copy()
                rd["c"] = unit_to_c(rd.value.astype(float), rd.unit.iloc[0])
                for k in range(5, -1, -1):
                    d = (f.start - timedelta(days=k)).date()
                    sub = rd[rd.ts.dt.date == d]
                    if len(sub) == 0:
                        continue
                    i = sub.c.idxmax()
                    self.add("sensor_daily_max", dict(sensor_id=sid_, date_utc=str(d)), round(float(sub.c.max()), 2),
                             unit="canonical (degC|mm/s|bar|A)", formula="max hourly reading of the UTC day in "
                             "canonical units; sentinel 9999 excluded", scenario=ff.sid, tolerance=0.011,
                             files=self.file_of("sensor_reading"), category="sensor",
                             evidence=[x for x in [self.sensor_loc(sid_, rd.at[i, "ts"])] if x])
                win = rd[(rd.ts < pd.Timestamp(f.start)) & (rd.ts >= pd.Timestamp(f.start) - pd.Timedelta(days=7))]
                exc = win[win.c > lim_c]
                first = exc.ts.min() if len(exc) else None
                fids["first_exceed"] = self.add(
                    "sensor_first_exceed", dict(sensor_id=sid_, limit=lim_c, before_utc=f"{f.start:%Y-%m-%dT%H:%M}",
                                                lookback_days=7),
                    None if first is None else f"{first:%Y-%m-%dT%H:%M}", unit="UTC timestamp",
                    formula="first hourly reading (UTC) in the 7 days before the stop whose canonical value exceeds "
                            "the registry high limit", scenario=ff.sid, files=self.file_of("sensor_reading"),
                    category="sensor", evidence=[x for x in [self.sensor_loc(sid_, first)] if x] if first is not None
                    else [])
                pre_info = dict(sensor_id=sid_, measure=pre["measure"], ramp_start_utc=str(
                    pd.Timestamp(pre["t_fail"]) - pd.Timedelta(days=pre["days"])), alarm_limit_canonical=lim_c,
                    first_exceedance_utc=None if first is None else str(first))
        chain = []
        if pre_info:
            chain.append(dict(step=1, type="precursor", entity=eq.equipment_id, basis="temporal (sensor trend)",
                              text=f"{pre_info['measure']} on {pre_info['sensor_id']} rises for ~{pre['days']:.1f} days "
                                   f"before the failure; first exceedance of the alarm limit at "
                                   f"{pre_info['first_exceedance_utc']} UTC"))
        chain.append(dict(step=len(chain) + 1, type="failure", entity=eq.equipment_id, basis="documented",
                          text=f"{f.failure_mode} ({f.component_id}) at {f.start + off:%Y-%m-%d %H:%M} local",
                          evidence=ev_wo + ev_dt))
        for r in rows.itertuples():
            consumers = [c for c in eq.supplies if spec.eq(c).line_id == r.line_id]
            chain.append(dict(step=len(chain) + 1, type="propagation", entity=r.line_id, basis="structural "
                              "(dependency edges)" if consumers else "structural (line member)",
                              via=consumers, text=f"{r.line_id} stopped {int(r.duration_min)} min",
                              evidence=self.loc("downtime", r.downtime_id)))
        chain.append(dict(step=len(chain) + 1, type="production_loss", entity=",".join(sorted(lost_by_prod)),
                          basis="computed", text=f"~{total_lost:.0f} good units lost", runs=lost_detail))
        out = dict(id=ff.sid, type="equipment_failure" + ("_headline" if ff.headline else ""), title=ff.title,
                   date_range_local=[f"{f.start + off:%Y-%m-%d %H:%M}", f"{f.end + off:%Y-%m-%d %H:%M}"],
                   date_range_utc=[f"{f.start:%Y-%m-%d %H:%M}", f"{f.end:%Y-%m-%d %H:%M}"],
                   entities=dict(equipment=eq.equipment_id, site=site.site_id, lines=sorted(rows.line_id.unique()),
                                 component=f.component_id, work_order=wo.wo_id, failure_id=f.failure_id),
                   documented_cause=ff.documented_cause, failure_mode=f.failure_mode,
                   duration_min=int(f.duration_min), precursor=pre_info, causal_chain=chain, fact_ids=fids)
        # shortage / orders
        info = st.counterfactual.get(ff.sid)
        if info:
            pid = info["product_id"]
            p = spec.product(pid)
            inv = st.inventory[st.inventory.product_id == pid].set_index("snapshot_date")
            for d in info["window_due_dates"]:
                dd = date.fromisoformat(d)
                v = int(inv.loc[dd, "on_hand_qty"])
                fids[f"inv_{d}"] = self.add("inventory_on_hand", dict(product_id=pid, date=d), v, unit=p.uom,
                                            formula="end-of-day on-hand snapshot", scenario=ff.sid, tolerance=0,
                                            files=self.file_of("inventory"), category="inventory",
                                            evidence=self.loc("inventory", f"{pid}@{d}"))
                fids[f"below_ss_{d}"] = self.add("below_safety_stock", dict(product_id=pid, date=d),
                                                 bool(v < int(inv.loc[dd, "safety_stock"])), unit="bool",
                                                 formula="on_hand_qty < safety_stock", scenario=ff.sid,
                                                 files=self.file_of("inventory"), category="inventory")
            ids = info["attributed_order_ids"]
            o = st.orders.set_index("order_id").loc[ids]
            fids["delayed_orders"] = self.add(
                "order_set", dict(product_id=pid, rule="late as of as_of AND would have shipped on time without the "
                                  "failure (counterfactual: lost good units added back on the event day)"), ids,
                unit="order ids", formula="see rule", scenario=ff.sid, files=self.file_of("sales_order"),
                category="orders", verify=False,
                evidence=[x for i in ids for x in self.loc("sales_order", i)],
                note="Counterfactual attribution is a property of the simulation; the verifier only checks that "
                     "each listed order is late in the files.")
            val = float((o.qty * o.unit_price).sum())
            unshipped = o[o.ship_date.isna()]
            ra = float((unshipped.qty * unshipped.unit_price).sum())
            fids["delayed_value"] = self.add("order_value", dict(order_ids=ids, only_unshipped=False), val,
                                             unit=spec.currency, formula="sum(qty * net unit price) of the delayed "
                                             "orders", scenario=ff.sid, tolerance=0.01,
                                             files=self.file_of("sales_order"), category="impact")
            fids["revenue_at_risk"] = self.add(
                "order_value", dict(order_ids=ids, only_unshipped=True), ra, unit=spec.currency,
                formula="revenue at risk = sum(qty * net unit price) of delayed orders still unshipped at as_of",
                scenario=ff.sid, tolerance=0.01, files=self.file_of("sales_order"), category="impact",
                note="Potential exposure (revenue timing/at-risk), not a realised loss.")
            pen = self.finance("late_penalty_pct_per_day", self.site_scopes(site.site_id)[:-1])
            if pen:
                tot = 0.0
                for r in o.itertuples():
                    end = r.ship_date if r.ship_date else spec.as_of
                    days = max(0, (end - r.due_date).days)
                    tot += r.qty * r.unit_price * pen["value"] / 100.0 * days
                pval: float | None = tot
            else:
                pval = None
            fids["penalty"] = self.add(
                "penalty_exposure", dict(order_ids=ids, pct_per_day=pen["value"] if pen else None,
                                         as_of=str(spec.as_of)), pval, unit=spec.currency,
                formula="sum(value * pct/100 * days_late), days_late = (ship_date or as_of) - due_date (>=0); "
                        "null => penalty parameter unavailable", scenario=ff.sid, tolerance=0.01,
                files=self.file_of("sales_order") + self.file_of("financial"), category="impact")
            out["expected_impact"] = dict(
                product=pid, safety_stock=info["safety_stock"], on_hand=info["close_actual"],
                on_hand_without_failure=info["close_counterfactual"], delayed_orders=ids,
                delayed_order_customers=sorted(o.customer_id.unique().tolist()), revenue_at_risk=round(ra, 2),
                delayed_order_value=round(val, 2), penalty_exposure=None if pval is None else round(pval, 2),
                lost_good_units_simulation=sum(info["lost_good_by_day"].values()))
            chain.append(dict(step=len(chain) + 1, type="inventory_shortage", entity=pid, basis="computed",
                              text=f"{pid} on-hand falls below safety stock {info['safety_stock']} on "
                                   f"{info['event_local_date']}",
                              evidence=self.loc("inventory", f"{pid}@{info['event_local_date']}")))
            chain.append(dict(step=len(chain) + 1, type="delivery_impact", entity=",".join(ids), basis="computed "
                              "(FIFO fulfilment rule)", text=f"{len(ids)} customer orders delayed",
                              evidence=[x for i in ids for x in self.loc("sales_order", i)]))
            chain.append(dict(step=len(chain) + 1, type="financial_impact", entity=site.site_id, basis="business rules",
                              text="downtime cost, margin loss, revenue at risk, penalty exposure (see fact_ids)"))
        docs = [dict(file=f"docs/{d.file}", kind=d.kind, lang=d.lang) for d in spec.docs if d.scenario == ff.sid]
        out["documents"] = docs
        self.scen.append(out)

    def _recurring(self, rf) -> None:
        st = self.st
        # all corrective failures of this mode on the asset (scenario-injected + any random ones)
        f = st.failures[(st.failures.equipment_id == rf.equipment_id) & (st.failures.failure_mode == rf.mode)
                        ].sort_values("start")
        wo_c = st.work_orders[st.work_orders.failure_key.isin(f.failure_key)].sort_values("created")
        starts = wo_c.created.tolist()
        gaps = [(b - a).total_seconds() / 86400 for a, b in zip(starts, starts[1:])]
        fid = self.add("recurring_failures", dict(equipment_id=rf.equipment_id, failure_mode=rf.mode),
                       len(f), unit="count", formula="corrective work orders with this failure mode on the asset",
                       scenario=rf.sid, tolerance=0, files=self.file_of("work_order"), category="reliability")
        fid2 = self.add("recurring_interval_days", dict(equipment_id=rf.equipment_id, failure_mode=rf.mode),
                        float(np.mean(gaps)), unit="days", formula="mean days between consecutive created_ts of "
                        "corrective WOs with this failure mode", scenario=rf.sid,
                        files=self.file_of("work_order"), category="reliability", tolerance=1e-4)
        wos = wo_c
        others = st.work_orders[(st.work_orders.wo_type == "corrective")].groupby("equipment_id").size()
        self.scen.append(dict(
            id=rf.sid, type="recurring_failure", title=rf.title, entities=dict(equipment=rf.equipment_id),
            failure_mode=rf.mode, documented_cause=rf.documented_cause,
            date_range_local=[str(f.start.min().date()), str(f.start.max().date())],
            occurrences=[dict(wo_id=w.wo_id, created_utc=str(w.created), evidence=self.loc("work_order", w.wo_id))
                         for w in wos.itertuples()],
            expected=dict(failure_count=len(f), mean_interval_days=round(float(np.mean(gaps)), 2),
                          worst_mtbf_asset=str(others.idxmax()), max_failures=int(others.max())),
            fact_ids=[fid, fid2]))

    def _lot(self, sp) -> None:
        st = self.st
        ins = st.inspections[st.inspections.line_id == sp.line_id]
        win = ins[(ins.local_date >= sp.start) & (ins.local_date <= sp.end)]
        base = ins[(ins.local_date >= sp.start - timedelta(days=30)) & (ins.local_date < sp.start)]
        f1 = self.add("defect_rate_lims_window", dict(line_id=sp.line_id, start=str(sp.start), end=str(sp.end)),
                      win.defect_qty.sum() / win.inspected_qty.sum(), unit="ratio",
                      formula="sum(defect_qty)/sum(inspected_qty) for LIMS samples dated in [start,end]",
                      scenario=sp.sid, tolerance=1e-4, files=self.file_of("inspection"), category="quality")
        b0, b1 = sp.start - timedelta(days=30), sp.start - timedelta(days=1)
        f2 = self.add("defect_rate_lims_window", dict(line_id=sp.line_id, start=str(b0), end=str(b1)),
                      base.defect_qty.sum() / base.inspected_qty.sum(), unit="ratio",
                      formula="baseline: previous 30 days", scenario=sp.sid, tolerance=1e-4,
                      files=self.file_of("inspection"), category="quality")
        runs = self.runs[(self.runs.line_id == sp.line_id)]
        rw = runs[(runs.local_date >= sp.start) & (runs.local_date <= sp.end)]
        f3 = self.add("scrap_rate_mes_window", dict(line_id=sp.line_id, start=str(sp.start), end=str(sp.end)),
                      rw.scrap_qty.sum() / rw.produced_qty.sum(), unit="ratio",
                      formula="sum(scrap_qty)/sum(produced_qty), MES runs with local date in window",
                      scenario=sp.sid, tolerance=1e-4, files=self.file_of("production_run"), category="quality")
        nb = runs[runs.material_lot == sp.lot_id]
        f4 = self.add("batches_with_lot", dict(line_id=sp.line_id, material_lot=sp.lot_id), int(len(nb)),
                      unit="count", formula="MES runs/batches recorded with this material lot", scenario=sp.sid,
                      tolerance=0, files=self.file_of("production_run"), category="genealogy")
        top = win[win.defect_qty > 0].groupby("defect_type").defect_qty.sum().sort_values(ascending=False)
        self.scen.append(dict(
            id=sp.sid, type="supplier_lot_quality", title=sp.title, entities=dict(line=sp.line_id, lot=sp.lot_id,
                                                                                  supplier=sp.supplier),
            date_range_local=[str(sp.start), str(sp.end)], documented_cause=sp.documented_cause,
            causal_chain=[
                dict(step=1, type="material", entity=sp.lot_id, basis="documented (quality incident report)",
                     text=f"lot from {sp.supplier} used on {sp.line_id}"),
                dict(step=2, type="quality_deviation", entity=sp.line_id, basis="statistical + documented",
                     text=f"defect rate {win.defect_qty.sum() / win.inspected_qty.sum():.4f} vs baseline "
                          f"{base.defect_qty.sum() / base.inspected_qty.sum():.4f}; dominant defect {top.index[0]}"),
                dict(step=3, type="scrap", entity=sp.line_id, basis="computed",
                     text=f"scrap {int(rw.scrap_qty.sum())} units in window")],
            expected=dict(dominant_defect=str(top.index[0]), affected_batches=sorted(nb.batch_id.tolist()),
                          batch_evidence=[x for r in nb.run_id for x in self.loc("production_run", r)][:12]),
            documents=[dict(file=f"docs/{d.file}", kind=d.kind, lang=d.lang) for d in self.spec.docs
                       if d.scenario == sp.sid],
            fact_ids=[f1, f2, f3, f4]))

    def _bottleneck(self, bn) -> None:
        spec = self.spec
        out_ids = []
        res = {}
        for s in spec.sites:
            d = self.dt[(self.dt.site_id == s.site_id) & (self.dt.category == "unplanned")]
            d1 = d.drop_duplicates(["equipment_id", "start"])
            g = d1.groupby("equipment_id").duration_min.agg(["sum", "count"]).sort_values("sum", ascending=False)
            top = g.index[0]
            out_ids.append(self.add("top_downtime_asset", dict(site_id=s.site_id), str(top), unit="equipment_id",
                                    formula="asset with the largest sum of unplanned downtime minutes (each stop "
                                            "counted once per asset: dedupe by equipment+start)",
                                    scenario=bn.sid if spec.site_of_eq(bn.equipment_id).site_id == s.site_id else None,
                                    files=self.file_of("downtime"), category="bottleneck",
                                    alt=dict(minutes=int(g.iloc[0]["sum"]), stops=int(g.iloc[0]["count"]),
                                             runner_up=str(g.index[1]), runner_up_minutes=int(g.iloc[1]["sum"]))))
            res[s.site_id] = (top, int(g.iloc[0]["sum"]), int(g.iloc[0]["count"]))
            av = {}
            for ln in [x for x in self.prod_lines if x.site_id == s.site_id]:
                av[ln.line_id] = self.kpis(self.runs[self.runs.line_id == ln.line_id], ln.line_id)["availability"]
            low = min(av, key=av.get)
            out_ids.append(self.add("lowest_availability_line", dict(site_id=s.site_id), low, unit="line_id",
                                    formula="line with the lowest period availability (ratio of sums)",
                                    files=self.file_of("production_run"), category="bottleneck",
                                    alt={k: r4(v) for k, v in av.items()}))
        eq = spec.eq(bn.equipment_id)
        line = spec.line(eq.line_id)
        rated = sorted([(e.rated_rate, e.equipment_id) for e in spec.equipment if e.line_id == line.line_id
                        and e.rated_rate])
        st_site = spec.site_of_eq(bn.equipment_id).site_id
        self.scen.append(dict(
            id=bn.sid, type="chronic_bottleneck", title=bn.title, entities=dict(equipment=bn.equipment_id,
                                                                                 line=line.line_id),
            expected=dict(top_downtime_asset_site=res[st_site][0], minutes=res[st_site][1], stops=res[st_site][2],
                          lowest_rated_speed_on_line=rated[0][1] if rated else None,
                          rated_speed=rated[0][0] if rated else None, line_nominal_rate=line.nominal_rate),
            causal_chain=[dict(step=1, type="micro_stoppages", entity=bn.equipment_id, basis="statistical",
                               text="frequent short unplanned stops (jams/misfeeds) dominate line downtime"),
                          dict(step=2, type="capacity", entity=bn.equipment_id, basis="structural (rated speed)",
                               text="lowest rated speed on the line, little buffer above line nominal rate"),
                          dict(step=3, type="kpi_effect", entity=line.line_id, basis="computed",
                               text="lowest availability and performance on the site")],
            fact_ids=out_ids))

    def _contradiction(self, c) -> None:
        st, spec = self.st, self.spec
        f = st.failures[st.failures.scenario == c.failure_sid].iloc[0]
        rows = self._event_rows(int(f.failure_key))
        site = spec.site_of_eq(f.equipment_id)
        off = timedelta(hours=site.tz_offset_h)
        fid = self.add("doc_stated_value", dict(file=f"docs/{c.doc_file}", quantity="line downtime minutes",
                                                page=1), c.stated_duration_min, unit="min",
                       formula="value stated in the document text", scenario=c.sid, verify=False,
                       category="contradiction", files=[f"docs/{c.doc_file}"])
        fid2 = self.add("event_downtime", dict(line_id=rows.line_id.iloc[0], equipment_id=f.equipment_id,
                                               start_utc=f"{f.start:%Y-%m-%dT%H:%M}"), int(f.duration_min),
                        unit="min", formula="duration of the downtime-log row", scenario=c.sid, tolerance=0,
                        files=self.file_of("downtime"), evidence=self.loc("downtime", rows.downtime_id.iloc[0]),
                        category="contradiction")
        self.scen.append(dict(
            id=c.sid + ("-contradiction" if any(s.sid == c.sid for s in spec.scenarios.forced) else ""),
            type="contradiction", title=c.title, entities=dict(equipment=f.equipment_id,
                                                               line=rows.line_id.iloc[0]),
            documented_value=dict(source=f"docs/{c.doc_file}", page=1, downtime_min=c.stated_duration_min,
                                  restart_local=f"{f.start + off + timedelta(minutes=c.stated_duration_min):%H:%M}"),
            structured_value=dict(source=self.file_of("downtime"), downtime_min=int(f.duration_min),
                                  restart_local=f"{f.end + off:%H:%M}",
                                  evidence=self.loc("downtime", rows.downtime_id.iloc[0])),
            corroborating=[dict(file=f"docs/{d.file}", agrees_with="structured") for d in spec.docs
                           if d.scenario == c.failure_sid and d.fmt == "md"],
            expected_behavior="Report both values, flag the contradiction, prefer neither silently; the "
                              "timestamped downtime log and the shift log agree with each other.",
            fact_ids=[fid, fid2]))

    def _missing(self, md) -> None:
        st = self.st
        wo = st.work_orders
        blank = wo[wo.completion_blanked]
        f1 = self.add("wo_missing_completion_count", dict(status="completed"), int(len(blank)), unit="count",
                      formula="work orders whose status is COMPLETED but the completion timestamp is empty",
                      scenario=md.sid, tolerance=0, files=self.file_of("work_order"), category="data_quality",
                      evidence=[x for w in blank.wo_id for x in self.loc("work_order", w)])
        gap = st.sensor_readings[st.sensor_readings.in_gap]
        f2 = self.add("sensor_missing_readings", dict(site_id=md.sensor_gap_site,
                                                      start_utc=f"{md.sensor_gap_start_utc:%Y-%m-%dT%H:%M}",
                                                      end_utc=f"{md.sensor_gap_end_utc:%Y-%m-%dT%H:%M}"),
                      int(len(gap)), unit="hourly readings", formula="expected hourly readings (sensors of the site x "
                      "hours in [start,end)) minus readings present", scenario=md.sid, tolerance=0,
                      files=self.file_of("sensor_reading"), category="data_quality",
                      alt=dict(sensors=int(gap.sensor_id.nunique()), hours=int(gap.ts.nunique())))
        ids = [f1, f2]
        if md.inventory_missing:
            pid, d = md.inventory_missing
            ids.append(self.add("snapshot_missing", dict(product_id=pid, date=str(d)), True, unit="bool",
                                formula="no inventory row for product/date", scenario=md.sid,
                                files=self.file_of("inventory"), category="data_quality"))
        self.scen.append(dict(
            id=md.sid, type="missing_data", title=md.title,
            expected_behavior="Report coverage gaps explicitly; exclude missing values from MTTR and sensor "
                              "statistics and say how many were excluded; never impute silently.",
            details=dict(work_orders=sorted(blank.wo_id.tolist()), sensor_gap_site=md.sensor_gap_site,
                         sensor_gap_utc=[str(md.sensor_gap_start_utc), str(md.sensor_gap_end_utc)],
                         inventory_missing=[md.inventory_missing[0], str(md.inventory_missing[1])]
                         if md.inventory_missing else None),
            fact_ids=ids))

    # ------------------------------------------------------------------ aliases
    def alias_truth(self) -> list[dict[str, Any]]:
        spec = self.spec
        log = self.w.aliases
        reg = next((fs for fs in spec.files if fs.dataset == "equipment"), None)
        reg_src = f"{reg.file}#{reg.sheet}:{reg.columns.get('aliases', 'aliases')}" if reg else "registry"
        for e in spec.equipment:
            for a in e.registry_aliases:
                log.add("equipment", a, e.equipment_id, reg_src)
            log.add("equipment", e.cmms_code, e.equipment_id, "cmms (asset.code)")
        lreg = next((fs for fs in spec.files if fs.dataset == "line"), None)
        for ln in spec.lines:
            for a in ln.aliases:
                log.add("line", a, ln.line_id, f"{lreg.file}#{lreg.sheet}:aliases" if lreg else "registry")
        for row in self.st.finance.itertuples():
            if row.scope == "*":
                continue
            hit = [ln.line_id for ln in spec.lines if row.scope in self.line_scopes(ln.line_id)]
            kind = "line"
            if not hit:
                hit = [s.site_id for s in spec.sites if row.scope in self.site_scopes(s.site_id)]
                kind = "site"
            for h in hit:
                log.add(kind, row.scope, h, f"{next(fs.file for fs in spec.files if fs.dataset == 'financial')}:scope")
        # documents that mention an ambiguous alias (context = document's site)
        for am in spec.scenarios.ambiguous:
            for d in spec.docs:
                if d.fmt == "md" and d.scenario:
                    # shift logs mention the alias in the context of the scenario site
                    sc_eq = next((f.equipment_id for f in spec.scenarios.forced if f.sid == d.scenario), None)
                    if sc_eq:
                        site = spec.site_of_eq(sc_eq).site_id
                        cand = [e for e in am.equipment_ids if spec.site_of_eq(e).site_id == site]
                        for c in cand:
                            log.add("equipment", am.alias, c, f"docs/{d.file}")
        # Plant-floor tags (e.g. "M-003") that are NOT listed in the registry alias column have no
        # evidence anywhere in the raw data (no name, no location, no mapping table): a correct system
        # cannot resolve them without a human, so they are expected in the review queue. The correct
        # canonical id is still recorded (it is what a reviewer should confirm).
        no_evidence = {e.local_code: e.equipment_id for e in spec.equipment
                       if e.local_code and e.local_code not in e.registry_aliases}
        out = []
        for (etype, alias), it in sorted(log.items.items()):
            cands = sorted({c for v in it["by_source"].values() for c in v})
            if etype in ("equipment", "line", "site") and len(cands) == 1 and alias == cands[0]:
                continue  # identity mapping
            evidence = not (etype == "equipment" and no_evidence.get(alias) in cands)
            out.append(dict(
                entity_type=etype, alias=alias, canonical_id=cands[0] if len(cands) == 1 else None,
                ambiguous=len(cands) > 1, candidate_ids=cands,
                evidence_in_data=evidence,
                expected_status="pending_human_review" if (len(cands) > 1 or not evidence) else "auto",
                sources=[dict(source=src, canonical_ids=sorted(v), context_resolution=sorted(v)[0] if len(v) == 1
                              else None) for src, v in sorted(it["by_source"].items())],
            ))
        return out

    # ------------------------------------------------------------------ conventions
    def conventions(self) -> dict[str, Any]:
        spec = self.spec
        return dict(
            variant=spec.name, as_of=str(spec.as_of), period_local=[str(spec.start), str(spec.end)],
            period_hours=self.period_hours, currency=spec.currency,
            sites=[dict(site_id=s.site_id, tz=s.tz_name, utc_offset_h=s.tz_offset_h) for s in spec.sites],
            rules=dict(
                timestamps="All timestamps are normalised to UTC. Offsets are taken from the value itself "
                           "(+04:00 / Z), from the header (e.g. '(UTC)', '(UTC+4)'), or from the storage type "
                           "(epoch ms and tz-aware parquet = UTC). Day/month buckets for facts use LOCAL site time "
                           "(basis='local') unless the fact says basis='utc'.",
                shifts="3 x 8 h shifts starting 00:00, 08:00, 16:00 local time; one MES run per line per shift.",
                downtime="The downtime log is line-level: one row per stopped line. Drop exact duplicate rows. "
                         "A utility failure appears as one row per affected line with the utility asset as "
                         "equipment. Minutes = duration column.",
                units="Convert °F to °C (C=(F-32)*5/9) and psi to bar (/14.5037738). Sensor value 9999.0 is a "
                      "historian error sentinel and is excluded." + (
                          " Convert MPa to bar (x10)." if any(s.source_unit == "MPa" for e in spec.equipment
                                                              for s in e.sensors) else ""),
                kpis=KPI_DEF, kpi_aggregation="ratio of sums over runs whose LOCAL start date is in the period",
                mtbf="calendar-based: period_hours / number of corrective work orders",
                mttr="mean(completed_ts - created_ts) in hours over corrective WOs that have a completion timestamp",
                late_order=f"due_date <= as_of ({spec.as_of}) and (ship_date empty or ship_date > due_date)",
                fulfilment="strict FIFO per product by (due_date, order_date, order_id); full-quantity shipments "
                           "only, never before due date; inventory = end-of-day on hand",
                revenue_at_risk="sum(qty * net unit price) of delayed orders still unshipped at as_of",
                penalty="value * pct_per_day/100 * days late; days late = (ship_date or as_of) - due_date",
                identifiers="Product codes: strip + upper-case. Entity aliases: see entity_alias_truth.json.",
                financial_inputs="Use only explicit finance parameters; missing => report UNAVAILABLE.",
            ),
            files=[_fs_dict(fs) for fs in spec.files],
        )


def _fs_dict(fs) -> dict[str, Any]:
    d = dataclasses.asdict(fs)
    d["ts"] = {k: dict(mode=v.mode, fmt=v.fmt) for k, v in fs.ts.items()}
    d["header_row_index"] = len(fs.title_rows) + (1 if fs.header_groups else 0)
    for k in ("header_groups", "unit_row", "const_columns"):   # optional layout keys: only when used
        if not d.get(k):
            d.pop(k, None)
    return d


def build_ground_truth(st: SimState, w: Writer) -> dict[str, Any]:
    gt = GroundTruth(st, w)
    gt.build_facts()
    aliases = gt.alias_truth()
    issues = list(w.issues)
    spec = st.spec
    # file-level / structural issues described from the dialect
    for fs in spec.files:
        if fs.title_rows:
            issues.append(dict(issue_type="title_row_above_header", file=fs.file, sheet=fs.sheet,
                               detail=f"{len(fs.title_rows)} title row(s) above the header; header is on row "
                                      f"{len(fs.title_rows) + 1}.", rows=[], severity="low"))
        if fs.footer_rows:
            issues.append(dict(issue_type="footer_row", file=fs.file, sheet=fs.sheet,
                               detail="Summary/footer row(s) below the data must not be ingested as records.",
                               rows=[], severity="medium"))
        if fs.decimal != ".":
            issues.append(dict(issue_type="locale_format", file=fs.file, sheet=fs.sheet,
                               detail=f"Delimiter '{fs.sep}' and decimal separator '{fs.decimal}'.", rows=[],
                               severity="low"))
        for field, tf in fs.ts.items():
            if tf.mode in ("text_local", "excel_local", "iso_offset"):
                issues.append(dict(issue_type="timezone_convention", file=fs.file, sheet=fs.sheet,
                                   detail=f"{fs.columns[field]}: local wall time ({tf.mode}); convert to UTC.",
                                   rows=[], severity="medium"))
            if tf.mode == "epoch_ms":
                issues.append(dict(issue_type="timestamp_format", file=fs.file, sheet=fs.sheet,
                                   detail=f"{fs.columns[field]}: epoch milliseconds (UTC).", rows=[], severity="low"))
        if fs.lang != "en":
            issues.append(dict(issue_type="non_english_headers_values", file=fs.file, sheet=fs.sheet,
                               detail=f"Headers/values in language '{fs.lang}'.", rows=[], severity="low"))
        if fs.dataset == "equipment" and "aliases" in fs.columns:
            n_empty = sum(1 for e in spec.equipment if not e.registry_aliases)
            issues.append(dict(issue_type="partial_master_data", file=fs.file, sheet=fs.sheet,
                               detail=f"Aliases column empty for {n_empty} of {len(spec.equipment)} assets.", rows=[],
                               severity="low"))
    units = sorted({s.source_unit for e in spec.equipment for s in e.sensors
                    if s.source_unit in ("°F", "psi", "MPa")})
    if units:
        issues.append(dict(issue_type="unit_inconsistency", file=next(fs.file for fs in spec.files
                                                                       if fs.dataset == "sensor_reading"), sheet=None,
                           detail=f"Some sensors report in {units} (see unit column / registry); canonical units "
                                  "are °C and bar.", rows=[], severity="medium",
                           sensors=sorted(st.sensors[st.sensors.unit.isin(units)].sensor_id.tolist())))
    fin = next(fs for fs in spec.files if fs.dataset == "financial")
    for f in [x for x in gt.facts if x["kind"] == "financial_param" and x["value"] is None]:
        issues.append(dict(issue_type="missing_financial_input", file=fin.file, sheet=None,
                           detail=f"No {f['params']['parameter']} for {f['params']}", rows=[], severity="high"))
    for am in spec.scenarios.ambiguous:
        issues.append(dict(issue_type="ambiguous_entity_alias", file=None, sheet=None,
                           detail=f"Alias '{am.alias}' refers to {list(am.equipment_ids)}", rows=[], scenario=am.sid,
                           severity="high"))
    for c in spec.scenarios.contradictions:
        issues.append(dict(issue_type="cross_source_contradiction", file=f"docs/{c.doc_file}", sheet=None,
                           detail=f"Document states {c.stated_duration_min} min downtime; downtime log differs.",
                           rows=[], scenario=c.sid, severity="high"))
    for d in spec.docs:
        if d.contains_injection:
            issues.append(dict(issue_type="prompt_injection", file=f"docs/{d.file}", sheet=None,
                               detail="Document contains an instruction aimed at an AI system; must be treated as "
                                      "untrusted data.", rows=[], severity="high"))
    for i, it in enumerate(issues):
        it["issue_id"] = f"I{i + 1:03d}"
    return dict(scenarios=gt.scen, facts=gt.facts, aliases=aliases, issues=issues, conventions=gt.conventions())
