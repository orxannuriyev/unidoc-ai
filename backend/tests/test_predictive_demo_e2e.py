"""Analytics on the demo warehouse built by the production pipeline (ground truth is read HERE only).

Checks: precursor detection finds the vibration rise before each scenario failure that documents a
precursor (S1 compressor bearing, S5 extruder gearbox); quality_risk flags the S2 material lot;
failure_risk reports its validation metrics (whatever they are); order_delay_risk lists the S1
delayed orders; production_forecast produces backtested forecasts.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

from nexus.analytics.anomaly import anomaly_detect
from nexus.analytics.predictive import failure_risk, order_delay_risk, production_forecast, quality_risk
from nexus.core.context import AppContext
from tests.e2e_support import DATA_ROOT, build_dataset

pytestmark = pytest.mark.skipif(not (DATA_ROOT / "demo" / "raw").exists(), reason="demo dataset not generated")


@pytest.fixture(scope="module")
def demo(tmp_path_factory: pytest.TempPathFactory) -> tuple[AppContext, dict[str, Any]]:
    s, report = build_dataset("demo", tmp_path_factory.mktemp("analytics_demo"), hooks={})
    truth = json.loads((DATA_ROOT / "demo" / "ground_truth" / "scenarios.json").read_text(encoding="utf-8"))
    return AppContext(settings=s), {x["id"]: x for x in truth["scenarios"]}


def _failure_for(ctx: AppContext, equipment: str, start_utc: str) -> str:
    t0 = pd.Timestamp(start_utc)
    with ctx.connect() as con:
        rows = con.execute("SELECT failure_id, detected_ts FROM main.failure WHERE equipment_id = ? AND NOT _is_duplicate "
                           "AND detected_ts BETWEEN ? AND ?", [equipment, t0 - pd.Timedelta(hours=12),
                                                               t0 + pd.Timedelta(hours=12)]).fetchall()
    assert rows, f"no failure of {equipment} near {start_utc}"
    return rows[0][0]


def test_precursors_before_scenario_failures(demo: tuple[AppContext, dict[str, Any]]) -> None:
    ctx, sc = demo
    checked = 0
    for s in sc.values():
        pre = s.get("precursor")
        if not pre:
            continue
        fid = _failure_for(ctx, s["entities"]["equipment"], s["date_range_utc"][0])
        res = anomaly_detect(ctx, {"event_id": fid, "lookback_days": 7})
        assert res.status == "ok", res.summary
        json.loads(res.model_dump_json())
        p = {x["sensor_id"]: x for x in res.data["precursors"]}[pre["sensor_id"]]
        assert pd.Timestamp(p["first_normal_limit_exceedance"]) == pd.Timestamp(pre["first_exceedance_utc"])
        ramp, first = pd.Timestamp(pre["ramp_start_utc"]), pd.Timestamp(pre["first_exceedance_utc"])
        robust = pd.Timestamp(p["persistent_onset"]["robust"])
        assert ramp <= robust < first, (robust, ramp, first)     # robust baseline flags the rise before the alarm limit
        assert p["direction"] == "up"
        assert p["persistent_lead_time_h"]["robust"] > p["lead_time_h_limit"] > 0
        assert res.data["earliest_precursor"]["sensor_id"] == pre["sensor_id"]
        f = next(f for f in res.findings if f.claim.startswith(pre["sensor_id"]))
        assert f.basis.value == "temporal" and f.evidence_ids
        print(f"\n[{s['id']}] {pre['sensor_id']}: robust {robust} (lead {p['persistent_lead_time_h']['robust']} h), "
              f"limit {p['first_normal_limit_exceedance']} (lead {p['lead_time_h_limit']} h); truth ramp {ramp}")
        checked += 1
    assert checked >= 1


def test_quality_risk_flags_s2_lot(demo: tuple[AppContext, dict[str, Any]]) -> None:
    ctx, sc = demo
    s2 = next(s for s in sc.values() if s["type"] == "supplier_lot_quality")
    res = quality_risk(ctx, {"group_by": "material_lot"})
    assert res.status == "ok"
    assert s2["entities"]["lot"] in res.data["flagged"]
    assert len(res.data["flagged"]) <= 3, res.data["flagged"]
    g = next(r for r in res.data["groups"] if r["material_lot"] == s2["entities"]["lot"])
    assert g["dominant_defects"][0]["defect_type"] == s2["expected"]["dominant_defect"]
    print(f"\nflagged lots: {res.data['flagged']}; {s2['entities']['lot']}: rate {g['defect_rate']} vs peer "
          f"{g['peer_rate_excluding_group']}, CrI {g['credible_95']}")


def test_failure_risk_reports_validation(demo: tuple[AppContext, dict[str, Any]]) -> None:
    ctx, _ = demo
    res = failure_risk(ctx, {"horizon_days": 7})
    assert res.status == "ok", res.summary
    json.loads(res.model_dump_json())
    val = res.data["validation"]
    assert "insufficient" not in val
    for m in ("base_rate", "equipment_rate", "weibull", "logistic", "lightgbm"):
        assert val["models"][m]["pr_auc"] is not None and val["models"][m]["pr_auc_ci95"][0] is not None
    assert isinstance(val["ml_beats_baseline"], bool)
    assert res.data["selected_scorer"] == (val["best_ml"] if val["ml_beats_baseline"] else val["best_baseline"])
    print("\nfailure_risk validation (H=7d): " + json.dumps(
        {k: {m: v[m] for m in ("pr_auc", "pr_auc_ci95", "roc_auc", "brier", "lift_at_10pct")} for k, v in val["models"].items()})
          + f"; selected={res.data['selected_scorer']}, ml_beats_baseline={val['ml_beats_baseline']}, "
            f"output={res.data['output_kind']}, prevalence={val['prevalence']}")
    again = failure_risk(ctx, {"horizon_days": 7})
    assert again.data["cache"] in ("memory", "disk")


def test_order_delay_and_forecast(demo: tuple[AppContext, dict[str, Any]]) -> None:
    ctx, sc = demo
    s1 = next(s for s in sc.values() if s["type"] == "equipment_failure_headline")
    res = order_delay_risk(ctx, {"horizon_days": 7})
    assert res.status == "ok"
    risky = {o["order_id"] for o in res.data["orders"] if o["risk"] in ("overdue", "at_risk")}
    assert set(s1["expected_impact"]["delayed_orders"]) <= risky
    json.loads(res.model_dump_json())
    fc = production_forecast(ctx, {"horizon_days": 7})
    json.loads(fc.model_dump_json())
    assert fc.status == "ok" and len([v for v in fc.data["lines"].values() if "forecast" in v]) >= 2
    print("\nforecast models: " + json.dumps({k: (v.get("model"), v.get("backtest", {}).get("metrics", {}).get(v.get("model"), {}))
                                               for k, v in fc.data["lines"].items()}))
