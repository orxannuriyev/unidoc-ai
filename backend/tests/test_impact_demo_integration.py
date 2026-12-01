"""Integration: investigation tools on the DEMO warehouse (built into a temp dir) vs data/demo/ground_truth.

Ground truth (scenarios.json / facts.json) is read ONLY here. Tool inputs come from the truth's event
identifiers / dates (as a user question would), never the expected answers.

Run: cd backend && ../.venv/bin/python -m pytest -q tests/test_impact_demo_integration.py -s   (-s prints agreement)
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest

from nexus.analytics.impact import business_impact
from nexus.analytics.prioritize import maintenance_prioritize
from nexus.analytics.rca import root_cause_analysis
from nexus.analytics.simulate import scenario_simulate
from nexus.core.context import AppContext

from .e2e_support import DATA_ROOT, build_dataset

VARIANT = "demo"
GT = DATA_ROOT / VARIANT / "ground_truth"
pytestmark = pytest.mark.skipif(not (DATA_ROOT / VARIANT / "raw").exists(), reason="demo dataset not generated")
AGREEMENT: list[tuple] = []


def _check(scn: str, name: str, expected, got, ok: bool) -> bool:
    AGREEMENT.append((scn, name, expected, got, bool(ok)))
    return bool(ok)


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    s, report = build_dataset(VARIANT, tmp_path_factory.mktemp("inv_demo"))
    assert report.published
    ctx = AppContext(s)
    sc = {x["id"]: x for x in json.loads((GT / "scenarios.json").read_text(encoding="utf-8"))["scenarios"]}
    facts_raw = json.loads((GT / "facts.json").read_text(encoding="utf-8"))
    facts = {f["id"]: f for f in (facts_raw["facts"] if isinstance(facts_raw, dict) else facts_raw)}
    yield {"ctx": ctx, "sc": sc, "facts": facts}
    print("\n[demo investigation agreement]")
    for scn, name, exp, got, ok in AGREEMENT:
        print(f"  {'OK ' if ok else 'MISS'} {scn:<16} {name:<34} expected={exp!r} got={got!r}")
    n_ok = sum(1 for a in AGREEMENT if a[4])
    print(f"  => {n_ok}/{len(AGREEMENT)} checks agree")


def _utc(s: str) -> datetime:
    return datetime.fromisoformat(s.replace(" ", "T"))


def _fact(env, scn, key):
    return env["facts"][env["sc"][scn]["fact_ids"][key]]


def _within(f, got) -> bool:
    tol = f.get("tolerance") or 0
    return got is not None and abs(float(got) - float(f["value"])) <= max(float(tol), 1e-6)


def test_s1_rca_documented_cause_dependency_and_timeline(env):
    s1 = env["sc"]["S1"]
    start, end = _utc(s1["date_range_utc"][0]), _utc(s1["date_range_utc"][1])
    day0 = start.replace(hour=0, minute=0) - timedelta(hours=4)
    res = root_cause_analysis(env["ctx"], {"site": [s1["entities"]["site"]], "start": day0.isoformat(),
                                           "end": (day0 + timedelta(days=1)).isoformat(), "max_events": 1})
    assert res.status == "ok", res.summary
    inc = res.data["incidents"][0]
    ok = [
        _check("S1", "top incident equipment", s1["entities"]["equipment"], inc["equipment_id"],
               inc["equipment_id"] == s1["entities"]["equipment"]),
        _check("S1", "stop window (UTC)", [start.isoformat(), end.isoformat()], [inc["start"], inc["end"]],
               inc["start"] == start.isoformat() and inc["end"] == end.isoformat()),
        _check("S1", "line minutes", s1["duration_min"], inc["line_minutes"], abs(inc["line_minutes"] - s1["duration_min"]) < 0.5),
    ]
    h1 = inc["hypotheses"][0]
    truth_cause = s1["documented_cause"].lower()
    ok.append(_check("S1", "H1 basis/status", "documented/verified", f"{h1['basis']}/{h1['status']}",
                     h1["basis"] == "documented" and h1["status"] == "verified"))
    ok.append(_check("S1", "H1 documented cause", s1["documented_cause"], h1["statement"],
                     all(w in h1["statement"].lower() for w in ("bearing", "compressor")) or
                     h1["statement"].lower().startswith(truth_cause[:30])))
    ok.append(_check("S1", "failure component", s1["entities"]["component"], h1.get("component_id"),
                     h1.get("component_id") == s1["entities"]["component"]))
    via = next(st["via"] for st in s1["causal_chain"] if st["type"] == "propagation")
    sl = inc["structural_links"][0]
    ok.append(_check("S1", "dependency entry points", sorted(via), sl["entry_equipment"], sorted(via) == sl["entry_equipment"]))
    f_sl = next(f for f in res.findings if f.id == sl["finding"])
    ok.append(_check("S1", "dependency link status", "verified", f_sl.status.value, f_sl.status.value == "verified"))
    pre = s1["precursor"]
    hit = next((p for p in inc["precursors"] if p["sensor_id"] == pre["sensor_id"]), {})
    ok.append(_check("S1", "precursor first exceedance", pre["first_exceedance_utc"], hit.get("first_exceedance"),
                     hit.get("first_exceedance") == _utc(pre["first_exceedance_utc"]).isoformat()))
    kinds = [c["kind"] for c in inc["causal_chains"][0]["links"]]
    ok.append(_check("S1", "chain order", "precursor<failure<propagation<line_stop", kinds,
                     kinds.index("precursor") < kinds.index("failure") < kinds.index("propagation") < kinds.index("line_stop")))
    tl = res.data["timeline"]
    ok.append(_check("S1", "timeline chronological", True, [e["ts"] for e in tl] == sorted(e["ts"] for e in tl),
                     [e["ts"] for e in tl] == sorted(e["ts"] for e in tl)))
    wo = s1["entities"]["work_order"]
    ok.append(_check("S1", "timeline has work order", wo, any(wo in e["label"] for e in tl), any(wo in e["label"] for e in tl)))
    exc = next((e for e in tl if e["kind"] == "sensor_exceedance" and pre["sensor_id"] in e["label"]), None)
    dt = next((e for e in tl if e["kind"] == "downtime"), None)
    ok.append(_check("S1", "timeline precursor before stop", True, bool(exc and dt and exc["ts"] < dt["ts"]),
                     bool(exc and dt and exc["ts"] < dt["ts"])))
    # evidence locators point at the truth rows (file / sheet / physical row)
    ev = {e.id: e for e in res.evidence}
    locs = {(l.source_file, l.sheet, l.row) for e in ev.values() for l in e.locators}
    _locators_agree(res, s1, ("failure", "propagation"))
    docs = {d["source_file"] for d in inc["documents"]["documents"]}
    for d in s1["documents"]:
        name = d["file"].split("/")[-1]
        ok.append(_check("S1", f"document {name[:22]}", True, name in docs, name in docs))
    ok.append(_check("S1", "no contradiction", 0, len(inc["contradictions"]), not inc["contradictions"]))
    assert all(ok) and all(a[4] for a in AGREEMENT if a[1].startswith("locator")), [a for a in AGREEMENT if not a[4]]


def _locators_agree(res, scn, types) -> None:
    locs = {(l.source_file, None if l.sheet in (None, "-") else l.sheet, l.row) for e in res.evidence for l in e.locators}
    for st in scn["causal_chain"]:
        if st["type"] not in types:
            continue
        for loc in st.get("evidence", []):
            if loc["file"].startswith("cmms"):
                want = (loc["file"], None, loc["row"])
                got = any(l[0] == loc["file"] and l[2] == loc["row"] for l in locs)
            else:
                want = (loc["file"], loc["sheet"] or None, loc["physical_row"])
                got = want in locs
            _check(scn["id"], f"locator {st['type']} {loc['file'][:16]}:{loc.get('physical_row', loc['row'])}", want, got, got)


def test_s1_business_impact_against_facts(env):
    s1 = env["sc"]["S1"]
    res = business_impact(env["ctx"], {"event_ids": [s1["entities"]["work_order"]]})
    assert res.status == "ok", res.summary
    b = {x["bucket"]: x for x in res.data["financials"]["buckets"]}
    line = s1["entities"]["lines"][0]
    lp = res.data["lost_production"][line]
    pid = s1["expected_impact"]["product"]
    ok = [
        _check("S1", "lost good units (F314)", _fact(env, "S1", "lost_good")["value"], lp["lost_good_units"],
               _within(_fact(env, "S1", "lost_good"), lp["lost_good_units"])),
        _check("S1", "capacity loss (F312)", _fact(env, "S1", "lost_capacity_BKU-L1")["value"], lp["capacity_units"],
               _within(_fact(env, "S1", "lost_capacity_BKU-L1"), lp["capacity_units"])),
        _check("S1", "downtime cost (F313)", _fact(env, "S1", "downtime_cost_BKU-L1")["value"], b["downtime_cost"]["value"],
               _within(_fact(env, "S1", "downtime_cost_BKU-L1"), b["downtime_cost"]["value"])),
        _check("S1", "margin loss (F315)", _fact(env, "S1", "margin_loss")["value"], b["lost_contribution_margin"]["value"],
               _within(_fact(env, "S1", "margin_loss"), b["lost_contribution_margin"]["value"])),
        _check("S1", "revenue at risk (F331)", _fact(env, "S1", "revenue_at_risk")["value"],
               b["revenue_at_risk_delayed_orders"]["value"],
               _within(_fact(env, "S1", "revenue_at_risk"), b["revenue_at_risk_delayed_orders"]["value"])),
        _check("S1", "penalty (F332)", _fact(env, "S1", "penalty")["value"], b["penalty_exposure"]["value"],
               _within(_fact(env, "S1", "penalty"), b["penalty_exposure"]["value"])),
    ]
    late = sorted(x["order_id"] for x in res.data["orders"]["late_already"])
    ok.append(_check("S1", "delayed orders (F329)", sorted(s1["expected_impact"]["delayed_orders"]), late,
                     late == sorted(s1["expected_impact"]["delayed_orders"])))
    cust = sorted(c["customer_id"] for c in res.data["customers"] if c["late"])
    ok.append(_check("S1", "delayed-order customers", sorted(s1["expected_impact"]["delayed_order_customers"]), cust,
                     cust == sorted(s1["expected_impact"]["delayed_order_customers"])))
    inv = {x["date"]: x for x in res.data["inventory"][pid]["series"]}
    for d, v in s1["expected_impact"]["on_hand"].items():
        got = inv.get(d, {}).get("on_hand")
        ok.append(_check("S1", f"on hand {d}", v, got, got == v))
    fa = res.data["inventory"][pid]["first_after"]
    ok.append(_check("S1", "below safety stock on event day", True, fa["below_safety_stock"], fa["below_safety_stock"] is True))
    ok.append(_check("S1", "buckets not additive", True, bool(res.data["financials"]["not_additive"]),
                     bool(res.data["financials"]["not_additive"])))
    n0 = len(AGREEMENT)
    _locators_agree(res, s1, ("failure", "propagation", "production_loss", "inventory_shortage", "delivery_impact"))
    for st in s1["causal_chain"]:
        for r in st.get("runs", []):
            for loc in r["evidence"]:
                got = any(l.source_file == loc["file"] and l.row == loc["physical_row"] for e in res.evidence for l in e.locators)
                _check("S1", f"locator run {r['run_id']}", loc["physical_row"], got, got)
    assert all(ok) and all(a[4] for a in AGREEMENT[n0:]), [a for a in AGREEMENT if not a[4]]


def test_s5_contradiction_and_impact(env):
    s5, con = env["sc"]["S5"], env["sc"]["S5-contradiction"]
    start = _utc(s5["date_range_utc"][0])
    res = root_cause_analysis(env["ctx"], {"equipment": [s5["entities"]["equipment"]], "start": start.isoformat(),
                                           "end": (start + timedelta(hours=1)).isoformat()})
    inc = res.data["incidents"][0]
    dur = next((c for c in inc["contradictions"] if c["what"] == "downtime duration"), None)
    ok = [
        _check("S5", "contradiction surfaced", True, dur is not None, dur is not None),
        _check("S5", "documented value", f"{con['documented_value']['downtime_min']} min", dur and dur["documented_value"],
               bool(dur) and dur["documented_value"] == f"{con['documented_value']['downtime_min']} min"),
        _check("S5", "structured value", f"{con['structured_value']['downtime_min']} min", dur and dur["structured_value"],
               bool(dur) and dur["structured_value"] == f"{con['structured_value']['downtime_min']} min"),
        _check("S5", "contradiction doc", con["documented_value"]["source"].split("/")[-1], dur and dur["doc"],
               bool(dur) and dur["doc"] == con["documented_value"]["source"].split("/")[-1]),
    ]
    ev = {e.id: e for e in res.evidence}
    ok.append(_check("S5", "conflicts_with linked", True, bool(dur) and dur["log_evidence_id"] in ev[dur["doc_eid"]].conflicts_with,
                     bool(dur) and dur["log_evidence_id"] in ev[dur["doc_eid"]].conflicts_with))
    corr_doc = con["corroborating"][0]["file"].split("/")[-1]
    corroborated = any(corr_doc in f.claim and "agrees" in f.claim for f in res.findings)
    ok.append(_check("S5", "corroborating shift log", corr_doc, corroborated, corroborated))
    h1 = inc["hypotheses"][0]
    ok.append(_check("S5", "H1 documented cause", s5["documented_cause"], h1["statement"],
                     h1["basis"] == "documented" and "gearbox" in h1["statement"].lower()))
    pre = s5["precursor"]
    hit = next((p for p in inc["precursors"] if p["sensor_id"] == pre["sensor_id"]), {})
    ok.append(_check("S5", "precursor first exceedance", pre["first_exceedance_utc"], hit.get("first_exceedance"),
                     hit.get("first_exceedance") == _utc(pre["first_exceedance_utc"]).isoformat()))
    imp = business_impact(env["ctx"], {"event_ids": [s5["entities"]["work_order"]]})
    b = {x["bucket"]: x for x in imp.data["financials"]["buckets"]}
    lp = imp.data["lost_production"][s5["entities"]["lines"][0]]
    ok += [
        _check("S5", "lost good units (F337)", _fact(env, "S5", "lost_good")["value"], lp["lost_good_units"],
               _within(_fact(env, "S5", "lost_good"), lp["lost_good_units"])),
        _check("S5", "downtime cost (F336)", _fact(env, "S5", "downtime_cost_SMQ-L1")["value"], b["downtime_cost"]["value"],
               _within(_fact(env, "S5", "downtime_cost_SMQ-L1"), b["downtime_cost"]["value"])),
        _check("S5", "margin loss (F338)", _fact(env, "S5", "margin_loss")["value"], b["lost_contribution_margin"]["value"],
               _within(_fact(env, "S5", "margin_loss"), b["lost_contribution_margin"]["value"])),
    ]
    # Sumgait has no late-penalty parameter (missing on purpose) -> unavailable or nothing late
    pen = b["penalty_exposure"]
    ok.append(_check("S5", "penalty param missing handled", "unavailable|0", (pen["status"], pen["value"]),
                     pen["status"] == "unavailable" or pen["value"] == 0))
    assert all(ok), [a for a in AGREEMENT if not a[4]]


def test_missing_downtime_cost_parameter_line(env):
    """finance_parameters.csv omits downtime_cost_per_hour for one line on purpose: never estimated."""
    con = env["ctx"].connect()
    try:
        lines = [r[0] for r in con.execute("SELECT line_id FROM main.line WHERE nominal_rate_per_hour IS NOT NULL").fetchall()]
        with_rate = {r[0] for r in con.execute("SELECT scope FROM main.financial_parameter "
                                               "WHERE parameter = 'downtime_cost_per_hour'").fetchall()}
        missing = [l for l in lines if l not in with_rate]
        row = con.execute("SELECT _record_id FROM main.downtime_event WHERE line_id = ? AND category = 'unplanned' "
                          "AND NOT _is_duplicate ORDER BY duration_min DESC LIMIT 1", [missing[0]]).fetchone() if missing else None
    finally:
        con.close()
    assert missing and row
    res = business_impact(env["ctx"], {"event_ids": [row[0]]})
    b = {x["bucket"]: x for x in res.data["financials"]["buckets"]}
    ok = _check("missing-input", f"downtime cost {missing[0]}", "unavailable", b["downtime_cost"]["status"],
                b["downtime_cost"]["status"] == "unavailable" and any(missing[0] in m for m in b["downtime_cost"]["missing_inputs"]))
    assert ok


def test_simulation_and_prioritization_smoke(env):
    s1, s4 = env["sc"]["S1"], env["sc"]["S4"]
    start = _utc(s1["date_range_utc"][0])
    sim = scenario_simulate(env["ctx"], {"equipment": s1["entities"]["equipment"], "n_runs": 200,
                                         "start": (start - timedelta(hours=6, minutes=40)).isoformat(),
                                         "scenarios": [{"kind": "downtime", "hours": s1["duration_min"] / 60},
                                                       {"kind": "redundancy", "switchover_min": 5}]})
    assert sim.status == "ok" and sim.data["simulated"]
    dt = next(x for x in sim.data["scenarios"] if x["scenario"] == "downtime")
    delayed = len(s1["expected_impact"]["delayed_orders"])
    _check("S1-sim", "forced outage late orders (det.)", delayed, dt["deterministic"]["late_orders"],
           dt["deterministic"]["late_orders"] is not None)
    lost_truth = s1["expected_impact"]["lost_good_units_simulation"]
    _check("S1-sim", "forced outage lost good (det.)", lost_truth, round(dt["deterministic"]["lost_good_units"]),
           abs(dt["deterministic"]["lost_good_units"] - lost_truth) / lost_truth < 0.15)
    pr = maintenance_prioritize(env["ctx"], {"technician_hours_capacity": 24})
    assert pr.status == "ok"
    top = [r["equipment_id"] for r in pr.data["ranking"][:3]]
    s4_eq = s4["entities"]["equipment"]
    _check("S4", "bottleneck asset in top-3 priority", s4_eq, top, s4_eq in top)
    assert pr.data["allocation"]["total_hours"] <= 24
