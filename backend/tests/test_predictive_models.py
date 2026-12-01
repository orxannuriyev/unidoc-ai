"""quality_risk, production_forecast, order_delay_risk and the statistical building blocks (synthetic data)."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from nexus.analytics import predictive as P
from nexus.core.evidence import CauseBasis, FindingStatus
from nexus.core.tooling import registry, run_tool
from tests.test_stats_helpers import make_db


def test_tools_registered() -> None:
    reg = registry()
    for name in ("failure_risk", "production_forecast", "quality_risk", "order_delay_risk"):
        assert name in reg and reg[name].category == "analytics" and reg[name].read_only


# --------------------------------------------------------------------------- building blocks


def test_weibull_mle_with_censoring_recovers_parameters() -> None:
    rng = np.random.default_rng(0)
    t = 30.0 * rng.weibull(2.0, 600)
    obs = t < 40
    fit = P.fit_weibull(np.minimum(t, 40), obs)
    assert fit["shape_k"] == pytest.approx(2.0, rel=0.15) and fit["scale_lambda_days"] == pytest.approx(30.0, rel=0.1)
    p = P.weibull_conditional(np.array([0.0, 30.0]), 7, 2.0, 30.0)
    assert p[0] == pytest.approx(1 - np.exp(-(7 / 30) ** 2)) and p[1] > p[0]       # increasing hazard (k > 1)
    assert "insufficient" in P.fit_weibull([5, 6], [True, False])


def test_kaplan_meier_median() -> None:
    km = P.kaplan_meier([1, 2, 3, 4, 5, 6], [True, True, False, True, True, True])
    # S: 5/6, 4/6, (censor at 3), 4/6*2/3=0.444 at t=4 -> median 4
    assert km["median_days"] == 4 and km["curve"][0]["survival"] == pytest.approx(5 / 6, abs=1e-4)


def test_beta_binomial_prior() -> None:
    rng = np.random.default_rng(1)
    p = rng.beta(2, 60, 40)
    n = np.full(40, 400.0)
    d = rng.binomial(400, p).astype(float)
    fit = P.fit_beta_binomial(d, n)
    assert fit["prior_mean"] == pytest.approx(2 / 62, rel=0.25) and 20 < fit["prior_strength"] < 200
    flat = P.fit_beta_binomial(np.full(30, 8.0), np.full(30, 400.0))     # no over-dispersion -> very strong prior
    assert flat["prior_strength"] > 1e3


# --------------------------------------------------------------------------- quality_risk


@pytest.fixture(scope="module")
def qdb(tmp_path_factory: pytest.TempPathFactory) -> Path:
    rng = np.random.default_rng(5)
    batches, insp, defects = [], [], []
    k = 0
    lots = [(f"LA-{i}", "LA", "SUP-1", 0.02, 6) for i in range(10)] + [("BADLOT", "LA", "SUP-2", 0.10, 6),
                                                                         ("TINY", "LA", "SUP-2", 0.15, 1)] \
        + [(f"LB-{i}", "LB", "SUP-1", 0.06, 6) for i in range(10)]
    for lot, line, sup, rate, nb in lots:
        for _ in range(nb):
            k += 1
            batches.append({"batch_id": f"B{k}", "line_id": line, "product_id": "P1", "material_lot": lot, "supplier": sup,
                            "produced_ts": pd.Timestamp("2026-01-01") + pd.Timedelta(hours=6 * k)})
            n = 30.0 if lot == "TINY" else 100.0
            d = float(rng.binomial(int(n), rate))
            insp.append({"inspection_id": f"Q{k}", "batch_id": f"B{k}", "inspected_ts": pd.Timestamp("2026-01-01") + pd.Timedelta(hours=6 * k + 1),
                         "inspected_qty": n, "defect_qty": d})
            if d:
                defects.append({"defect_id": f"Q{k}", "inspection_id": f"Q{k}", "count": d,
                                "defect_type": "voids" if lot == "BADLOT" else ("scratch" if k % 2 else "dent")})
    insp.append({"inspection_id": "QX", "batch_id": "B1", "inspected_qty": 0.0, "defect_qty": 1.0})  # invalid -> excluded
    return make_db(tmp_path_factory.mktemp("q") / "w.duckdb",
                   {"product_batch": batches, "quality_inspection": insp, "defect": defects}, as_of="2026-03-01T00:00:00")


def test_quality_risk_flags_bad_lot_within_peer_group(qdb: Path) -> None:
    res = P.quality_risk(qdb, {"group_by": "material_lot"})
    assert res.status == "ok"
    assert res.data["flagged"] == ["BADLOT"]                 # LB lots are high but normal for their line
    g = {r["material_lot"]: r for r in res.data["groups"]}
    bad = g["BADLOT"]
    assert bad["peer"] == "LA" and bad["credible_95"][0] > bad["peer_rate_excluding_group"]
    assert bad["credible_95"][0] <= bad["posterior_mean"] <= bad["credible_95"][1]
    assert bad["posterior_mean"] < bad["defect_rate"]          # shrinkage towards the peer prior
    assert bad["dominant_defects"][0]["defect_type"] == "voids"
    assert not g.get("TINY", {}).get("flagged", False)         # below min_inspected
    f = res.findings[0]
    assert f.status == FindingStatus.inferred and f.basis == CauseBasis.statistical and "causation" in f.notes
    ev = {e.id: e for e in res.evidence}
    tables = {ev[i].table for i in bad["evidence_ids"]}
    assert {"quality_inspection", "product_batch", "defect"} <= tables
    qi = next(ev[i] for i in bad["evidence_ids"] if ev[i].table == "quality_inspection")
    assert len(qi.record_ids) == 6
    assert res.coverage["excluded"]["invalid_quantities"] == 1


def test_quality_risk_other_groupings(qdb: Path) -> None:
    res = P.quality_risk(qdb, {"group_by": "line_id"})
    assert res.data["peer_by"] == "none" and {r["line_id"] for r in res.data["groups"]} == {"LA", "LB"}
    assert res.data["flagged"] == ["LB"]
    res2 = run_tool(qdb, "quality_risk", {"group_by": "supplier", "line": ["LA"]})
    assert res2.status == "ok" and res2.data["flagged"] == ["SUP-2"]


# --------------------------------------------------------------------------- production_forecast + order_delay_risk


AS_OF = pd.Timestamp("2026-04-10 12:00")


@pytest.fixture(scope="module")
def pdb(tmp_path_factory: pytest.TempPathFactory) -> Path:
    rng = np.random.default_rng(9)
    days = pd.date_range("2026-01-01", "2026-04-09", freq="D")
    runs, dts = [], []
    for i, d in enumerate(days):
        base = 1000.0 if d.dayofweek < 5 else 500.0
        planned = (i % 10 == 3)
        if planned:
            dts.append({"downtime_id": f"PM{i}", "equipment_id": "E1", "line_id": "L1", "start_ts": d + pd.Timedelta(hours=8),
                        "duration_min": 240.0, "category": "planned"})
        q = base * (0.6 if planned else 1.0) + rng.normal(0, 15)
        for prod, share in (("P1", 0.7), ("P2", 0.3)):
            runs.append({"run_id": f"R{i}{prod}", "line_id": "L1", "product_id": prod, "start_ts": d + pd.Timedelta(hours=6),
                         "end_ts": d + pd.Timedelta(hours=14), "produced_qty": round(q * share), "good_qty": round(q * share)})
    # scheduled future run for P3 only (planned quantity, no output yet)
    runs.append({"run_id": "RF1", "line_id": "L2", "product_id": "P3", "start_ts": pd.Timestamp("2026-04-12 06:00"),
                 "end_ts": pd.Timestamp("2026-04-12 14:00"), "planned_qty": 60.0})
    dts.append({"downtime_id": "PMF", "equipment_id": "E1", "line_id": "L1", "start_ts": pd.Timestamp("2026-04-13 08:00"),
                "duration_min": 240.0, "category": "planned"})
    orders = [
        {"order_id": "O1", "customer_id": "C1", "product_id": "P3", "qty": 10.0, "due_date": "2026-04-09", "status": "Open", "unit_price": 2.0},
        {"order_id": "O2", "customer_id": "C1", "product_id": "P3", "qty": 50.0, "due_date": "2026-04-11", "status": "Open", "unit_price": 2.0},
        {"order_id": "O3", "customer_id": "C2", "product_id": "P3", "qty": 100.0, "due_date": "2026-04-12", "status": "open",
         "unit_price": 2.0, "late_penalty_per_day": 7.0, "currency": "AZN"},
        {"order_id": "O4", "customer_id": "C2", "product_id": "P3", "qty": 30.0, "due_date": "2026-04-13", "status": "Backorder", "unit_price": 2.0},
        {"order_id": "O5", "customer_id": "C2", "product_id": "P3", "qty": 999.0, "due_date": "2026-04-11", "status": "Shipped",
         "ship_date": "2026-04-10"},
        {"order_id": "O6", "customer_id": "C2", "product_id": "P3", "qty": 999.0, "due_date": "2026-04-11", "status": "Cancelled"},
        {"order_id": "O7", "customer_id": "C1", "product_id": "P1", "qty": 1500.0, "due_date": "2026-04-14", "status": "Open", "unit_price": 3.0},
        {"order_id": "O8", "customer_id": "C1", "product_id": "P9", "qty": 5.0, "due_date": "2026-04-14", "status": "Open"},
    ]
    inv = [{"product_id": "P3", "warehouse": "W1", "snapshot_date": "2026-04-09", "on_hand_qty": 999.0, "safety_stock": 0.0},
           {"product_id": "P3", "warehouse": "W1", "snapshot_date": "2026-04-10", "on_hand_qty": 70.0, "safety_stock": 20.0},
           {"product_id": "P3", "warehouse": "W2", "snapshot_date": "2026-04-10", "on_hand_qty": 30.0, "safety_stock": 0.0},
           {"product_id": "P1", "warehouse": "W1", "snapshot_date": "2026-04-10", "on_hand_qty": 100.0, "safety_stock": 0.0}]
    return make_db(tmp_path_factory.mktemp("p") / "w.duckdb",
                   {"site": [{"site_id": "S", "timezone": "UTC"}],
                    "line": [{"line_id": "L1", "site_id": "S", "nominal_rate_per_hour": 200.0, "shifts_per_day": 1},
                             {"line_id": "L2", "site_id": "S", "nominal_rate_per_hour": 200.0, "shifts_per_day": 1}],
                    "equipment": [{"equipment_id": "E1", "line_id": "L1"}],
                    "production_run": runs, "downtime_event": dts, "sales_order": orders, "inventory_snapshot": inv},
                   as_of=AS_OF.isoformat())


def test_production_forecast_backtest_and_intervals(pdb: Path) -> None:
    res = P.production_forecast(pdb, {"line": ["L1"], "horizon_days": 7})
    assert res.status == "ok", res.summary
    ln = res.data["lines"]["L1"]
    m = ln["backtest"]["metrics"]
    assert set(m) == {"seasonal_naive", "holt_winters_ets", "regression_dow_trend_downtime"}
    best = min((k for k in m if m[k]["mase"] is not None), key=lambda k: m[k]["mase"])
    assert ln["model"] == best and m[best]["mase"] < 1
    fc = ln["forecast"]
    assert [x["date"] for x in fc][0] == "2026-04-10" and len(fc) == 7     # 04-10 is not complete at as_of 12:00
    assert all(x["lo95"] <= x["lo80"] <= x["forecast"] <= x["hi80"] <= x["hi95"] for x in fc)
    assert ln["planned_downtime_known"] is True
    assert next(x for x in fc if x["date"] == "2026-04-13")["planned_downtime_min"] == 240
    assert res.charts and res.findings[0].status == FindingStatus.inferred
    assert any(e.table == "production_run" for e in res.evidence)


def test_regression_uses_planned_downtime() -> None:
    days = pd.date_range("2026-01-01", periods=70, freq="D")
    dt = np.where(np.arange(70) % 10 == 3, 240.0, 0.0)
    y = 1000 - dt * 1.5 + np.where(days.dayofweek >= 5, -400, 0)
    f = P._fc_regression(y, days, 7, dt, np.array([0, 0, 0, 240.0, 0, 0, 0]))
    assert f[3] < f[2] - 300


def test_order_delay_risk_hand_computed(pdb: Path) -> None:
    res = P.order_delay_risk(pdb, {"product": ["P3"], "horizon_days": 7})
    assert res.status == "ok"
    o = {x["order_id"]: x for x in res.data["orders"]}
    assert set(o) == {"O1", "O2", "O3", "O4"}                  # shipped / cancelled excluded
    assert res.data["today"] == "2026-04-10"
    assert o["O1"]["risk"] == "overdue" and o["O1"]["days_overdue"] == 1
    assert o["O1"]["starting_stock"] == 100                      # latest snapshot per warehouse: 70 + 30
    assert o["O2"]["risk"] == "covered" and o["O2"]["cumulative_demand"] == 60
    # O3 due 04-12: production of 04-12 ships from 04-13 (lead 1 day) -> available 100, demand 160
    assert o["O3"]["risk"] == "at_risk" and o["O3"]["shortfall_qty"] == 60 and o["O3"]["projected_available"] == 100
    assert o["O3"]["est_ready_date"] == "2026-04-13" and o["O3"]["est_delay_days"] == 1 and o["O3"]["penalty_exposure"] == 7
    assert o["O3"]["production_basis"].startswith("scheduled")
    assert o["O4"]["risk"] == "at_risk" and o["O4"]["shortfall_qty"] == 30 and o["O4"]["est_ready_date"] is None
    assert o["O4"]["missing_inputs"]
    t = res.data["totals"]
    assert t["orders_at_risk"] == 3 and t["overdue_orders"] == 1
    ev = {e.id: e for e in res.evidence}
    tabs = {ev[i].table for i in o["O3"]["evidence_ids"]}
    assert {"sales_order", "inventory_snapshot", "production_run"} <= tabs
    inv = next(ev[i] for i in o["O3"]["evidence_ids"] if ev[i].table == "inventory_snapshot")
    assert len(inv.record_ids) == 2
    assert any("potential" in s for s in [res.data["value_semantics"]])
    # reserving safety stock (20) lowers availability: O3 available 80 -> short 80
    res2 = P.order_delay_risk(pdb, {"product": ["P3"], "reserve_safety_stock": True})
    o2 = {x["order_id"]: x for x in res2.data["orders"]}
    assert o2["O2"]["risk"] == "covered" and o2["O3"]["shortfall_qty"] == 80


def test_order_delay_risk_forecast_basis_and_unknown(pdb: Path) -> None:
    res = P.order_delay_risk(pdb, {"product": ["P1", "P9"], "horizon_days": 7})
    o = {x["order_id"]: x for x in res.data["orders"]}
    assert o["O8"]["risk"] == "unknown"
    p1 = o["O7"]
    assert p1["production_basis"].startswith("line output forecast")
    # availability = stock 100 + P1 share (0.7 of the last 28 days) x L1 forecast for 04-10..04-13 (lead 1 day)
    fc = P.production_forecast(pdb, {"line": ["L1"], "horizon_days": 14}).data["lines"]["L1"]["forecast"]
    expected = 100 + 0.7 * sum(x["forecast"] for x in fc if x["date"] <= "2026-04-13")
    assert p1["projected_available"] == pytest.approx(expected, rel=0.01)
    assert p1["risk"] == ("covered" if expected >= 1500 else "at_risk")


def test_no_warehouse_is_insufficient(tmp_path: Path) -> None:
    from nexus.analytics.anomaly import anomaly_detect
    from nexus.analytics.stats import statistics_summary
    from nexus.core.config import Settings
    from nexus.core.context import AppContext

    s = Settings(data_dir=tmp_path)
    s.warehouse_dir.mkdir(parents=True)
    ctx = AppContext(settings=s)
    for fn, prm in ((P.failure_risk, {}), (P.production_forecast, {}), (P.quality_risk, {}), (P.order_delay_risk, {}),
                    (anomaly_detect, {}), (statistics_summary, {"table": "failure", "column": "failure_mode"})):
        r = fn(ctx, prm)
        assert r.status == "insufficient" and r.findings[0].status == FindingStatus.insufficient


def test_results_are_json_serialisable(pdb: Path, qdb: Path) -> None:
    import json

    for r in (P.production_forecast(pdb, {}), P.order_delay_risk(pdb, {}), P.quality_risk(qdb, {})):
        json.loads(r.model_dump_json())
