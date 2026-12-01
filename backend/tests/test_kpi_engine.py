"""KPI engine: values equal hand computations on the fixture (see test_semantic_fixture docstring)."""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from nexus.analytics.kpi import KpiEngine, KpiParams, kpi_tool, to_tool_result
from nexus.core.evidence import EvidenceKind, FindingStatus
from nexus.storage.warehouse import connect_readonly
from tests.test_semantic_fixture import DATA, build_canonical_db, canonical_db  # noqa: F401


@pytest.fixture(scope="module")
def engine(canonical_db: Path) -> KpiEngine:  # noqa: F811
    # hand computations below are in UTC; local-time bucketing is tested separately
    return KpiEngine(lambda: connect_readonly(canonical_db), timezone="UTC")


def kpi(engine: KpiEngine, metric: str, **kw: Any):
    return engine.compute(KpiParams(metric=metric, **kw))


# (metric, params, expected value) — derivations in comments
CASES = [
    ("availability", {}, 1500 / 1920),                         # (420+360+480+240)/(4*480); R5 dup, R6 null run
    ("availability", {"line": "L1"}, 780 / 960),
    ("availability", {"site": "S2"}, 240 / 480),
    ("performance", {"line": "L1"}, 700 / 780),                # ideal = 7h*60 + 6h*60
    ("quality_rate", {"line": "L1"}, 1010 / 1050),             # R1,R2,R6
    ("oee", {"line": "L1"}, 670 / 960),                        # (780/960)*(700/780)*(670/700)
    ("output", {"line": "L1"}, 1050.0),
    ("throughput", {"line": "L1"}, 700 / 13),                  # units per run hour (R6 lacks run time)
    ("scrap_rate", {}, 65 / 2050),
    ("rework_rate", {}, 20 / 1700),                            # R6 rework NULL excluded
    ("downtime", {}, 455.0),                                   # 30+120+45+20(derived)+240, D5 dup
    ("downtime", {"site": "S1"}, 215.0),
    ("downtime", {"equipment": "E1"}, 50.0),
    ("planned_downtime", {}, 45.0),
    ("unplanned_downtime", {"line": "L1"}, 170.0),             # D2 line via equipment
    ("downtime", {"start": "2026-11-24", "end": "2026-11-25"}, 105.0),  # 60 (prorated D2) + 45
    ("mtbf", {"line": "L1"}, 780 / 3),                         # F1,F2,F4 over L1 run time
    ("mtbf", {"equipment": "E1"}, 780 / 2),                    # F1,F4; asset runs when its line runs
    ("mtbf", {}, 1500 / 4),
    ("mttr", {}, (30 + 120 + 240 + 90) / 4),                   # F4 via work order 08:30-10:00
    ("mttr", {"line": "L1"}, (30 + 120 + 90) / 3),
    ("defect_rate", {}, 9 / 350),                              # Q4 dup, Q5 inspected NULL
    ("defect_rate", {"product": "P1"}, 7 / 150),
    ("defect_rate", {"line": "L2"}, 2 / 200),
    ("order_fulfillment", {}, 2 / 4),                          # O1,O5 on time; O2,O3 late; O4 not due; O6 cancelled
    ("late_orders", {}, 2.0),
    ("lost_units", {}, 170 + 120),                             # L1 170min*60/h + L3 240min*30/h
    ("downtime_cost", {}, 170 / 60 * 600 + 240 / 60 * 300),    # global 600/h, L3 override 300/h
    ("capacity_utilization", {"line": "L1", "start": "2026-11-23", "end": "2026-11-24"}, 475 / 1440),
]


@pytest.mark.parametrize("metric,params,expected", CASES, ids=[f"{c[0]}-{i}" for i, c in enumerate(CASES)])
def test_kpi_values_match_hand_computation(engine: KpiEngine, metric: str, params: dict, expected: float) -> None:
    res = kpi(engine, metric, **params)
    assert res.status == "ok", (res.missing_inputs, res.warnings)
    assert res.value == pytest.approx(expected, rel=1e-6)
    assert res.formula and res.assumptions is not None


def test_oee_components_consistent(engine: KpiEngine) -> None:
    res = kpi(engine, "oee", line="L1")
    c = res.components
    assert c["availability"] == pytest.approx(780 / 960)
    assert c["performance"] == pytest.approx(700 / 780)
    assert c["quality_rate"] == pytest.approx(670 / 700)
    assert c["availability"] * c["performance"] * c["quality_rate"] == pytest.approx(res.value, rel=1e-5)


