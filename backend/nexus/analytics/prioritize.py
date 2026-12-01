"""Maintenance prioritization (``maintenance_prioritize`` tool): risk x consequence, explained.

For every asset in scope:

* **Risk** — a validated per-asset risk from the ``failure_risk`` tool when that tool reports a validated
  model; otherwise empirical rates from history: failures per 30 days, unplanned stop hours per 30 days
  (failures + minor stops), recurrence of the dominant failure mode, and the renewal "due ratio"
  (days since last failure / median interval). Empirical rates are NOT probabilities.
* **Consequence** — the contribution margin per hour of every production line the asset stops (own line +
  lines reached through recorded FEEDS / SUPPLIES_UTILITY dependencies), from recent MES good-output rate x
  product margin (price - cost); the downtime cost rate parameter is reported alongside. Criticality
  (A/B/C) and dependency fan-out are shown as components.
* **Score** — expected exposure per horizon = stop hours per horizon x consequence per hour (currency),
  primary ranking key. Where it cannot be computed, a transparent composite index
  (risk index x consequence index with stated weights) is used and labelled as such.
* Optional **technician-hours allocation**: 0/1 knapsack via ``scipy.optimize.milp`` maximising covered
  exposure under a capacity (task hours from parameters, else median recorded labour hours).

All output is advisory.
"""
from __future__ import annotations

from datetime import datetime, timedelta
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
    as_list,
    dependency_closure,
    group_incidents,
    is_null,
    iso,
    line_economics,
    num,
    recs,
    resolve_window,
    rnd,
    select_downtime,
    to_dt,
)

__all__ = ["PrioritizeParams", "maintenance_prioritize", "knapsack_allocate"]

CRIT_WEIGHT = {"a": 3.0, "b": 2.0, "c": 1.0}


class PrioritizeParams(BaseModel):
    """Parameters of the ``maintenance_prioritize`` tool."""

    site: list[str] | None = None
    line: list[str] | None = None
    equipment: list[str] | None = None
    start: datetime | None = Field(default=None, description="history window start (default: all history)")
    end: datetime | None = Field(default=None, description="history window end (default: as_of)")
    time_expression: str | None = None
    timezone: str | None = None
    horizon_days: float = Field(default=30.0, ge=1, le=365, description="exposure horizon")
    technician_hours_capacity: float | None = Field(default=None, gt=0, description="hours available for allocation")
    task_hours: dict[str, float] | None = Field(default=None, description="equipment_id -> planned task hours")
    default_task_hours: float | None = Field(default=None, gt=0, description="hours for assets without recorded labour")
    top_n: int = Field(default=15, ge=1, le=200)
    use_failure_risk: bool = True
    weights: dict[str, float] = Field(default_factory=lambda: {"criticality": 0.4, "fan_out": 0.2, "margin": 0.4},
                                      description="composite consequence index weights (fallback only)")
    language: Literal["en", "az"] = "en"

    @field_validator("site", "line", "equipment", mode="before")
    @classmethod
    def _lists(cls, v: Any) -> list[str] | None:
        return as_list(v)


def knapsack_allocate(values: list[float], hours: list[float], capacity: float) -> dict[str, Any]:
    """0/1 knapsack with scipy.optimize.milp (falls back to greedy value/hour when scipy is absent)."""
    n = len(values)
    if n == 0:
        return {"selected": [], "method": "none", "total_value": 0.0, "total_hours": 0.0}
    v = np.asarray(values, float)
    h = np.asarray(hours, float)
    try:
        from scipy.optimize import Bounds, LinearConstraint, milp  # noqa: PLC0415

        res = milp(c=-v, constraints=[LinearConstraint(h.reshape(1, -1), -np.inf, capacity)],
                   integrality=np.ones(n), bounds=Bounds(0, 1))
        if res.success and res.x is not None:
            sel = [i for i in range(n) if res.x[i] > 0.5]
            return {"selected": sel, "method": "scipy.optimize.milp (0/1 knapsack)", "optimal": True,
                    "total_value": float(v[sel].sum()), "total_hours": float(h[sel].sum())}
    except Exception:
        pass
    order = sorted(range(n), key=lambda i: -(v[i] / h[i] if h[i] > 0 else np.inf))
    sel, used = [], 0.0
    for i in order:
        if used + h[i] <= capacity:
            sel.append(i)
            used += h[i]
    return {"selected": sorted(sel), "method": "greedy value/hour (scipy unavailable)", "optimal": False,
            "total_value": float(v[sel].sum()), "total_hours": float(used)}


