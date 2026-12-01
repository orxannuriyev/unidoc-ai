"""statistics_summary: descriptive stats, association tests, BH adjustment, temporal precedence."""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from nexus.analytics import stats as S
from nexus.core.evidence import CauseBasis, EvidenceKind, FindingStatus
from nexus.core.tooling import registry, run_tool
from tests.test_stats_helpers import make_db


# --------------------------------------------------------------------------- pure helpers


def test_robust_location_scale_and_fallbacks() -> None:
    med, sc, how = S.robust_location_scale([1, 2, 3, 4, 100])
    assert med == 3 and sc == pytest.approx(1.4826 * 1) and how == "1.4826*MAD"
    med, sc, how = S.robust_location_scale([5, 5, 5, 5, 9])      # MAD = 0 -> mean absolute deviation
    assert med == 5 and sc == pytest.approx(1.2533 * 0.8) and "meanAD" in how
    assert S.robust_location_scale([2, 2, 2])[1] is None
    assert S.robust_location_scale([])[0] is None


def test_bh_adjust_matches_statsmodels() -> None:
    from statsmodels.stats.multitest import multipletests

    p = [0.01, 0.04, 0.03, 0.2, 0.5, None, 0.001]
    got = S.bh_adjust(p)
    ref = multipletests([x for x in p if x is not None], method="fdr_bh")[1]
    assert got[5] is None
    assert [g for g in got if g is not None] == pytest.approx(list(ref))


def test_correlation_and_group_tests() -> None:
    rng = np.random.default_rng(0)
    x = rng.normal(size=200)
    y = 0.8 * x + rng.normal(scale=0.5, size=200)
    r = S.correlation_test(x, y)
    assert r["n"] == 200 and r["pearson_r"] > 0.7 and r["spearman_p"] < 1e-10 and r["effect_size"] == "large"
    assert r["pearson_ci95"][0] < r["pearson_r"] < r["pearson_ci95"][1]
    assert "insufficient" in S.correlation_test([1, 2], [3, 4])
    v = np.r_[rng.normal(0, 1, 50), rng.normal(2, 1, 50)]
    g = ["a"] * 50 + ["b"] * 50
    c2 = S.compare_groups_test(v, g)
    assert c2["test"] == "mann_whitney_u" and c2["p_value"] < 1e-6 and c2["effect_size"] < 0  # b larger
    c3 = S.compare_groups_test(np.r_[v, rng.normal(0, 1, 50)], g + ["c"] * 50)
    assert c3["test"] == "kruskal_wallis" and len(c3["posthoc"]) == 3
    assert all(p["p_adjusted_bh"] >= p["p_value"] for p in c3["posthoc"])
    chi = S.chi_square_test(["x"] * 60 + ["y"] * 40, ["u"] * 50 + ["v"] * 50)
    assert chi["test"] == "chi_square" and chi["p_value"] < 1e-10 and chi["cramers_v"] > 0.5


def test_temporal_precedence_detects_lagged_coupling_and_null() -> None:
    rng = np.random.default_rng(1)
    t0 = pd.Timestamp("2026-01-01")
    a = sorted(t0 + pd.to_timedelta(rng.uniform(0, 90 * 24, 30), unit="h"))
    b = [t + pd.Timedelta(hours=2) for t in a[:20]]                       # B follows A by 2 h
    res = S.temporal_precedence(a, b, timedelta(hours=6), span=(t0, t0 + pd.Timedelta(days=91)), n_permutations=499)
    assert res["b_preceded"] == 20 and res["p_value"] < 0.01 and res["lift"] > 5
    b_rand = sorted(t0 + pd.to_timedelta(rng.uniform(0, 90 * 24, 20), unit="h"))
    res0 = S.temporal_precedence(a, b_rand, timedelta(hours=6), span=(t0, t0 + pd.Timedelta(days=91)), n_permutations=499)
    assert res0["p_value"] > 0.05
    # keys: B preceded only by A of the same key
    res_k = S.temporal_precedence(a[:20], b, timedelta(hours=6), a_keys=["k1"] * 20, b_keys=["k2"] * 20,
                                  span=(t0, t0 + pd.Timedelta(days=91)), n_permutations=99)
    assert res_k["b_preceded"] == 0 and res_k["b_considered"] == 20


# --------------------------------------------------------------------------- tool on a small warehouse


