"""Rule-level tests for analytics/simulate.py (deterministic baseline, seeded Monte Carlo, scenario effects,
missing financial inputs) on the tiny synthetic warehouse of test_impact_rules."""
from __future__ import annotations

from datetime import timedelta

import pytest

from nexus.analytics.simulate import scenario_simulate

from .test_impact_rules import FakeCtx, T, base_rows, make_warehouse


def _history(rows):
    """UT-AIR fails every ~5 days over the month before the event (durations 60..150 min)."""
    for k in range(6):
        s = T(2030, 2, 8, 6) + timedelta(days=5 * k)
        d = 60 + 18 * k
        rows["downtime_event"].append({"downtime_id": f"H{k}", "equipment_id": "UT-AIR", "line_id": "LA", "start_ts": s,
                                       "end_ts": s + timedelta(minutes=d), "duration_min": d, "category": "unplanned",
                                       "reason_code": "UTIL"})


def _ctx(tmp_path, *muts, name="s.duckdb"):
    rows = base_rows()
    for m in muts:
        m(rows)
    return FakeCtx(make_warehouse(tmp_path / name, rows))


def _sc(res, name):
    return next(s for s in res.data["scenarios"] if s["scenario"] == name)


def test_forced_downtime_deterministic_and_missing_cost(tmp_path):
    c = _ctx(tmp_path)
    res = scenario_simulate(c, {"equipment": "LB-M1", "n_runs": 50, "scenarios": [{"kind": "downtime", "hours": 2}]})
    assert res.status == "ok" and res.data["simulated"] is True
    base, dt = _sc(res, "baseline"), _sc(res, "downtime")
    assert res.data["model"]["interval_mode"] == "none"               # no unplanned history for LB-M1
    assert base["deterministic"]["lost_good_units"] == 0
    # 120 min x scheduled fraction (480 / 1440) x good per run-minute (1990 / 480)
    expected = 120 * (480 / 1440) * (1990 / 480)
    assert dt["deterministic"]["lost_good_units"] == pytest.approx(expected, rel=1e-3)
    assert dt["monte_carlo"]["lost_good_units"]["p50"] == pytest.approx(expected, rel=1e-3)
    # no downtime cost parameter for LB -> unavailable, never invented
    assert dt["deterministic"]["downtime_cost"] is None
    assert dt["monte_carlo"]["downtime_cost"]["p50"] is None
    assert any("downtime_cost_per_hour unavailable for LB" in w for w in res.warnings)
    assert dt["deterministic"]["lost_margin"] == pytest.approx(expected * 1.0, rel=1e-3)     # P2 margin 5 - 4
    assert all(f.claim.startswith("SIMULATED") for f in res.findings)
    assert all(f.status.value == "inferred" for f in res.findings)


def test_monte_carlo_is_seeded_and_ordered(tmp_path):
    c = _ctx(tmp_path, _history)
    p = {"equipment": "UT-AIR", "n_runs": 300, "seed": 7, "start": "2030-03-11T20:00:00",
         "scenarios": [{"kind": "redundancy", "switchover_min": 0}, {"kind": "mtbf_improvement", "improvement_pct": 100},
                       {"kind": "failure_recurrence", "occurrences": 2}]}
    a, b = scenario_simulate(c, p), scenario_simulate(c, p)
    assert a.data["scenarios"] == b.data["scenarios"]                  # reproducible
    base = _sc(a, "baseline")["monte_carlo"]["lost_good_units"]
    assert base["p10"] <= base["p50"] <= base["p90"] and base["p90"] > 0
    assert a.data["model"]["interval_mode"] == "bootstrap" and a.data["model"]["affected_lines"] == ["LA"]
    red = _sc(a, "redundancy")
    assert red["monte_carlo"]["lost_good_units"]["p90"] == 0          # backup covers the line immediately
    assert red["monte_carlo"]["asset_downtime_h"]["p50"] == base_asset_p50(a)   # the asset itself still fails
    assert red["delta_vs_baseline"]["lost_good_units"]["mean"] < 0
    imp = _sc(a, "mtbf_improvement")
    assert imp["monte_carlo"]["lost_good_units"]["mean"] < base["mean"]
    rec = _sc(a, "failure_recurrence")
    assert rec["delta_vs_baseline"]["asset_downtime_h"]["p10"] > 0       # paired: always more downtime
    assert a.data["seed"] == 7 and a.data["n_runs"] == 300
    assert a.data["assumptions"] and any("SIMULATED" in x for x in a.data["assumptions"])


def base_asset_p50(res):
    return _sc(res, "baseline")["monte_carlo"]["asset_downtime_h"]["p50"]


def test_demand_and_rate_scenarios(tmp_path):
    c = _ctx(tmp_path)
    res = scenario_simulate(c, {"equipment": "UT-AIR", "n_runs": 20, "start": "2030-03-11T20:00:00", "horizon_days": 5,
                                "scenarios": [{"kind": "demand", "demand_change_pct": 300},
                                              {"kind": "line_rate", "rate_change_pct": -100, "line": "LA"},
                                              {"kind": "downtime", "hours": 10, "at_day": 1}]})
    base = _sc(res, "baseline")["deterministic"]
    dem = _sc(res, "demand")["deterministic"]
    assert dem["late_orders"] >= base["late_orders"]
    assert dem["fill_rate"] is None or base["fill_rate"] is None or dem["fill_rate"] <= base["fill_rate"]
    rate = _sc(res, "line_rate")["deterministic"]
    assert rate["late_orders"] >= base["late_orders"]
    dt = _sc(res, "downtime")["deterministic"]
    assert dt["downtime_cost"] is not None and dt["downtime_cost"] >= 10 * 1000.0   # LA rate 1000/h
    assert res.data["model"]["orders_in_horizon"] >= 1


def test_pm_interval_without_effect_warns(tmp_path):
    c = _ctx(tmp_path, _history)
    res = scenario_simulate(c, {"equipment": "UT-AIR", "n_runs": 20, "scenarios": [{"kind": "pm_interval",
                                                                                     "pm_interval_change_pct": -50}]})
    assert any("not estimable" in w for w in res.warnings)


def test_needs_target(tmp_path):
    assert scenario_simulate(_ctx(tmp_path), {}).status == "insufficient"