def _external_risk(data: InvestigationData, eqs: list[str], horizon: float) -> tuple[dict[str, dict[str, Any]], str | None]:
    """Validated per-asset failure probabilities from the ``failure_risk`` tool, when registered and validated.

    Accepted only when the tool reports calibrated probabilities (``output_kind == "probability"``) backed by a
    validation that was possible; a rank-only / unvalidated output is ignored (empirical rates are used instead).
    """
    try:
        from nexus.core.tooling import registry, run_tool  # noqa: PLC0415
    except Exception:
        return {}, None
    if "failure_risk" not in registry():
        return {}, "failure_risk tool not registered: empirical rates used"
    h = int(max(1, min(60, round(horizon))))
    res = run_tool(data.ctx, "failure_risk", {"equipment": eqs, "horizon_days": h, "top_k": min(200, max(1, len(eqs)))})
    if res.status != "ok" or not isinstance(res.data, dict):
        return {}, f"failure_risk returned no result ({res.status}): empirical rates used"
    d = res.data
    val = d.get("validation") or {}
    if d.get("output_kind") != "probability" or val.get("insufficient"):
        return {}, "failure_risk output is not a validated probability (rank only / validation insufficient): empirical rates used"
    out = {}
    for it in d.get("risks") or []:
        if isinstance(it, dict) and it.get("equipment_id") and num(it.get("probability_next_h_days")) is not None:
            out[str(it["equipment_id"])] = {"value": float(it["probability_next_h_days"]), "horizon_days": h,
                                            "source": "failure_risk", "evidence_tool": "failure_risk"}
    return out, None if out else "failure_risk returned no per-asset probabilities: empirical rates used"


@tool("maintenance_prioritize",
      "Rank equipment for maintenance by risk x consequence: validated failure risk (else empirical failure / stop rates, "
      "recurrence), consequence from contribution margin per hour of every line the asset stops (own line + recorded "
      "dependencies), criticality and fan-out; optional technician-hours allocation (0/1 knapsack, scipy milp). "
      "Each score is explained by its components; advisory only.",
      PrioritizeParams, category="investigation")
def maintenance_prioritize(ctx: Any, params: PrioritizeParams | dict[str, Any]) -> ToolResult:
    p = params if isinstance(params, PrioritizeParams) else PrioritizeParams.model_validate(params or {})
    data = InvestigationData(ctx)
    try:
        return _prioritize(data, p)
    finally:
        data.close()