def test_run_crossing_midnight_is_prorated(engine: KpiEngine) -> None:
    res = kpi(engine, "availability", line="L1", time_grain="day")
    by_day = {r["period"]: r for r in res.breakdown}
    assert by_day["2026-11-23"]["value"] == pytest.approx(510 / 600)   # R1 + 25% of R2
    assert by_day["2026-11-24"]["value"] == pytest.approx(270 / 360)   # 75% of R2
    assert res.coverage["production_run"]["prorated_rows"] == 1
    out = kpi(engine, "output", line="L1", time_grain="day")
    assert {r["period"]: r["value"] for r in out.breakdown}["2026-11-23"] == pytest.approx(475)


def test_downtime_crossing_midnight_daily(engine: KpiEngine) -> None:
    res = kpi(engine, "downtime", line="L1", time_grain="day")
    days = {r["period"]: r["value"] for r in res.breakdown}
    assert days == {"2026-11-23": pytest.approx(90.0), "2026-11-24": pytest.approx(60.0), "2026-11-25": pytest.approx(20.0)}


def test_group_by_and_weekly(engine: KpiEngine) -> None:
    res = kpi(engine, "unplanned_downtime", group_by=["line"])
    assert {r["line_id"]: r["value"] for r in res.breakdown} == {"L1": 170.0, "L3": 240.0}
    wk = kpi(engine, "output", time_grain="week")
    assert wk.breakdown == [pytest.approx(wk.breakdown[0])] and wk.breakdown[0]["period"] == "2026-11-23"


def test_coverage_reports_duplicates_and_nulls(engine: KpiEngine) -> None:
    res = kpi(engine, "availability")
    cov = res.coverage["production_run"]
    assert cov["duplicates_excluded"] == 1
    assert cov["nulls_excluded"] == {"run_time_min": 1}
    assert cov["rows_used"] == 4
    dt = kpi(engine, "downtime").coverage["downtime_event"]
    assert dt["duration_derived_from_timestamps"] == 1 and dt["duplicates_excluded"] == 1


def test_mtbf_without_failures_is_undefined(engine: KpiEngine) -> None:
    res = kpi(engine, "mtbf", line="L2")
    assert res.status == "ok" and res.value is None
    assert "undefined" in (res.undefined_reason or "") and res.components["operating_time_min"] == 480
    tr = to_tool_result(res)
    assert tr.findings[0].status == FindingStatus.insufficient


def test_mtbf_breakdown_by_line(engine: KpiEngine) -> None:
    res = kpi(engine, "mtbf", group_by=["line"])
    rows = {r["line_id"]: r for r in res.breakdown}
    assert rows["L1"]["value"] == pytest.approx(260) and rows["L2"]["value"] is None and rows["L3"]["value"] == 240


def test_mttr_basis_reported(engine: KpiEngine) -> None:
    res = kpi(engine, "mttr")
    assert res.components["basis_downtime"] == 3 and res.components["basis_work_order"] == 1
    assert set(res.records) >= {"failure", "downtime_event", "maintenance_work_order"}
    assert [r["_record_id"] for r in res.records["maintenance_work_order"]] == ["src_cmms2:$.orders:2"]


def test_unsupported_dimension_is_insufficient(engine: KpiEngine) -> None:
    res = kpi(engine, "oee", equipment="E1")
    assert res.status == "insufficient" and "equipment" in res.missing_inputs[0]


def test_time_expression_uses_data_as_of(engine: KpiEngine) -> None:
    res = kpi(engine, "dayanma müddəti", time_expression="ötən həftə")
    assert res.metric == "downtime" and res.value == pytest.approx(455)
    assert res.time_range["start"].startswith("2026-11-23") and res.coverage["as_of_source"] == "meta.build_info"
    res = kpi(engine, "downtime", time_expression="dünən")  # 2026-11-29: no stops
    assert res.status == "ok" and res.value == 0 and res.warnings


def test_unknown_metric_is_error(engine: KpiEngine) -> None:
    res = kpi(engine, "happiness index")
    assert res.status == "error" and res.missing_inputs


def test_tool_result_evidence_and_chart(engine: KpiEngine) -> None:
    tr = to_tool_result(kpi(engine, "unplanned_downtime", line="L1", time_grain="day"), warehouse_version="v1")
    assert tr.status == "ok" and "170.0 min" in tr.summary
    comp, rec = tr.evidence[0], tr.evidence[1]
    assert comp.kind == EvidenceKind.computation and comp.output == 170.0 and comp.formula
    assert rec.kind == EvidenceKind.record and rec.table == "downtime_event"
    assert set(rec.record_ids) == {"src_mes:Stops:1", "src_mes:Stops:2", "src_mes:Stops:4"}
    assert {(loc.source_file, loc.sheet, loc.row) for loc in rec.locators} == {
        ("mes_runs.xlsx", "Stops", 1), ("mes_runs.xlsx", "Stops", 2), ("mes_runs.xlsx", "Stops", 4)}
    assert tr.findings[0].status == FindingStatus.verified and tr.findings[0].evidence_ids == ["E1", "E2"]
    assert tr.charts and tr.charts[0]["type"] == "line" and tr.charts[0]["x"] == "period"


