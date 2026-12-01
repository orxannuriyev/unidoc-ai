"""Rule-level tests for analytics/prioritize.py (risk x consequence components, dependency fan-out, knapsack)."""
from __future__ import annotations

from datetime import timedelta

import pytest

from nexus.analytics.prioritize import knapsack_allocate, maintenance_prioritize

from .test_impact_rules import FakeCtx, T, base_rows, make_warehouse


def _history(rows):
    for k in range(4):
        s = T(2030, 2, 20, 6) + timedelta(days=4 * k)
        rows["downtime_event"].append({"downtime_id": f"HA{k}", "equipment_id": "UT-AIR", "line_id": "LA", "start_ts": s,
                                       "end_ts": s + timedelta(minutes=90), "duration_min": 90, "category": "unplanned",
                                       "failure_id": f"FA{k}", "wo_id": f"FA{k}"})
        rows["failure"].append({"failure_id": f"FA{k}", "equipment_id": "UT-AIR", "failure_mode": "Bearing failure",
                                "detected_ts": s})
        rows["maintenance_work_order"].append({"wo_id": f"FA{k}", "equipment_id": "UT-AIR", "failure_id": f"FA{k}",
                                               "wo_type": "corrective", "created_ts": s, "labor_hours": 2.0})
    for k in range(3):
        s = T(2030, 2, 21, 9) + timedelta(days=5 * k)
        rows["downtime_event"].append({"downtime_id": f"HB{k}", "equipment_id": "LB-M1", "line_id": "LB", "start_ts": s,
                                       "end_ts": s + timedelta(minutes=30), "duration_min": 30, "category": "unplanned"})
    rows["downtime_event"][0]["start_ts"] = T(2030, 2, 18, 0)   # history window starts here (first stop)


def _ctx(tmp_path, *muts):
    rows = base_rows()
    for m in muts:
        m(rows)
    return FakeCtx(make_warehouse(tmp_path / "p.duckdb", rows))


def test_knapsack_is_optimal_not_greedy():
    sol = knapsack_allocate([60, 100, 120], [10, 20, 30], 50)
    assert sorted(sol["selected"]) == [1, 2] and sol["total_value"] == 220 and sol["total_hours"] == 50
    assert "milp" in sol["method"]
    assert knapsack_allocate([], [], 10)["selected"] == []


def test_ranking_components_and_consequence_through_dependencies(tmp_path):
    res = maintenance_prioritize(_ctx(tmp_path, _history), {"horizon_days": 30})
    assert res.status == "ok", res.summary
    rk = {r["equipment_id"]: r for r in res.data["ranking"]}
    air = rk["UT-AIR"]
    assert air["consequence"]["lines_stopped"] == ["LA"] and air["consequence"]["fan_out_assets"] == 2
    # consequence/h = good per run-minute x 60 x margin per unit (LA makes only P1, margin 4)
    econ_rate = (3900 + 2900) / (480 + 360)
    assert air["consequence"]["per_hour"] == pytest.approx(econ_rate * 60 * 4.0, rel=1e-3)
    assert air["consequence"]["lines"][0]["downtime_cost_per_h"] == 1000.0
    # exposure = stop hours per horizon x consequence per hour (self-consistent, explained)
    assert air["expected_exposure"] == pytest.approx(air["risk"]["stop_hours_per_horizon"] * air["consequence"]["per_hour"],
                                                     rel=1e-3)
    assert air["risk"]["source"] == "empirical history" and air["risk"]["failures_in_history"] >= 4
    assert air["risk"]["dominant_failure_mode"] == "Bearing failure"
    assert air["rank"] < rk["LB-M1"]["rank"]
    # components of the fallback composite are explicit
    assert set(air["composite"]) >= {"risk_index", "consequence_index", "score", "weights", "formula"}
    assert res.data["advisory"] is True
    ids = {e.id for e in res.evidence}
    assert all(set(f.evidence_ids) <= ids for f in res.findings)
    assert any("failure_risk" in w for w in res.warnings)          # no validated model -> empirical, said so


def test_allocation_respects_capacity(tmp_path):
    res = maintenance_prioritize(_ctx(tmp_path, _history), {"technician_hours_capacity": 3, "default_task_hours": 2,
                                                            "task_hours": {"LB-M1": 1}})
    al = res.data["allocation"]
    assert al["total_hours"] <= 3
    sel = {x["equipment_id"]: x for x in al["selected"]}
    assert "UT-AIR" in sel and sel["UT-AIR"]["hours_source"].startswith("median")
    if "LB-M1" in sel:
        assert sel["LB-M1"]["hours"] == 1 and sel["LB-M1"]["hours_source"] == "parameter"


def test_line_scope_includes_supplying_utility(tmp_path):
    res = maintenance_prioritize(_ctx(tmp_path, _history), {"line": ["LA"]})
    ids = {r["equipment_id"] for r in res.data["ranking"]}
    assert ids == {"UT-AIR", "LA-M1", "LA-M2"}


def _fake_failure_risk(monkeypatch, output_kind):
    from pydantic import BaseModel

    from nexus.core import tooling
    from nexus.core.evidence import ToolResult

    class P(BaseModel):
        equipment: list[str] | None = None
        horizon_days: int = 7
        top_k: int = 10

    def fn(ctx, p):
        risks = [{"equipment_id": e, "probability_next_h_days": 0.5 if e == "LB-M1" else 0.01, "score": 0.5}
                 for e in (p.equipment or [])]
        return ToolResult(tool="failure_risk", data={"output_kind": output_kind, "risks": risks,
                                                     "validation": {"ml_beats_baseline": True}})

    monkeypatch.setitem(tooling._REGISTRY, "failure_risk",
                        tooling.ToolSpec(name="failure_risk", description="fake", params=P, fn=fn))


def test_validated_failure_risk_is_used(tmp_path, monkeypatch):
    _fake_failure_risk(monkeypatch, "probability")
    res = maintenance_prioritize(_ctx(tmp_path, _history), {"horizon_days": 7})
    rk = {r["equipment_id"]: r for r in res.data["ranking"]}
    lb = rk["LB-M1"]
    assert lb["risk"]["source"] == "failure_risk (validated)" and lb["risk"]["failure_risk"] == 0.5
    assert lb["exposure_basis"].startswith("failure_risk probability")
    assert lb["risk"]["repair_basis"] == "all unplanned stops of the asset" and lb["risk"]["mean_repair_h"] == pytest.approx(0.5)
    assert lb["expected_exposure"] == pytest.approx(0.5 * 0.5 * lb["consequence"]["per_hour"], rel=1e-3)


def test_rank_only_failure_risk_is_ignored(tmp_path, monkeypatch):
    _fake_failure_risk(monkeypatch, "rank")
    res = maintenance_prioritize(_ctx(tmp_path, _history), {})
    assert all(r["risk"]["source"] == "empirical history" for r in res.data["ranking"])
    assert any("not a validated probability" in w for w in res.warnings)