def _prioritize(data: InvestigationData, p: PrioritizeParams) -> ToolResult:
    ev = EvidenceBook("maintenance_prioritize", data.version)
    warnings: list[str] = []
    eq_df = data.equipment()
    if not len(eq_df):
        msg = "No equipment master data: prioritization impossible."
        return ToolResult(tool="maintenance_prioritize", status="insufficient", summary=msg,
                          findings=[Finding(id="F1", claim=msg, status=FindingStatus.insufficient)])
    cands = []
    for r in eq_df.to_dict("records"):
        e, l = str(r["equipment_id"]), r.get("line_id")
        if p.equipment and e not in p.equipment:
            continue
        if p.line and str(l) not in p.line:
            # utilities on another line still count when they supply a line in scope
            info, _ = dependency_closure(data, e, "downstream")
            if not any(str((data.equipment_row(n) or {}).get("line_id")) in p.line for n in info):
                continue
        if p.site and data.site_of_line(l) not in p.site:
            continue
        cands.append(r)
    if not cands:
        msg = "No equipment in the requested scope."
        return ToolResult(tool="maintenance_prioritize", status="insufficient", summary=msg,
                          findings=[Finding(id="F1", claim=msg, status=FindingStatus.insufficient)])
    tz, tzw = data.scope_tz(p.line or [], p.site or [])
    warnings += tzw
    as_of = data.as_of()
    ws, we, ww, wl = resolve_window(data, p.start, p.end, p.time_expression, as_of, tz, p.timezone)
    warnings += ww
    we = we or as_of
    if ws is None:
        try:
            ws = to_dt(data.con.execute("SELECT min(start_ts) FROM main.downtime_event").fetchone()[0])
        except Exception:
            ws = None
    span_days = max(1.0, (we - ws).total_seconds() / 86400.0) if (ws and we) else None
    if span_days is None:
        msg = "History window could not be determined."
        return ToolResult(tool="maintenance_prioritize", status="insufficient", summary=msg,
                          findings=[Finding(id="F1", claim=msg, status=FindingStatus.insufficient)])
    H = p.horizon_days
    eq_ids = [str(c["equipment_id"]) for c in cands]
    ext, ext_note = _external_risk(data, eq_ids, H) if p.use_failure_risk else ({}, None)
    if ext_note:
        warnings.append(ext_note)
    # history
    fails = data.table("failure", ["failure_id", "equipment_id", "failure_mode", "detected_ts"],
                       "detected_ts >= ? AND detected_ts < ?", [ws, we], order="detected_ts")
    dt_all, _ = select_downtime(data, start=ws, end=we, category="unplanned")
    wo = data.table("maintenance_work_order", ["wo_id", "equipment_id", "wo_type", "labor_hours", "started_ts", "completed_ts"],
                    "created_ts >= ? AND created_ts < ?", [ws, we])
    fin = FinancialParameters(data)
    econ_cache: dict[str, dict[str, Any]] = {}
    rows = []
    for c in cands:
        e = str(c["equipment_id"])
        f_e = fails[fails["equipment_id"].astype(str) == e]
        n_f = int(len(f_e))
        ts = [to_dt(x) for x in f_e["detected_ts"]]
        ts = [x for x in ts if x]
        iv = [(b - a).total_seconds() / 86400 for a, b in zip(ts, ts[1:])]
        dom_mode, dom_n = None, 0
        if n_f:
            vc = f_e["failure_mode"].dropna().astype(str).value_counts()
            if len(vc):
                dom_mode, dom_n = str(vc.index[0]), int(vc.iloc[0])
        d_e = dt_all[dt_all["equipment_id"].astype(str) == e]
        incs = group_incidents(d_e) if len(d_e) else []
        stop_h = sum(i.max_minutes for i in incs) / 60.0
        stop_h_h = stop_h / span_days * H
        fail_h = sum(i.max_minutes for i in incs if i.failure_ids or i.wo_ids) / 60.0
        repairs = [i.max_minutes / 60.0 for i in incs if i.failure_ids or i.wo_ids]
        repair_basis = "failure-linked stops" if repairs else None
        if not repairs:
            w_e = wo[(wo["equipment_id"].astype(str) == e) & (wo["wo_type"].astype(str).str.lower() == "corrective")]
            for r in recs(w_e):
                a, b = to_dt(r.started_ts), to_dt(r.completed_ts)
                if a and b and b > a:
                    repairs.append((b - a).total_seconds() / 3600)
            repair_basis = "corrective work orders (started -> completed)" if repairs else None
        if not repairs and incs:
            repairs = [i.max_minutes / 60.0 for i in incs]
            repair_basis = "all unplanned stops of the asset"
        lam = n_f / span_days * H
        due_ratio = None
        if ts and iv:
            due_ratio = ((we - ts[-1]).total_seconds() / 86400) / float(np.median(iv)) if np.median(iv) > 0 else None
        # consequence: lines stopped by this asset
        info, dep_rows = dependency_closure(data, e, "downstream")
        lines = []
        for n in info:
            ln = (data.equipment_row(n) or {}).get("line_id")
            if not is_null(ln) and str(ln) not in lines and num((data.line_row(ln) or {}).get("nominal_rate_per_hour")):
                lines.append(str(ln))
        margin_h, cost_h, line_detail, missing = 0.0, 0.0, [], []
        for l in lines:
            if l not in econ_cache:
                econ_cache[l] = line_economics(data, l, before=we, lookback_days=28)
            ec = econ_cache[l]
            mph = None
            if ec["good_per_run_min"] is not None and ec["product_mix"]:
                mu = 0.0
                ok = True
                for pid, share in ec["product_mix"].items():
                    pr = data.product_row(pid) or {}
                    pp, pc = num(pr.get("unit_price")), num(pr.get("unit_cost"))
                    if pp is None or pc is None:
                        ok = False
                        missing.append(f"price/cost of {pid}")
                        break
                    mu += share * (pp - pc)
                mph = ec["good_per_run_min"] * 60.0 * mu if ok else None
            else:
                missing.append(f"MES runs of {l}")
            rate, _row, notes = fin.rate_per_hour([e, l, data.site_of_line(l)])
            warnings += notes
            line_detail.append({"line_id": l, "margin_per_h": rnd(mph, 2), "downtime_cost_per_h": rate})
            margin_h = margin_h + mph if (mph is not None and margin_h is not None) else None
            cost_h = cost_h + rate if (rate is not None and cost_h is not None) else None
        if not lines:
            margin_h, cost_h = 0.0, 0.0
        consequence_h = margin_h if margin_h is not None else cost_h
        cons_basis = "contribution margin/h" if margin_h is not None else ("downtime cost rate/h" if cost_h is not None else None)
        mean_rep = float(np.mean(repairs)) if repairs else None
        if e in ext and mean_rep is not None and consequence_h is not None:
            # validated probability of >= 1 failure in the tool's horizon x consequence of one failure
            exposure = ext[e]["value"] * mean_rep * consequence_h
            exposure_basis = (f"failure_risk probability ({ext[e]['horizon_days']} d) x mean repair h x consequence/h")
        else:
            exposure = stop_h_h * consequence_h if consequence_h is not None else None
            exposure_basis = "empirical stop h per horizon x consequence/h"
        crit = str(c.get("criticality") or "").strip().lower()
        rows.append({
            "equipment_id": e, "name": c.get("name"), "line_id": c.get("line_id"), "equipment_type": c.get("equipment_type"),
            "criticality": c.get("criticality"),
            "risk": {"source": "failure_risk (validated)" if e in ext else "empirical history",
                     "failure_risk": ext.get(e, {}).get("value"),
                     "failures_in_history": n_f, "failures_per_horizon": rnd(lam, 4),
                     "unplanned_stop_incidents": len(incs), "stop_hours_per_horizon": rnd(stop_h_h, 4),
                     "failure_stop_hours": rnd(fail_h, 3), "mean_repair_h": rnd(float(np.mean(repairs)), 3) if repairs else None,
                     "repair_basis": repair_basis,
                     "dominant_failure_mode": dom_mode, "dominant_mode_count": dom_n,
                     "median_interval_days": rnd(float(np.median(iv)), 2) if iv else None,
                     "due_ratio": rnd(due_ratio, 3)},
            "consequence": {"lines_stopped": lines, "fan_out_assets": len(info) - 1, "lines": line_detail,
                            "per_hour": rnd(consequence_h, 2), "basis": cons_basis,
                            "criticality_weight": CRIT_WEIGHT.get(crit), "missing_inputs": sorted(set(missing))},
            "expected_exposure": rnd(exposure, 2), "exposure_basis": exposure_basis,
            "_dep_rows": dep_rows, "_fail_rows": f_e, "_dt_rows": d_e,
        })
    # composite index (fallback, explicit weights)
    w = p.weights
    max_stop = max((r["risk"]["stop_hours_per_horizon"] or 0) for r in rows) or 1.0
    max_fan = max(r["consequence"]["fan_out_assets"] for r in rows) or 1
    max_m = max((r["consequence"]["per_hour"] or 0) for r in rows) or 1.0
    for r in rows:
        risk_idx = (r["risk"]["failure_risk"] if r["risk"]["failure_risk"] is not None
                    else (r["risk"]["stop_hours_per_horizon"] or 0) / max_stop)
        cw = r["consequence"]["criticality_weight"]
        cons_idx = (w.get("criticality", 0) * ((cw or 1.0) / 3.0) + w.get("fan_out", 0) * (r["consequence"]["fan_out_assets"] / max_fan)
                    + w.get("margin", 0) * ((r["consequence"]["per_hour"] or 0) / max_m)) / (sum(w.values()) or 1.0)
        r["composite"] = {"risk_index": rnd(risk_idx, 4), "consequence_index": rnd(cons_idx, 4),
                          "score": rnd(risk_idx * cons_idx, 4), "weights": w,
                          "formula": "risk_index x consequence_index; risk_index = stop_h / max stop_h (or validated "
                                     "failure_risk); consequence_index = Σ w_k x normalised component"}
    rows.sort(key=lambda r: (r["expected_exposure"] is None, -(r["expected_exposure"] or 0), -r["composite"]["score"],
                             r["equipment_id"]))
    for k, r in enumerate(rows, start=1):
        r["rank"] = k
    # evidence
    all_fail = [r["_fail_rows"] for r in rows if len(r["_fail_rows"])]
    f_eid = ev.records("failure", pd.concat(all_fail), "Failure history used for risk") if all_fail else None
    all_dt = [r["_dt_rows"] for r in rows if len(r["_dt_rows"])]
    d_eid = ev.records("downtime_event", pd.concat(all_dt), "Unplanned stop history used for risk",
                       ["downtime_id", "equipment_id", "line_id", "start_ts", "duration_min", "reason_code"]) if all_dt else None
    run_recs = [e["records"] for e in econ_cache.values() if len(e["records"])]
    r_eid = ev.records("production_run", pd.concat(run_recs), "MES runs used for line margin/h",
                       ["run_id", "line_id", "product_id", "run_time_min", "good_qty"]) if run_recs else None
    p_eid = ev.records("product", data.products(), "Product prices and standard costs") if len(data.products()) else None
    c_eid = ev.computation("Maintenance priority scores",
                           "expected_exposure = stop_hours_per_horizon x consequence_per_hour; stop_hours_per_horizon = "
                           "Σ unplanned stop incident hours / history_days x horizon; consequence_per_hour = Σ_lines "
                           "good_per_run_min x 60 x Σ_p mix_p x (price_p - cost_p)",
                           {"history": {"start": iso(ws), "end": iso(we), "days": rnd(span_days, 2)}, "horizon_days": H,
                            "rows": [{k: v for k, v in r.items() if not k.startswith("_")} for r in rows[:p.top_n]]},
                           [{"equipment_id": r["equipment_id"], "rank": r["rank"], "expected_exposure": r["expected_exposure"]}
                            for r in rows[:p.top_n]])
    base_eids = [x for x in (c_eid, f_eid, d_eid, r_eid, p_eid) if x]
    for r in rows:
        r["evidence_ids"] = base_eids
        if len(r["_dep_rows"]):
            r["evidence_ids"] = base_eids + [ev.records("equipment_dependency", r["_dep_rows"],
                                                         f"Dependencies of {r['equipment_id']}")]
        for k in ("_dep_rows", "_fail_rows", "_dt_rows"):
            r.pop(k, None)
    # allocation
    allocation = None
    if p.technician_hours_capacity:
        items, vals, hrs, skipped = [], [], [], []
        use_exposure = all(r["expected_exposure"] is not None for r in rows[:p.top_n])
        for r in rows[:p.top_n]:
            e = r["equipment_id"]
            hours = (p.task_hours or {}).get(e)
            src = "parameter" if hours is not None else None
            if hours is None:
                lh = wo[(wo["equipment_id"].astype(str) == e)]["labor_hours"].dropna()
                prev = wo[(wo["equipment_id"].astype(str) == e) & (wo["wo_type"].astype(str).str.lower() == "preventive")]["labor_hours"].dropna()
                if len(prev):
                    hours, src = float(prev.median()), "median preventive labour hours"
                elif len(lh):
                    hours, src = float(lh.median()), "median recorded labour hours"
                elif p.default_task_hours:
                    hours, src = p.default_task_hours, "default_task_hours parameter"
            if not hours or hours <= 0:
                skipped.append(e)
                continue
            val = r["expected_exposure"] if use_exposure else r["composite"]["score"]
            items.append({"equipment_id": e, "hours": rnd(hours, 2), "hours_source": src, "value": val})
            vals.append(float(val or 0))
            hrs.append(float(hours))
        sol = knapsack_allocate(vals, hrs, p.technician_hours_capacity)
        chosen = [items[i] for i in sol["selected"]]
        allocation = {"capacity_h": p.technician_hours_capacity, "method": sol["method"], "optimal": sol.get("optimal"),
                      "value_basis": "expected exposure (currency)" if use_exposure else "composite score",
                      "selected": chosen, "total_hours": rnd(sol["total_hours"], 2), "total_value": rnd(sol["total_value"], 2),
                      "not_selected": [x for i, x in enumerate(items) if i not in sol["selected"]],
                      "skipped_no_task_hours": skipped,
                      "note": "Advisory: covered value = exposure addressed if each selected task fully prevents its "
                              "asset's stops over the horizon (upper bound)."}
        if skipped:
            warnings.append(f"no task hours for {skipped}: excluded from allocation (set task_hours or default_task_hours)")
    top = rows[:p.top_n]
    findings = []
    for r in top[:min(5, len(top))]:
        rk = r["risk"]
        cq = r["consequence"]
        if r["expected_exposure"] is not None:
            claim = (f"Priority {r['rank']}: {r['equipment_id']} ({r['name']}) — expected exposure "
                     f"{r['expected_exposure']:,.0f} per {H:g} days = {rk['stop_hours_per_horizon']:,.2f} stop h x "
                     f"{cq['per_hour']:,.0f}/h ({cq['basis']}; lines {', '.join(cq['lines_stopped']) or 'none'}); "
                     f"{rk['failures_in_history']} failure(s) in history, criticality {r['criticality']}.")
        else:
            claim = (f"Priority {r['rank']}: {r['equipment_id']} ({r['name']}) — composite score {r['composite']['score']} "
                     f"(consequence/h unavailable: {', '.join(cq['missing_inputs']) or 'no data'}).")
        findings.append(Finding(id=f"F{len(findings) + 1}", claim=claim, status=FindingStatus.inferred,
                                evidence_ids=r["evidence_ids"][:6], basis=CauseBasis.statistical,
                                notes="empirical rates projected to the horizon; advisory"))
    if allocation:
        findings.append(Finding(id=f"F{len(findings) + 1}",
                                claim=f"With {p.technician_hours_capacity:g} technician hours, the {allocation['method']} "
                                      f"selects {', '.join(x['equipment_id'] for x in allocation['selected']) or 'nothing'} "
                                      f"({allocation['total_hours']} h, covered value {allocation['total_value']:,.0f}).",
                                status=FindingStatus.inferred, evidence_ids=[c_eid], basis=CauseBasis.statistical,
                                notes="advisory optimisation"))
    chart = ChartSpec(type="bar", title=f"Maintenance priority (expected exposure per {H:g} days)", x="equipment_id",
                      y=["expected_exposure"], data=[{"equipment_id": r["equipment_id"], "expected_exposure": r["expected_exposure"],
                                                      "composite": r["composite"]["score"], "rank": r["rank"]} for r in top],
                      evidence_ids=[c_eid]).model_dump()
    summary = f"{len(rows)} asset(s) ranked by risk x consequence over {H:g}-day horizon (history {span_days:.0f} d). Top: " + \
              "; ".join(f"{r['rank']}. {r['equipment_id']} ({_m(r['expected_exposure'])})" for r in top[:5])
    return ToolResult(tool="maintenance_prioritize", status="ok", summary=summary,
                      data={"ranking": top, "all_count": len(rows), "allocation": allocation,
                            "history_window": {"start": iso(ws), "end": iso(we), "days": rnd(span_days, 2), "label": wl},
                            "horizon_days": H, "advisory": True,
                            "assumptions": ["Past unplanned stop rates are projected unchanged to the horizon (empirical, "
                                            "not a validated prediction) unless failure_risk reports a validated model.",
                                            "A stop of the asset stops every dependent production line (no buffers).",
                                            "Consequence uses recent good-output rate and product mix (28 days)."]},
                      evidence=ev.items, findings=findings, warnings=list(dict.fromkeys(warnings)),
                      coverage={"equipment_in_scope": len(rows), "history_days": rnd(span_days, 2),
                                "failure_rows": int(len(fails)), "downtime_rows": int(len(dt_all))},
                      charts=[chart])


def _m(v: float | None) -> str:
    return "n/a" if v is None else f"{v:,.0f}"
