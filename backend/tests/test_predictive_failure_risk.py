"""failure_risk: leakage-free panel, honest validation vs baselines, caching (synthetic fleet)."""
from __future__ import annotations

from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import pytest

from nexus.analytics import predictive as P
from tests.test_stats_helpers import FakeCtx, make_db

START = pd.Timestamp("2026-01-01")
DAYS = 240
AS_OF = START + pd.Timedelta(days=DAYS)


def _fleet(signal: bool, seed: int) -> dict:
    """12 machines, Poisson failures at machine-specific rates; with ``signal`` vibration ramps 3 days before each."""
    rng = np.random.default_rng(seed)
    ts = pd.date_range(START, AS_OF, freq="4h", inclusive="left")
    eq, sens, reads, fails, wos = [], [], [], [], []
    for e in range(12):
        eid = f"M{e:02d}"
        eq.append({"equipment_id": eid, "line_id": "L1", "install_date": "2020-01-01"})
        sens.append({"sensor_id": f"{eid}-V", "equipment_id": eid, "measure": "vibration", "unit": "mm/s",
                     "normal_min": 0.0, "normal_max": 7.1})
        rate = 1 / rng.uniform(15, 60)
        t, ft = 20.0, []
        while True:
            t += rng.exponential(1 / rate)
            if t >= DAYS:
                break
            ft.append(START + pd.Timedelta(days=t))
        v = 2.5 + rng.normal(0, 0.15, len(ts))
        for f in ft:
            fails.append({"failure_id": f"F-{eid}-{len(fails)}", "equipment_id": eid, "detected_ts": f})
            if signal:
                w = (ts >= f - pd.Timedelta(days=3)) & (ts < f)
                v[w] += ((ts[w] - (f - pd.Timedelta(days=3))) / pd.Timedelta(days=3)) * 4.0
        reads.append(pd.DataFrame({"sensor_id": f"{eid}-V", "ts": ts, "value": v}))
        for k in range(0, DAYS, 30):
            wos.append({"wo_id": f"PM-{eid}-{k}", "equipment_id": eid, "wo_type": "preventive",
                        "created_ts": START + pd.Timedelta(days=k), "completed_ts": START + pd.Timedelta(days=k, hours=3)})
    return {"line": [{"line_id": "L1", "site_id": "S"}], "site": [{"site_id": "S", "timezone": "UTC"}],
            "equipment": eq, "sensor": sens, "sensor_reading": pd.concat(reads, ignore_index=True), "failure": fails,
            "maintenance_work_order": wos}


@pytest.fixture(scope="module")
def fleet(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict]:
    data = _fleet(signal=True, seed=11)
    return make_db(tmp_path_factory.mktemp("fleet") / "w.duckdb", data, as_of=AS_OF.isoformat()), data


def test_panel_is_leakage_free(fleet: tuple[Path, dict], tmp_path: Path) -> None:
    """Features of day d must not change when everything at or after the end of day d is deleted."""
    db, data = fleet
    cutoff = START + pd.Timedelta(days=150)
    cut = {k: (v[v["ts"] < cutoff] if k == "sensor_reading" else
               [r for r in v if r.get("detected_ts", r.get("created_ts", START)) < cutoff] if k in ("failure", "maintenance_work_order")
               else v) for k, v in data.items()}
    db_cut = make_db(tmp_path / "cut.duckdb", cut, as_of=cutoff.isoformat())
    full = P.build_failure_panel(duckdb.connect(str(db), read_only=True), AS_OF.to_pydatetime(), 7)
    part = P.build_failure_panel(duckdb.connect(str(db_cut), read_only=True), cutoff.to_pydatetime(), 7)
    feats = [f for f in full["features"] if f in part["features"]]
    assert "days_since_failure" in feats and any(f.startswith("vibration_") for f in feats)
    a = full["panel"][full["panel"]["d_end"] <= cutoff].set_index(["equipment_id", "day"])[feats].sort_index()
    b = part["panel"][part["panel"]["d_end"] <= cutoff].set_index(["equipment_id", "day"])[feats].sort_index()
    assert len(a) == len(b) > 1000
    pd.testing.assert_frame_equal(a, b, check_exact=False, rtol=1e-9)
    # labels only exist where the whole horizon is observed
    lab = full["panel"][full["panel"]["labeled"]]
    assert (lab["d_end"] + pd.Timedelta(days=7) <= AS_OF).all()