def test_rate_based_metrics_cite_line_master(engine: KpiEngine) -> None:
    res = kpi(engine, "lost_units", line="L1")
    assert res.value == pytest.approx(170)
    assert [r["_record_id"] for r in res.records["line"]] == ["src_master:Lines:1"]
    cost = kpi(engine, "downtime_cost")
    assert {r["_record_id"] for r in cost.records["financial_parameter"]} == {"src_fin:-:1", "src_fin:-:2"}


def test_kpi_tool_with_context(canonical_db: Path) -> None:  # noqa: F811
    class Settings:
        as_of = None

    class Ctx:
        version = "v7"
        settings = Settings()
        semantic = None

        def connect(self):
            return connect_readonly(canonical_db)

    tr = kpi_tool(Ctx(), KpiParams(metric="mttr", line=["L1"]))
    assert tr.status == "ok" and tr.data["value"] == pytest.approx(80)
    assert all(e.warehouse_version == "v7" for e in tr.evidence)


# ---- edge cases on modified fixtures -------------------------------------------------------


def _db(tmp_path: Path, mutate) -> KpiEngine:
    data = copy.deepcopy(DATA)
    mutate(data)
    p = build_canonical_db(tmp_path / "w.duckdb", data)
    return KpiEngine(lambda: connect_readonly(p))


def test_zero_planned_time_is_undefined(tmp_path: Path) -> None:
    def m(d):
        for r in d["production_run"]:
            r["planned_time_min"] = 0.0
    res = kpi(_db(tmp_path, m), "availability")
    assert res.status == "ok" and res.value is None and "zero" in (res.undefined_reason or "")


def test_missing_required_column_is_insufficient(tmp_path: Path) -> None:
    def m(d):
        for r in d["production_run"]:
            r["run_time_min"] = None
    eng = _db(tmp_path, m)
    res = kpi(eng, "oee")
    assert res.status == "insufficient" and any("run_time_min" in x for x in res.missing_inputs)
    tr = to_tool_result(res)
    assert tr.status == "insufficient" and not tr.evidence
    assert kpi(eng, "mtbf").status == "insufficient"


def test_missing_tables_are_insufficient(tmp_path: Path) -> None:
    def m(d):
        d["failure"] = []
        d["financial_parameter"] = []
        d["quality_inspection"] = []
        d["sales_order"] = []
    eng = _db(tmp_path, m)
    for metric in ("mtbf", "mttr", "downtime_cost", "defect_rate", "order_fulfillment"):
        res = kpi(eng, metric)
        assert res.status == "insufficient", metric
        assert res.missing_inputs, metric


def test_no_rows_in_window_ratio_insufficient(engine: KpiEngine) -> None:
    res = kpi(engine, "oee", start="2025-01-01", end="2025-02-01")
    assert res.status == "insufficient" and "time window" in res.missing_inputs[0]


def test_local_time_zone_buckets_and_windows(canonical_db: Path) -> None:  # noqa: F811
    """Without an explicit time zone the sites' declared zone (Asia/Baku, UTC+4) is used."""
    eng = KpiEngine(lambda: connect_readonly(canonical_db))
    utc = kpi(eng, "downtime", line="L1", time_grain="day", timezone="UTC")
    local = kpi(eng, "downtime", line="L1", time_grain="day")
    assert local.coverage["timezone"] == "Asia/Baku" and utc.coverage["timezone"] == "UTC"
    assert any("local time" in a for a in local.assumptions)
    # totals are invariant, only bucket boundaries move by +4 h
    assert sum(r["value"] for r in local.breakdown) == pytest.approx(sum(r["value"] for r in utc.breakdown))
    # an explicit local window [00:00, 24:00) Baku == [20:00, 20:00) UTC the day before
    a = kpi(eng, "downtime", start="2026-11-24", end="2026-11-25")
    b = kpi(eng, "downtime", start="2026-11-23T20:00", end="2026-11-24T20:00", timezone="UTC")
    assert a.value == pytest.approx(b.value)
    assert a.time_range["start_utc"].startswith("2026-11-23T20:00")


# ---- review fixes: MTTR de-duplication / basis, MTBF without operating time, time zones -----------


