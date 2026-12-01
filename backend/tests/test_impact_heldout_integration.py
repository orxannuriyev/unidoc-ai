"""Generalization: the investigation tools on the HELD-OUT warehouse (other industry, language, ids, currency) vs
data/heldout/ground_truth. Ground truth is read only here; tool inputs are event ids / dates.

Run: cd backend && ../.venv/bin/python -m pytest -q tests/test_impact_heldout_integration.py -s
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest

from nexus.analytics.impact import business_impact
from nexus.analytics.prioritize import maintenance_prioritize
from nexus.analytics.rca import root_cause_analysis
from nexus.core.context import AppContext

from .e2e_support import DATA_ROOT, build_dataset

VARIANT = "heldout"
GT = DATA_ROOT / VARIANT / "ground_truth"
pytestmark = pytest.mark.skipif(not (DATA_ROOT / VARIANT / "raw").exists(), reason="held-out dataset not generated")
AGREEMENT: list[tuple] = []


def _check(scn, name, exp, got, ok):
    AGREEMENT.append((scn, name, exp, got, bool(ok)))
    return bool(ok)


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    s, report = build_dataset(VARIANT, tmp_path_factory.mktemp("inv_heldout"))
    assert report.published
    sc = {x["id"]: x for x in json.loads((GT / "scenarios.json").read_text(encoding="utf-8"))["scenarios"]}
    fr = json.loads((GT / "facts.json").read_text(encoding="utf-8"))
    facts = {f["id"]: f for f in (fr["facts"] if isinstance(fr, dict) else fr)}
    yield {"ctx": AppContext(s), "sc": sc, "facts": facts}
    print("\n[held-out investigation agreement]")
    for scn, name, exp, got, ok in AGREEMENT:
        print(f"  {'OK ' if ok else 'MISS'} {scn:<16} {name:<30} expected={exp!r} got={got!r}")
    print(f"  => {sum(1 for a in AGREEMENT if a[4])}/{len(AGREEMENT)} checks agree")


def _utc(s):
    return datetime.fromisoformat(s.replace(" ", "T"))


def _within(f, got):
    return got is not None and abs(float(got) - float(f["value"])) <= max(float(f.get("tolerance") or 0), 1e-6)


def test_h1_two_line_propagation_rca_and_impact(env):
    h1 = env["sc"]["H1"]
    start = _utc(h1["date_range_utc"][0])
    res = root_cause_analysis(env["ctx"], {"site": [h1["entities"]["site"]], "start": (start - timedelta(hours=6)).isoformat(),
                                           "end": (start + timedelta(hours=18)).isoformat(), "max_events": 1})
    inc = res.data["incidents"][0]
    h = inc["hypotheses"][0]
    ok = [_check("H1", "top incident equipment", h1["entities"]["equipment"], inc["equipment_id"],
                 inc["equipment_id"] == h1["entities"]["equipment"]),
          _check("H1", "lines", sorted(h1["entities"]["lines"]), inc["lines"], inc["lines"] == sorted(h1["entities"]["lines"])),
          _check("H1", "H1 documented", h1["documented_cause"], h["statement"],
                 h["basis"] == "documented" and h["status"] == "verified" and "bearing" in h["statement"].lower())]
    for st in h1["causal_chain"]:
        if st["type"] == "propagation":
            sl = next((x for x in inc["structural_links"] if x["line"] == st["entity"]), {})
            ok.append(_check("H1", f"dependency {st['entity']}", st["via"], sl.get("entry_equipment"),
                             sl.get("entry_equipment") == st["via"]))
    pre = h1["precursor"]
    hit = next((p for p in inc["precursors"] if p["sensor_id"] == pre["sensor_id"]), {})
    ok.append(_check("H1", "precursor first exceedance", pre["first_exceedance_utc"], hit.get("first_exceedance"),
                     hit.get("first_exceedance") == _utc(pre["first_exceedance_utc"]).isoformat()))
    imp = business_impact(env["ctx"], {"event_ids": [h1["entities"]["work_order"]]})
    b = {x["bucket"]: x for x in imp.data["financials"]["buckets"]}
    f = lambda k: env["facts"][h1["fact_ids"][k]]  # noqa: E731
    dc_truth = sum(f(k)["value"] for k in h1["fact_ids"] if k.startswith("downtime_cost_"))
    ok += [
        _check("H1", "lost good units", f("lost_good")["value"], imp.data["lost_good_units_total"],
               _within(f("lost_good"), imp.data["lost_good_units_total"])),
        _check("H1", "downtime cost (2 lines)", dc_truth, b["downtime_cost"]["value"],
               b["downtime_cost"]["value"] is not None and abs(b["downtime_cost"]["value"] - dc_truth) < 0.05),
        _check("H1", "margin loss", f("margin_loss")["value"], b["lost_contribution_margin"]["value"],
               _within(f("margin_loss"), b["lost_contribution_margin"]["value"])),
        _check("H1", "revenue at risk", f("revenue_at_risk")["value"], b["revenue_at_risk_delayed_orders"]["value"],
               _within(f("revenue_at_risk"), b["revenue_at_risk_delayed_orders"]["value"])),
        _check("H1", "penalty", f("penalty")["value"], b["penalty_exposure"]["value"], _within(f("penalty"), b["penalty_exposure"]["value"])),
        _check("H1", "delayed order value", f("delayed_value")["value"], imp.data["orders"]["late_orders_value_total"],
               _within(f("delayed_value"), imp.data["orders"]["late_orders_value_total"])),
    ]
    late = sorted(x["order_id"] for x in imp.data["orders"]["late_already"])
    ok.append(_check("H1", "delayed orders", sorted(h1["expected_impact"]["delayed_orders"]), late,
                     late == sorted(h1["expected_impact"]["delayed_orders"])))
    for line in h1["entities"]["lines"]:
        cap = env["facts"][h1["fact_ids"][f"lost_capacity_{line}"]]
        ok.append(_check("H1", f"capacity loss {line}", cap["value"], imp.data["lost_production"][line]["capacity_units"],
                         _within(cap, imp.data["lost_production"][line]["capacity_units"])))
    assert all(ok), [a for a in AGREEMENT if not a[4]]


def test_h5_contradiction_ru_document(env):
    h5, con = env["sc"]["H5"], env["sc"]["H5-contradiction"]
    start = _utc(h5["date_range_utc"][0])
    res = root_cause_analysis(env["ctx"], {"equipment": [h5["entities"]["equipment"]], "start": start.isoformat(),
                                           "end": (start + timedelta(hours=1)).isoformat()})
    inc = res.data["incidents"][0]
    c = {x["what"]: x for x in inc["contradictions"]}
    dv, sv = con["documented_value"], con["structured_value"]
    ok = [_check("H5", "duration contradiction", (f"{dv['downtime_min']} min", f"{sv['downtime_min']} min"),
                 (c.get("downtime duration", {}).get("documented_value"), c.get("downtime duration", {}).get("structured_value")),
                 c.get("downtime duration", {}).get("documented_value") == f"{dv['downtime_min']} min"
                 and c.get("downtime duration", {}).get("structured_value") == f"{sv['downtime_min']} min"),
          _check("H5", "restart contradiction", (dv["restart_local"], sv["restart_local"]),
                 (c.get("restart time", {}).get("documented_value"), c.get("restart time", {}).get("structured_value")),
                 c.get("restart time", {}).get("documented_value") == f"{dv['restart_local']} local"
                 and c.get("restart time", {}).get("structured_value") == f"{sv['restart_local']} local"),
          _check("H5", "H1 documented", h5["documented_cause"], inc["hypotheses"][0]["statement"],
                 inc["hypotheses"][0]["basis"] == "documented" and "gearbox" in inc["hypotheses"][0]["statement"].lower())]
    pre = next((p for p in inc["precursors"] if p["sensor_id"] == h5["precursor"]["sensor_id"]), {})
    ok.append(_check("H5", "no limit exceedance (truth: none)", h5["precursor"]["first_exceedance_utc"],
                     pre.get("first_exceedance"), pre.get("first_exceedance") is None))
    assert all(ok), [a for a in AGREEMENT if not a[4]]


def test_h4_bottleneck_priority(env):
    h4 = env["sc"]["H4"]
    pr = maintenance_prioritize(env["ctx"], {})
    top = [r["equipment_id"] for r in pr.data["ranking"][:3]]
    assert _check("H4", "bottleneck in top-3", h4["entities"]["equipment"], top, h4["entities"]["equipment"] in top)
