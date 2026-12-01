"""Generalisation check on the held-out variant (different plant, language, ids): the same generic
analytics must find the held-out precursors and the held-out supplier lot (truth read in the test only)."""
from __future__ import annotations

import json
from typing import Any

import pandas as pd
import pytest

from nexus.analytics.anomaly import anomaly_detect
from nexus.analytics.predictive import failure_risk, quality_risk
from nexus.core.context import AppContext
from tests.e2e_support import DATA_ROOT, build_dataset

pytestmark = pytest.mark.skipif(not (DATA_ROOT / "heldout" / "raw").exists(), reason="held-out dataset not generated")


@pytest.fixture(scope="module")
def heldout(tmp_path_factory: pytest.TempPathFactory) -> tuple[AppContext, dict[str, Any]]:
    s, _ = build_dataset("heldout", tmp_path_factory.mktemp("analytics_heldout"), hooks={})
    truth = json.loads((DATA_ROOT / "heldout" / "ground_truth" / "scenarios.json").read_text(encoding="utf-8"))
    return AppContext(settings=s), {x["id"]: x for x in truth["scenarios"]}


def test_heldout_precursors(heldout: tuple[AppContext, dict[str, Any]]) -> None:
    ctx, sc = heldout
    n = 0
    for s in sc.values():
        pre = s.get("precursor")
        if not pre:
            continue
        t0 = pd.Timestamp(s["date_range_utc"][0])
        with ctx.connect() as con:
            fid = con.execute("SELECT failure_id FROM main.failure WHERE equipment_id = ? AND NOT _is_duplicate AND "
                              "detected_ts BETWEEN ? AND ?", [s["entities"]["equipment"], t0 - pd.Timedelta(hours=12),
                                                              t0 + pd.Timedelta(hours=12)]).fetchone()[0]
        res = anomaly_detect(ctx, {"event_id": fid})
        assert res.data["earliest_precursor"]["sensor_id"] == pre["sensor_id"]
        p = {x["sensor_id"]: x for x in res.data["precursors"]}[pre["sensor_id"]]
        onset = pd.Timestamp(p["persistent_onset"]["robust"])
        assert pd.Timestamp(pre["ramp_start_utc"]) <= onset < t0 and p["direction"] == "up"
        if pre.get("first_exceedance_utc"):
            assert pd.Timestamp(p["first_normal_limit_exceedance"]) == pd.Timestamp(pre["first_exceedance_utc"])
        else:
            assert p["first_normal_limit_exceedance"] is None
        n += 1
    assert n >= 1


def test_heldout_quality_and_failure_risk(heldout: tuple[AppContext, dict[str, Any]]) -> None:
    ctx, sc = heldout
    lot = next(s for s in sc.values() if s["type"] == "supplier_lot_quality")["entities"]["lot"]
    assert quality_risk(ctx, {"group_by": "material_lot"}).data["flagged"] == [lot]
    res = failure_risk(ctx, {"use_cache": False})
    assert res.status == "ok" and res.data["validation"]["models"]["lightgbm"]["pr_auc"] is not None
    print("\nheld-out failure_risk: " + res.findings[0].claim)