def test_label_definition(fleet: tuple[Path, dict]) -> None:
    db, data = fleet
    out = P.build_failure_panel(duckdb.connect(str(db), read_only=True), AS_OF.to_pydatetime(), 7)
    pan = out["panel"]
    f = data["failure"][3]
    row = pan[(pan["equipment_id"] == f["equipment_id"]) & (pan["day"] == f["detected_ts"].normalize() - pd.Timedelta(days=1))]
    assert row["label"].iloc[0] == 1                   # failure within [d_end, d_end + 7 d)
    after = pan[(pan["equipment_id"] == f["equipment_id"]) & (pan["day"] == f["detected_ts"].normalize())]
    assert after["days_since_failure"].iloc[0] < 1.0   # the failure is history for the next day's features


def test_validation_reports_metrics_and_selects_honestly(fleet: tuple[Path, dict]) -> None:
    db, _ = fleet
    res = P.failure_risk(db, {"horizon_days": 7, "use_cache": False, "n_bootstrap": 100})
    assert res.status == "ok", res.summary
    val = res.data["validation"]
    for m in ("base_rate", "equipment_rate", "weibull", "logistic", "lightgbm"):
        mm = val["models"][m]
        assert {"pr_auc", "roc_auc", "brier", "lift_at_10pct", "pr_auc_ci95"} <= set(mm)
    assert all(f["train_rows"] > 0 for f in val["folds"] if "skipped" not in f)
    # with a strong 3-day vibration precursor, an ML model must beat the baselines and be selected
    assert val["ml_beats_baseline"] is True and res.data["selected_scorer"] in ("logistic", "lightgbm")
    assert val["delta_pr_auc_vs_best_baseline"]["ci95"][0] > 0
    assert res.data["output_kind"] in ("probability", "rank")
    risks = res.data["risks"]
    assert [r["rank"] for r in risks] == list(range(1, len(risks) + 1))
    if res.data["output_kind"] == "rank":
        assert all(r["probability_next_h_days"] is None for r in risks)
    ev = {e.id: e for e in res.evidence}
    assert all(i in ev for r in risks for i in r["evidence_ids"])
    assert res.findings[0].evidence_ids and "Validation" in res.findings[0].claim


def test_no_signal_ml_does_not_beat_baselines(tmp_path: Path) -> None:
    db = make_db(tmp_path / "noise.duckdb", _fleet(signal=False, seed=11), as_of=AS_OF.isoformat())
    res = P.failure_risk(db, {"horizon_days": 7, "use_cache": False, "n_bootstrap": 100})
    val = res.data["validation"]
    assert val["ml_beats_baseline"] is False
    assert res.data["selected_scorer"] in ("base_rate", "equipment_rate", "weibull")
    assert "did NOT beat" in res.findings[0].claim


def test_insufficient_history(tmp_path: Path) -> None:
    db = make_db(tmp_path / "e.duckdb", {"equipment": [{"equipment_id": "X"}]}, as_of="2026-01-01T00:00:00")
    assert P.failure_risk(db, {"use_cache": False}).status == "insufficient"


def test_model_cache_per_version(fleet: tuple[Path, dict], tmp_path: Path) -> None:
    db, _ = fleet
    P._MODEL_CACHE.clear()
    ctx = FakeCtx(db, tmp_path / "var", version="v7")
    r1 = P.failure_risk(ctx, {"n_bootstrap": 50})
    assert r1.data["cache"] == "miss"
    files = list((tmp_path / "var" / "cache" / "analytics" / "v7").glob("failure_risk_*.joblib"))
    assert len(files) == 1
    r2 = P.failure_risk(ctx, {"n_bootstrap": 50, "line": ["L1"]})
    assert r2.data["cache"] == "memory" and r2.data["risks"][0]["equipment_id"] == r1.data["risks"][0]["equipment_id"]
    P._MODEL_CACHE.clear()
    r3 = P.failure_risk(ctx, {"n_bootstrap": 50})
    assert r3.data["cache"] == "disk"