def test_restore_minutes_merges_overlaps_and_never_sums_untimed() -> None:
    from datetime import datetime as D

    from nexus.analytics.kpi import _restore_minutes

    t = D(2026, 1, 1, 10)
    same = [(t, t.replace(hour=12), 120.0, "a"), (t, t.replace(hour=12), 120.0, "b")]
    assert _restore_minutes(same) == (120.0, 240.0)
    partial = [(t, t.replace(hour=11), 60.0, "a"), (t.replace(minute=30), t.replace(hour=12), 90.0, "b")]
    assert _restore_minutes(partial)[0] == pytest.approx(120.0)
    disjoint = [(t, t.replace(hour=11), 60.0, "a"), (t.replace(hour=13), t.replace(hour=14), 60.0, "b")]
    assert _restore_minutes(disjoint)[0] == pytest.approx(120.0)
    untimed = [(None, None, 50.0, "a"), (None, None, 70.0, "b")]
    assert _restore_minutes(untimed)[0] == pytest.approx(70.0)


def test_mttr_counts_one_failure_on_several_lines_once(tmp_path: Path) -> None:
    """A utility failure that stops two lines is logged twice (one row per line): time to restore once."""
    def m(d):
        f3 = next(r for r in d["downtime_event"] if r.get("failure_id") == "F3")
        d["downtime_event"].append({**f3, "downtime_id": "D6b", "line_id": "L2", "equipment_id": None})
    eng = _db(tmp_path, m)
    res = kpi(eng, "mttr", equipment="E4", timezone="UTC")
    assert res.value == pytest.approx(240.0)          # not 480
    assert res.coverage["failure"]["failures_with_several_repair_rows"] == 1
    assert res.coverage["failure"]["overlap_minutes_not_double_counted"] == pytest.approx(240.0)


def test_mttr_work_order_bases(engine: KpiEngine) -> None:
    # F1: W1 created 10:02 -> completed 10:40 (38 min); F4: W4 created 08:10 -> 10:00 (110 min); F2 has no WO
    res = kpi(engine, "mttr", line="L1", basis="wo_created_to_completed")
    assert res.status == "ok" and res.value == pytest.approx((38 + 110) / 2)
    assert res.components["mttr_basis"] == "wo_created_to_completed"
    assert any("created_ts" in a for a in res.assumptions)
    res = kpi(engine, "mttr", line="L1", basis="wo_started_to_completed")
    assert res.value == pytest.approx((35 + 90) / 2)
    bad = kpi(engine, "mttr", basis="calendar")
    assert bad.status == "error" and "basis" in bad.warnings[0]


def _with_utility_line(d) -> None:
    d["line"].append({"line_id": "LU", "site_id": "S2", "name": "Utilities", "product_family": None,
                      "nominal_rate_per_hour": None, "shifts_per_day": None})
    d["equipment"].append({"equipment_id": "EU", "line_id": "LU", "name": "Chiller", "equipment_type": "chiller",
                           "criticality": "A", "process_step": None})
    d["failure"].append({"failure_id": "FU", "equipment_id": "EU", "failure_mode": "trip",
                         "detected_ts": d["failure"][0]["detected_ts"], "severity": "high"})


def test_mtbf_without_operating_time_is_undefined_not_zero(tmp_path: Path) -> None:
    eng = _db(tmp_path, _with_utility_line)
    by_line = kpi(eng, "mtbf", group_by=["line"], timezone="UTC")
    row = next(r for r in by_line.breakdown if r["line_id"] == "LU")
    assert row["value"] is None and row["failures"] == 1 and "no operating time" in row["undefined_reason"]
    assert all(r["value"] is None or r["value"] > 0 for r in by_line.breakdown)
    by_eq = kpi(eng, "mtbf", group_by=["equipment"], timezone="UTC")
    assert next(r for r in by_eq.breakdown if r["equipment_id"] == "EU")["value"] is None
    # site level: the utility failure is counted against the producing lines and the result says so
    site = kpi(eng, "mtbf", site="S2", timezone="UTC")
    assert site.coverage["failure"]["failures_on_lines_without_operating_time"] == 1
    assert any("without production runs" in a for a in site.assumptions)


def test_time_zone_follows_the_scope_when_sites_disagree(tmp_path: Path) -> None:
    def m(d):
        d["site"][1]["timezone"] = "Europe/Istanbul"
    eng = _db(tmp_path, m)
    pinned = kpi(eng, "downtime", line="L1", time_grain="day")
    assert pinned.coverage["timezone"] == "Asia/Baku" and not pinned.warnings
    assert any("pin one site" in a for a in pinned.assumptions)
    assert kpi(eng, "downtime", equipment="E4", time_grain="day").coverage["timezone"] == "Europe/Istanbul"
    mixed = kpi(eng, "downtime", time_grain="day")
    assert mixed.coverage["timezone"] == "UTC"
    assert any("several time zones" in w for w in mixed.warnings)
    assert any("UTC" in a for a in mixed.assumptions)
