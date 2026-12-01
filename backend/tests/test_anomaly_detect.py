"""anomaly_detect on a synthetic plant with injected, known anomalies (ids exist only in this test).

E1 (line L1): V1 vibration ramps from 2.5 mm/s (σ 0.1) starting RAMP_START up to 9 at the failure F1;
               T1 temperature has one spike (85 vs 60±1) at SPIKE; C1 current declared in 'mA' with one
               negative value. E2 (line L2): P2 pressure has a 36 h gap and a level shift 5 → 6.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from nexus.analytics import anomaly as A
from nexus.core.evidence import CauseBasis, FindingStatus
from nexus.core.tooling import registry, run_tool
from tests.test_stats_helpers import hourly, make_db

START = pd.Timestamp("2026-01-01")
HOURS = 50 * 24
RAMP_START = pd.Timestamp("2026-02-12 00:00")
FAIL_TS = pd.Timestamp("2026-02-15 12:00")
SPIKE = pd.Timestamp("2026-02-14 06:00")
GAP = (pd.Timestamp("2026-02-17 00:00"), pd.Timestamp("2026-02-18 12:00"))
SHIFT = pd.Timestamp("2026-02-18 12:00")
AS_OF = "2026-02-20T00:00:00"


def _data() -> dict:
    rng = np.random.default_rng(7)
    ts = pd.date_range(START, periods=HOURS, freq="h")
    v = 2.5 + rng.normal(0, 0.1, HOURS)
    ramp = (ts >= RAMP_START) & (ts < FAIL_TS)
    v[ramp] += (ts[ramp] - RAMP_START).total_seconds() / (FAIL_TS - RAMP_START).total_seconds() * 6.5
    t = 60 + rng.normal(0, 1, HOURS)
    t[ts == SPIKE] = 85.0
    c = 100 + rng.normal(0, 2, HOURS)
    c[ts == pd.Timestamp("2026-02-16 03:00")] = -5.0
    p = 5 + rng.normal(0, 0.05, HOURS)
    p[ts >= SHIFT] += 1.0
    pr = hourly("P2", str(START), HOURS, p)
    pr = pr[~((pr["ts"] > GAP[0]) & (pr["ts"] < GAP[1]))]
    readings = pd.concat([hourly("V1", str(START), HOURS, v), hourly("T1", str(START), HOURS, t),
                          hourly("C1", str(START), HOURS, c), pr], ignore_index=True)
    days = pd.date_range(START, periods=60, freq="D")
    out = np.full(60, 1000.0) + rng.normal(0, 20, 60)
    out[54] = 300.0
    runs = [{"run_id": f"R{i}", "line_id": "L1", "product_id": "P1", "start_ts": d + pd.Timedelta(hours=6),
             "end_ts": d + pd.Timedelta(hours=14), "planned_time_min": 480.0, "run_time_min": 450.0,
             "produced_qty": float(q), "good_qty": float(q) - 5, "scrap_qty": 5.0} for i, (d, q) in enumerate(zip(days, out))]
    return {
        "site": [{"site_id": "S", "timezone": "UTC"}],
        "line": [{"line_id": "L1", "site_id": "S", "nominal_rate_per_hour": 150.0, "shifts_per_day": 1},
                 {"line_id": "L2", "site_id": "S", "nominal_rate_per_hour": 150.0, "shifts_per_day": 1}],
        "equipment": [{"equipment_id": "E1", "line_id": "L1"}, {"equipment_id": "E2", "line_id": "L2"}],
        "sensor": [{"sensor_id": "V1", "equipment_id": "E1", "measure": "vibration", "unit": "mm/s", "normal_min": 0.0, "normal_max": 7.1},
                   {"sensor_id": "T1", "equipment_id": "E1", "measure": "temperature", "unit": "degC", "normal_min": 20.0, "normal_max": 90.0},
                   {"sensor_id": "C1", "equipment_id": "E1", "measure": "current", "unit": "mA", "normal_min": 50.0, "normal_max": 150.0},
                   {"sensor_id": "P2", "equipment_id": "E2", "measure": "pressure", "unit": "bar", "normal_min": 4.0, "normal_max": 8.0}],
        "sensor_reading": readings,
        "failure": [{"failure_id": "F1", "equipment_id": "E1", "detected_ts": FAIL_TS, "failure_mode": "bearing"}],
        "production_run": runs,
    }


@pytest.fixture(scope="module")
def adb(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, pd.DataFrame]:
    data = _data()
    db = make_db(tmp_path_factory.mktemp("anom") / "w.duckdb", data, as_of=AS_OF)
    r = data["sensor_reading"].reset_index(drop=True)
    r["_record_id"] = [f"src_sensor_reading:-:{i + 2}" for i in range(len(r))]
    return db, r


def test_tool_registered() -> None:
    spec = registry()["anomaly_detect"]
    assert spec.category == "analytics" and spec.read_only


def test_pelt_equals_ruptures() -> None:
    import ruptures as rpt

    rng = np.random.default_rng(3)
    x = np.r_[rng.normal(0, 1, 120), rng.normal(3, 1, 60), rng.normal(1, 1, 90)]
    for pen in (5.0, 15.0, 40.0):
        ref = rpt.Pelt(model="l2", min_size=5, jump=1).fit(x.reshape(-1, 1)).predict(pen=pen)[:-1]
        assert A.pelt_l2(x, pen, 5) == ref
    cp = A.detect_change_points(x)
    assert any(abs(i - 120) <= 3 for i in cp["indices"]) and any(abs(i - 180) <= 3 for i in cp["indices"])
    assert cp["sensitivity"]["x0.5"] >= cp["sensitivity"]["x1"] >= cp["sensitivity"]["x2"]


def test_find_gaps() -> None:
    ts = list(pd.date_range("2026-01-01", periods=48, freq="h"))
    ts = ts[:10] + ts[20:]
    g = A.find_gaps(ts, (pd.Timestamp("2026-01-01"), pd.Timestamp("2026-01-03")))
    assert len(g["gaps"]) == 1 and g["gaps"][0]["hours"] == 11 and g["gaps"][0]["missing_points_est"] == 10
    assert g["completeness"] == pytest.approx(38 / 48, abs=1e-3)


def test_precursor_before_failure(adb: tuple[Path, pd.DataFrame]) -> None:
    db, r = adb
    res = A.anomaly_detect(db, {"event_id": "F1", "lookback_days": 7, "baseline_days": 30})
    assert res.status == "ok", res.summary
    pre = {p["sensor_id"]: p for p in res.data["precursors"]}
    v = pre["V1"]
    first_z = pd.Timestamp(v["first_sustained_robust_exceedance"])
    assert RAMP_START < first_z <= RAMP_START + pd.Timedelta(hours=12)
    assert pd.Timestamp(v["persistent_onset"]["robust"]) == first_z and v["direction"] == "up" and v["has_precursor"]
    truth_limit = r[(r["sensor_id"] == "V1") & (r["value"] > 7.1) & (r["ts"] < FAIL_TS)]["ts"].min()
    assert pd.Timestamp(v["first_normal_limit_exceedance"]) == truth_limit
    assert v["lead_time_h_limit"] == pytest.approx((FAIL_TS - truth_limit).total_seconds() / 3600, abs=0.01)
    assert abs(v["baseline_median"] - 2.5) < 0.05                    # baseline excludes the ramp window
    # a single spike is not a *sustained* exceedance (min_consecutive = 2)
    assert pre["T1"]["first_sustained_robust_exceedance"] is None and not pre["T1"]["has_precursor"]
    assert res.data["earliest_precursor"]["sensor_id"] == "V1"
    f = next(f for f in res.findings if f.claim.startswith("V1"))
    assert f.status == FindingStatus.inferred and f.basis == CauseBasis.temporal and "not proof" in f.notes
    ev = {e.id: e for e in res.evidence}
    rec = ev[v["evidence_robust"]]
    assert rec.table == "sensor_reading" and rec.record_ids
    ids = set(r.loc[(r["sensor_id"] == "V1") & (r["ts"] >= first_z), "_record_id"])
    assert set(rec.record_ids) <= ids and rec.locators[0].source_file == "sensor_reading.csv"
    assert ev[res.data["event"]["evidence_id"]].table == "failure"
    # nothing at/after the event is used
    assert all(pd.Timestamp(a["end_ts"]) < FAIL_TS for a in res.data["anomalies"] if a.get("end_ts"))


def test_window_scan_methods(adb: tuple[Path, pd.DataFrame]) -> None:
    db, r = adb
    res = A.anomaly_detect(db, {"equipment": ["E1", "E2"], "start": "2026-02-13", "end": "2026-02-20", "max_anomalies": 500})
    assert res.status == "ok"
    an = res.data["anomalies"]
    by = lambda s, m: [a for a in an if a.get("sensor_id") == s and a["method"] == m]  # noqa: E731
    spike = [a for a in by("T1", "robust_z") if a["peak_ts"] == SPIKE.isoformat()]
    assert spike and spike[0]["peak_value"] == 85.0 and spike[0]["score"] > 10
    spike_rid = r.loc[(r["sensor_id"] == "T1") & (r["ts"] == SPIKE), "_record_id"].iloc[0]
    ev = {e.id: e for e in res.evidence}
    assert spike_rid in ev[spike[0]["evidence_ids"][0]].record_ids
    gap = by("P2", "gap")
    assert len(gap) == 1 and 35 <= gap[0]["n_points"] <= 37
    cps = by("P2", "change_point")
    assert any(abs((pd.Timestamp(c["start_ts"]) - SHIFT).total_seconds()) <= 6 * 3600 and c["level_after"] - c["level_before"] > 0.8
               for c in cps)
    assert by("V1", "drift") and by("V1", "limit")
    units = by("C1", "unit_sanity")
    assert any("not the canonical" in u["detail"] for u in units) and any("plausible" in u["detail"] for u in units)
    iso = [a for a in an if a["method"] == "isolation_forest"]
    assert iso and all("probability" not in a and a["rank"] >= 1 and 0 <= a["baseline_percentile"] <= 1 for a in iso)
    # every evidence id referenced exists; charts carry annotations and point evidence
    ids = {e.id for e in res.evidence}
    assert all(e in ids for a in an for e in a["evidence_ids"])
    assert res.charts and {a["kind"] for a in res.charts[0]["annotations"]} >= {"band", "cursor"}
    assert all(set(v) <= ids for c in res.charts for v in c["point_evidence"].values())
    sens = {s["sensor_id"]: s for s in res.data["sensors"]}
    assert sens["P2"]["completeness"] < 1


def test_truncation_keeps_evidence_small(adb: tuple[Path, pd.DataFrame]) -> None:
    db, _ = adb
    res = A.anomaly_detect(db, {"equipment": ["E1", "E2"], "start": "2026-02-13", "end": "2026-02-20", "max_anomalies": 3})
    assert len(res.data["anomalies"]) == 3 and res.data["anomaly_count"] > 3
    used = {e for a in res.data["anomalies"] for e in a["evidence_ids"] + a.get("context_evidence_ids", [])}
    used |= {e for f in res.findings for e in f.evidence_ids}
    used |= {e for c in res.charts for e in c["evidence_ids"]} | {e for c in res.charts for v in c["point_evidence"].values() for e in v}
    used |= {s.get("baseline_evidence_id") for s in res.data["sensors"]}
    for a in res.charts:
        for ann in a["annotations"]:
            used |= set(ann.get("evidence_ids", []))
    assert {e.id for e in res.evidence} <= used | {None}


def test_kpi_series_anomaly(adb: tuple[Path, pd.DataFrame]) -> None:
    db, _ = adb
    res = A.anomaly_detect(db, {"metric": "output", "line": ["L1"], "start": "2026-02-20", "end": "2026-02-27",
                                "baseline_days": 40})
    assert res.status == "ok", res.summary
    hits = [a for a in res.data["anomalies"] if a["method"] == "robust_z"]
    assert [a["peak_ts"][:10] for a in hits] == ["2026-02-24"]
    assert hits[0]["direction"] == "down" and hits[0]["evidence_ids"]
    assert any(e.table == "production_run" for e in res.evidence)


def test_errors_and_insufficient(adb: tuple[Path, pd.DataFrame]) -> None:
    db, _ = adb
    assert A.anomaly_detect(db, {"event_id": "NOPE"}).status == "error"
    assert A.anomaly_detect(db, {"equipment": ["E9"]}).status == "insufficient"
    res = run_tool(db, "anomaly_detect", {"sensor_id": "V1", "methods": ["robust_z"], "start": "2026-01-20", "end": "2026-01-25"})
    assert res.status == "ok" and res.data["anomaly_count"] <= 1 and res.elapsed_ms is not None


def test_event_shortcut_and_sensor_measure_filter(adb: tuple[Path, pd.DataFrame]) -> None:
    db, _ = adb
    res = A.anomaly_detect(db, {"failure_id": "F1", "sensor_measure": "vibration"})
    assert res.status == "ok" and [p["sensor_id"] for p in res.data["precursors"]] == ["V1"]
    assert res.data["event"]["table"] == "failure"