@pytest.fixture(scope="module")
def qdb(tmp_path_factory: pytest.TempPathFactory) -> Path:
    rng = np.random.default_rng(2)
    batches, insp = [], []
    for i in range(60):
        line = "LA" if i % 2 == 0 else "LB"
        lot = f"LOT{i % 6}"
        batches.append({"batch_id": f"B{i}", "line_id": line, "product_id": "P1", "material_lot": lot,
                        "supplier": "SUP-X" if i % 6 == 0 else "SUP-Y", "produced_ts": pd.Timestamp("2026-01-01") + pd.Timedelta(days=i)})
        n = 100.0
        rate = 0.10 if line == "LB" else 0.02
        insp.append({"inspection_id": f"Q{i}", "batch_id": f"B{i}", "inspected_ts": pd.Timestamp("2026-01-01") + pd.Timedelta(days=i, hours=6),
                     "inspected_qty": n, "defect_qty": float(rng.binomial(int(n), rate)), "result": "fail" if line == "LB" else "pass"})
    insp.append({**insp[0], "_is_duplicate": True})
    downtime = [{"downtime_id": f"D{i}", "equipment_id": "E1", "line_id": "LA", "start_ts": pd.Timestamp("2026-01-01") + pd.Timedelta(days=3 * i),
                 "duration_min": 30.0, "category": "unplanned"} for i in range(20)]
    failures = [{"failure_id": f"F{i}", "equipment_id": "E1", "detected_ts": pd.Timestamp("2026-01-01") + pd.Timedelta(days=3 * i, hours=1)}
                for i in range(0, 20, 2)]
    return make_db(tmp_path_factory.mktemp("stats") / "w.duckdb",
                   {"product_batch": batches, "quality_inspection": insp, "downtime_event": downtime, "failure": failures,
                    "line": [{"line_id": "LA", "site_id": "S"}, {"line_id": "LB", "site_id": "S"}]},
                   as_of="2026-03-31T00:00:00")


def test_tool_registered() -> None:
    assert "statistics_summary" in registry()
    assert registry()["statistics_summary"].category == "analytics"


def test_describe_ratio_by_one_hop_group(qdb: Path) -> None:
    res = S.statistics_summary(qdb, {"table": "quality_inspection", "column": "defect_qty", "denominator": "inspected_qty",
                                     "group_by": ["product_batch.line_id"]})
    assert res.status == "ok"
    groups = {g["product_batch__line_id"]: g for g in res.data["groups"]}
    assert groups["LA"]["n"] == 30 and groups["LB"]["n"] == 30          # duplicate inspection excluded
    assert groups["LB"]["pooled_ratio"] > groups["LA"]["pooled_ratio"]
    kinds = {e.kind for e in res.evidence}
    assert EvidenceKind.record in kinds and EvidenceKind.computation in kinds
    rec = next(e for e in res.evidence if e.kind == EvidenceKind.record)
    assert rec.row_count == 60 and rec.locators[0].source_file == "quality_inspection.csv"
    assert all(f.status == FindingStatus.verified for f in res.findings)


def test_compare_groups_labels_association_not_causation(qdb: Path) -> None:
    res = S.statistics_summary(qdb, {"table": "quality_inspection", "column": "defect_qty", "target": "product_batch.line_id"})
    assert res.data["analysis"] == "compare_groups" and res.data["comparison"]["p_value"] < 1e-6
    inf = [f for f in res.findings if f.status == FindingStatus.inferred]
    assert inf and inf[0].basis == CauseBasis.statistical and "not evidence of causation" in inf[0].notes


def test_association_and_correlation_and_time_grain(qdb: Path) -> None:
    res = S.statistics_summary(qdb, {"table": "quality_inspection", "column": "result", "target": "product_batch.supplier"})
    assert res.data["analysis"] == "association" and "p_value" in res.data["association"]
    res2 = S.statistics_summary(qdb, {"table": "quality_inspection", "column": "defect_qty", "target": "inspected_qty"})
    assert res2.data["analysis"] == "correlate" and "insufficient" in res2.data["correlation"]  # inspected_qty constant
    res3 = S.statistics_summary(qdb, {"table": "quality_inspection", "column": "defect_qty", "time_grain": "month",
                                      "filters": {"product_batch.line_id": "LB"}})
    assert {g["period"][:7] for g in res3.data["groups"]} == {"2026-01", "2026-02", "2026-03"}
    assert res3.charts and res3.charts[0]["type"] == "line"


def test_window_and_validation_errors(qdb: Path) -> None:
    res = S.statistics_summary(qdb, {"table": "quality_inspection", "column": "defect_qty",
                                     "start": "2026-01-01", "end": "2026-01-11"})
    assert res.data["overall"]["n"] == 10
    bad = S.statistics_summary(qdb, {"table": "quality_inspection", "column": "nope"})
    assert bad.status == "error" and "unknown column" in bad.summary
    bad2 = S.statistics_summary(qdb, {"table": "nope", "column": "x"})
    assert bad2.status == "error"
    inj = S.statistics_summary(qdb, {"table": "quality_inspection", "column": 'defect_qty"; DROP TABLE x; --'})
    assert inj.status == "error"
    empty = S.statistics_summary(qdb, {"table": "quality_inspection", "column": "defect_qty", "filters": {"batch_id": "none"}})
    assert empty.status == "insufficient"


def test_precedence_via_tool(qdb: Path) -> None:
    res = run_tool(qdb, "statistics_summary", {"analysis": "precedence", "event_a": {"table": "downtime_event"},
                                               "event_b": {"table": "failure"}, "window_hours": 2, "match_on": "equipment_id",
                                               "n_permutations": 199})
    assert res.status == "ok", res.summary
    assert res.data["b_preceded"] == 10 and res.data["b_considered"] == 10 and res.data["p_value"] < 0.05
    f = res.findings[0]
    assert f.basis == CauseBasis.temporal and f.status == FindingStatus.inferred and "not proof" in f.notes
    assert any(e.table == "failure" and len(e.record_ids) == 10 for e in res.evidence)
