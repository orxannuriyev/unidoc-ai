"""Rule-level tests for analytics/impact.py on a tiny hand-built canonical warehouse.

The fixture (``make_warehouse``) is generic synthetic data (invented ids, not the demo dataset) and is
reused by the RCA / simulation / prioritization rule tests.
"""
from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Any

import duckdb
import pytest

from nexus.analytics.impact import (
    ANTI_DOUBLE_COUNTING_RULES,
    business_impact,
    group_incidents,
    merge_intervals,
    select_downtime,
    InvestigationData,
)
from nexus.core.evidence import FindingStatus
from nexus.core.tooling import registry

LIN = [("_record_id", "VARCHAR"), ("_source_id", "VARCHAR"), ("_source_file", "VARCHAR"), ("_source_sheet", "VARCHAR"),
       ("_source_row", "INTEGER"), ("_is_duplicate", "BOOLEAN")]

SCHEMA: dict[str, list[tuple[str, str]]] = {
    "site": [("site_id", "VARCHAR"), ("name", "VARCHAR"), ("timezone", "VARCHAR")],
    "line": [("line_id", "VARCHAR"), ("site_id", "VARCHAR"), ("name", "VARCHAR"), ("nominal_rate_per_hour", "DOUBLE")],
    "equipment": [("equipment_id", "VARCHAR"), ("line_id", "VARCHAR"), ("name", "VARCHAR"), ("equipment_type", "VARCHAR"),
                  ("criticality", "VARCHAR"), ("process_step", "INTEGER")],
    "equipment_dependency": [("from_equipment_id", "VARCHAR"), ("to_equipment_id", "VARCHAR"), ("dependency_type", "VARCHAR")],
    "component": [("component_id", "VARCHAR"), ("equipment_id", "VARCHAR"), ("name", "VARCHAR")],
    "product": [("product_id", "VARCHAR"), ("name", "VARCHAR"), ("unit_price", "DOUBLE"), ("unit_cost", "DOUBLE"),
                ("currency", "VARCHAR")],
    "customer": [("customer_id", "VARCHAR"), ("name", "VARCHAR"), ("segment", "VARCHAR")],
    "production_run": [("run_id", "VARCHAR"), ("line_id", "VARCHAR"), ("product_id", "VARCHAR"), ("start_ts", "TIMESTAMP"),
                       ("end_ts", "TIMESTAMP"), ("planned_time_min", "DOUBLE"), ("run_time_min", "DOUBLE"),
                       ("planned_qty", "DOUBLE"), ("produced_qty", "DOUBLE"), ("good_qty", "DOUBLE"), ("scrap_qty", "DOUBLE")],
    "downtime_event": [("downtime_id", "VARCHAR"), ("equipment_id", "VARCHAR"), ("line_id", "VARCHAR"),
                       ("start_ts", "TIMESTAMP"), ("end_ts", "TIMESTAMP"), ("duration_min", "DOUBLE"), ("category", "VARCHAR"),
                       ("reason_code", "VARCHAR"), ("description", "VARCHAR"), ("failure_id", "VARCHAR"), ("wo_id", "VARCHAR"),
                       ("equipment_id_raw", "VARCHAR")],
    "failure": [("failure_id", "VARCHAR"), ("equipment_id", "VARCHAR"), ("component_id", "VARCHAR"),
                ("failure_mode", "VARCHAR"), ("detected_ts", "TIMESTAMP"), ("severity", "VARCHAR"), ("documented_cause", "VARCHAR")],
    "maintenance_work_order": [("wo_id", "VARCHAR"), ("equipment_id", "VARCHAR"), ("failure_id", "VARCHAR"),
                               ("wo_type", "VARCHAR"), ("priority", "VARCHAR"), ("status", "VARCHAR"),
                               ("created_ts", "TIMESTAMP"), ("started_ts", "TIMESTAMP"), ("completed_ts", "TIMESTAMP"),
                               ("technician", "VARCHAR"), ("labor_hours", "DOUBLE"), ("notes", "VARCHAR")],
    "inventory_snapshot": [("product_id", "VARCHAR"), ("warehouse", "VARCHAR"), ("snapshot_date", "DATE"),
                           ("on_hand_qty", "DOUBLE"), ("safety_stock", "DOUBLE")],
    "sales_order": [("order_id", "VARCHAR"), ("customer_id", "VARCHAR"), ("product_id", "VARCHAR"), ("qty", "DOUBLE"),
                    ("order_date", "DATE"), ("due_date", "DATE"), ("ship_date", "DATE"), ("status", "VARCHAR"),
                    ("unit_price", "DOUBLE"), ("currency", "VARCHAR"), ("late_penalty_per_day", "DOUBLE")],
    "financial_parameter": [("parameter", "VARCHAR"), ("scope", "VARCHAR"), ("value", "DOUBLE"), ("unit", "VARCHAR"),
                            ("note", "VARCHAR"), ("scope_raw", "VARCHAR")],
    "sensor": [("sensor_id", "VARCHAR"), ("equipment_id", "VARCHAR"), ("measure", "VARCHAR"), ("unit", "VARCHAR"),
               ("normal_min", "DOUBLE"), ("normal_max", "DOUBLE")],
    "sensor_reading": [("sensor_id", "VARCHAR"), ("ts", "TIMESTAMP"), ("value", "DOUBLE")],
}
META = {
    "build_info": [("key", "VARCHAR"), ("value", "VARCHAR")],
    "document_chunks": [("chunk_id", "VARCHAR"), ("doc_id", "VARCHAR"), ("source_file", "VARCHAR"), ("page", "INTEGER"),
                        ("section", "VARCHAR"), ("lang", "VARCHAR"), ("text", "VARCHAR"), ("source_id", "VARCHAR"),
                        ("doc_title", "VARCHAR"), ("doc_type", "VARCHAR"), ("suspicious", "BOOLEAN")],
    "document_mentions": [("chunk_id", "VARCHAR"), ("doc_id", "VARCHAR"), ("entity_type", "VARCHAR"), ("entity_id", "VARCHAR")],
}

T = datetime


def base_rows() -> dict[str, list[dict[str, Any]]]:
    """A utility (UT-AIR) supplies both machines of line LA; it fails 2030-03-10 06:00-08:00 UTC (120 min)."""
    return {
        "site": [{"site_id": "S1", "name": "Plant One", "timezone": "Asia/Dubai"}],
        "line": [{"line_id": "LA", "site_id": "S1", "name": "Line A", "nominal_rate_per_hour": 600.0},
                 {"line_id": "LB", "site_id": "S1", "name": "Line B", "nominal_rate_per_hour": 300.0},
                 {"line_id": "UT", "site_id": "S1", "name": "Utilities", "nominal_rate_per_hour": None}],
        "equipment": [
            {"equipment_id": "UT-AIR", "line_id": "UT", "name": "Air Unit", "equipment_type": "compressor", "criticality": "A"},
            {"equipment_id": "LA-M1", "line_id": "LA", "name": "Mixer A", "equipment_type": "mixer", "criticality": "B", "process_step": 1},
            {"equipment_id": "LA-M2", "line_id": "LA", "name": "Packer A", "equipment_type": "packer", "criticality": "C", "process_step": 2},
            {"equipment_id": "LB-M1", "line_id": "LB", "name": "Mixer B", "equipment_type": "mixer", "criticality": "B", "process_step": 1}],
        "equipment_dependency": [
            {"from_equipment_id": "UT-AIR", "to_equipment_id": "LA-M1", "dependency_type": "supplies_utility"},
            {"from_equipment_id": "UT-AIR", "to_equipment_id": "LA-M2", "dependency_type": "supplies_utility"},
            {"from_equipment_id": "LA-M1", "to_equipment_id": "LA-M2", "dependency_type": "feeds"}],
        "component": [{"component_id": "UT-AIR-BRG", "equipment_id": "UT-AIR", "name": "Main bearing"}],
        "product": [{"product_id": "P1", "name": "Widget", "unit_price": 10.0, "unit_cost": 6.0, "currency": "XCU"},
                    {"product_id": "P2", "name": "Gadget", "unit_price": 5.0, "unit_cost": 4.0, "currency": "XCU"}],
        "customer": [{"customer_id": "C1", "name": "Cust One"}, {"customer_id": "C2", "name": "Cust Two"}],
        "production_run": [
            {"run_id": "R0", "line_id": "LA", "product_id": "P1", "start_ts": T(2030, 3, 9, 20), "end_ts": T(2030, 3, 10, 4),
             "planned_time_min": 480, "run_time_min": 480, "planned_qty": 4000, "produced_qty": 4000, "good_qty": 3900, "scrap_qty": 100},
            {"run_id": "R1", "line_id": "LA", "product_id": "P1", "start_ts": T(2030, 3, 10, 4), "end_ts": T(2030, 3, 10, 12),
             "planned_time_min": 480, "run_time_min": 360, "planned_qty": 4000, "produced_qty": 3000, "good_qty": 2900, "scrap_qty": 100},
            {"run_id": "R2", "line_id": "LB", "product_id": "P2", "start_ts": T(2030, 3, 10, 4), "end_ts": T(2030, 3, 10, 12),
             "planned_time_min": 480, "run_time_min": 480, "planned_qty": 2000, "produced_qty": 2000, "good_qty": 1990, "scrap_qty": 10}],
        "downtime_event": [
            {"downtime_id": "D100", "equipment_id": "UT-AIR", "line_id": "LA", "start_ts": T(2030, 3, 10, 6),
             "end_ts": T(2030, 3, 10, 8), "duration_min": 120, "category": "unplanned", "reason_code": "UTIL",
             "description": "Air unit tripped", "failure_id": "W1", "wo_id": "W1"},
            {"downtime_id": "D090", "equipment_id": "LB-M1", "line_id": "LB", "start_ts": T(2030, 3, 1, 6),
             "end_ts": T(2030, 3, 1, 6, 30), "duration_min": 30, "category": "planned", "reason_code": "PM"}],
        "failure": [{"failure_id": "W1", "equipment_id": "UT-AIR", "component_id": "UT-AIR-BRG", "failure_mode": "Bearing failure",
                     "detected_ts": T(2030, 3, 10, 6, 5), "severity": "high"}],
        "maintenance_work_order": [
            {"wo_id": "W1", "equipment_id": "UT-AIR", "failure_id": "W1", "wo_type": "corrective", "status": "completed",
             "created_ts": T(2030, 3, 10, 6, 5), "started_ts": T(2030, 3, 10, 6, 15), "completed_ts": T(2030, 3, 10, 7, 50),
             "labor_hours": 3.0, "notes": "Main bearing seized; replaced."}],
        "inventory_snapshot": [
            {"product_id": "P1", "warehouse": "WH1", "snapshot_date": date(2030, 3, 9), "on_hand_qty": 5000, "safety_stock": 2000},
            {"product_id": "P1", "warehouse": "WH1", "snapshot_date": date(2030, 3, 10), "on_hand_qty": 1500, "safety_stock": 2000},
            {"product_id": "P1", "warehouse": "WH1", "snapshot_date": date(2030, 3, 11), "on_hand_qty": 1500, "safety_stock": 2000}],
        "sales_order": [
            {"order_id": "O1", "customer_id": "C1", "product_id": "P1", "qty": 800, "due_date": date(2030, 3, 10),
             "ship_date": date(2030, 3, 10), "status": "Shipped", "unit_price": 10.0, "currency": "XCU"},
            {"order_id": "O2", "customer_id": "C1", "product_id": "P1", "qty": 1000, "due_date": date(2030, 3, 10),
             "status": "Backorder", "unit_price": 10.0, "currency": "XCU"},
            {"order_id": "O3", "customer_id": "C2", "product_id": "P1", "qty": 400, "due_date": date(2030, 3, 11),
             "status": "Backorder", "unit_price": 10.0, "currency": "XCU"},
            {"order_id": "O4", "customer_id": "C2", "product_id": "P1", "qty": 2000, "due_date": date(2030, 3, 13),
             "status": "Open", "unit_price": 10.0, "currency": "XCU"},
            {"order_id": "O5", "customer_id": "C1", "product_id": "P1", "qty": 100, "due_date": date(2030, 3, 9),
             "status": "Backorder", "unit_price": 10.0, "currency": "XCU"},
            {"order_id": "O6", "customer_id": "C1", "product_id": "P1", "qty": 999, "due_date": date(2030, 3, 10),
             "status": "Cancelled", "unit_price": 10.0, "currency": "XCU"}],
        "financial_parameter": [
            {"parameter": "downtime_cost_per_hour", "scope": "LA", "value": 1000.0, "unit": "XCU/h", "scope_raw": "LA"},
            {"parameter": "late_penalty_pct_per_day", "scope": "S1", "value": 1.0, "unit": "% of order value per day",
             "scope_raw": "Plant One"}],
        "sensor": [{"sensor_id": "UT-AIR-VIB", "equipment_id": "UT-AIR", "measure": "vibration", "unit": "mm/s",
                    "normal_min": 0.0, "normal_max": 7.0}],
        "sensor_reading": [],
        "build_info": [{"key": "as_of", "value": "2030-03-11T20:00:00"}],
        "document_chunks": [],
        "document_mentions": [],
    }


def make_warehouse(path: Path, rows: dict[str, list[dict[str, Any]]] | None = None) -> Path:
    rows = rows if rows is not None else base_rows()
    con = duckdb.connect(str(path))
    con.execute("CREATE SCHEMA IF NOT EXISTS meta")
    for schema, defs in (("main", SCHEMA), ("meta", META)):
        for table, cols in defs.items():
            all_cols = cols + (LIN if schema == "main" else [])
            con.execute(f'CREATE TABLE {schema}."{table}" (' + ", ".join(f'"{c}" {t}' for c, t in all_cols) + ")")
            for i, r in enumerate(rows.get(table, []), start=2):
                vals = dict(r)
                if schema == "main":
                    vals.setdefault("_record_id", f"{table}_csv:-:{i}")
                    vals.setdefault("_source_id", f"{table}_csv")
                    vals.setdefault("_source_file", f"{table}.csv")
                    vals.setdefault("_source_sheet", "-")
                    vals.setdefault("_source_row", i)
                    vals.setdefault("_is_duplicate", False)
                names = [c for c, _ in all_cols]
                con.execute(f'INSERT INTO {schema}."{table}" VALUES (' + ", ".join("?" for _ in names) + ")",
                            [vals.get(c) for c in names])
    con.close()
    return path


class FakeCtx:
    """Minimal AppContext stand-in: read-only connections to a file warehouse, no graph / doc index."""

    def __init__(self, path: Path):
        self.path = path
        self.version = "vtest"
        self.graph = None
        self.doc_index = None
        self.semantic = None
        self.settings = None

    def connect(self) -> duckdb.DuckDBPyConnection:
        return duckdb.connect(str(self.path), read_only=True)


@pytest.fixture()
def ctx(tmp_path):
    return FakeCtx(make_warehouse(tmp_path / "w.duckdb"))


def ctx_with(tmp_path, mutate) -> FakeCtx:
    rows = base_rows()
    mutate(rows)
    return FakeCtx(make_warehouse(tmp_path / "w2.duckdb", rows))


def bucket(res, name):
    return next(b for b in res.data["financials"]["buckets"] if b["bucket"] == name)


# =============================================================================== tests


def test_tools_registered():
    import nexus.analytics.prioritize  # noqa: F401
    import nexus.analytics.rca  # noqa: F401
    import nexus.analytics.simulate  # noqa: F401

    reg = registry()
    for name in ("root_cause_analysis", "business_impact", "scenario_simulate", "maintenance_prioritize"):
        assert name in reg and reg[name].read_only
        assert reg[name].json_schema()["parameters"]["type"] == "object"


def test_impact_chain_quantities_and_buckets(ctx):
    res = business_impact(ctx, {"event_ids": ["W1"]})
    assert res.status == "ok", res.summary
    lp = res.data["lost_production"]["LA"]
    assert lp["capacity_units"] == pytest.approx(1200.0)                 # 2 h x 600/h
    assert lp["lost_good_units"] == pytest.approx(120 * 2900 / 360, abs=1e-3)
    assert lp["lost_produced_units"] == pytest.approx(1000.0)
    assert lp["planned_vs_actual_shortfall"] == pytest.approx(1000.0)
    assert lp["primary_basis"] == "run_rate"
    assert "upper bound" in lp["primary_reason"]
    # structural link utility -> line entry points
    assert res.data["lines"]["LA"]["via_equipment"] == ["LA-M1", "LA-M2"]
    # financial buckets
    assert bucket(res, "downtime_cost")["value"] == pytest.approx(2000.0)
    assert bucket(res, "lost_contribution_margin")["value"] == pytest.approx(120 * 2900 / 360 * 4.0, abs=1e-2)
    assert bucket(res, "revenue_at_risk_delayed_orders")["value"] == pytest.approx(14000.0)
    assert bucket(res, "penalty_exposure")["value"] == pytest.approx(100.0)   # O2: 10000 x 1% x 1 day; O3: 0 days
    # every bucket has formula + evidence that exists
    ids = {e.id for e in res.evidence}
    for b in res.data["financials"]["buckets"]:
        assert b["formula"] and b["evidence_ids"] and set(b["evidence_ids"]) <= ids
    for f in res.findings:
        assert set(f.evidence_ids) <= ids


def test_anti_double_counting_rules(ctx):
    res = business_impact(ctx, {"event_ids": ["D100"]})
    fin = res.data["financials"]
    assert {r["id"] for r in res.data["rules"]} == {r["id"] for r in ANTI_DOUBLE_COUNTING_RULES}
    # no grand total that adds realized and potential buckets
    assert not any(k for k in fin if "total" in k.lower())
    assert ["downtime_cost", "lost_contribution_margin"] in fin["not_additive"]
    assert ["lost_contribution_margin", "revenue_at_risk_delayed_orders"] in fin["not_additive"]
    kinds = {b["bucket"]: b["kind"] for b in fin["buckets"]}
    assert kinds["downtime_cost"] == "realized" and kinds["lost_contribution_margin"] == "realized"
    assert kinds["revenue_at_risk_delayed_orders"] == "potential" and kinds["penalty_exposure"] == "potential"
    # impact steps: finance steps carry realized flags consistent with the buckets
    fsteps = {s["entity_id"]: s for s in res.data["impact_chain"] if s["stage"] == "finance"}
    assert fsteps["downtime_cost"]["realized"] and not fsteps["revenue_at_risk_delayed_orders"]["realized"]
    assert "not additive" in res.summary.lower() or "not additive" in str(res.charts).lower()


def test_recoverable_output_turns_margin_into_potential(ctx):
    res = business_impact(ctx, {"event_ids": ["W1"], "lost_production_recoverable": True})
    assert bucket(res, "lost_contribution_margin")["kind"] == "potential"


def test_overlapping_rows_are_merged_per_line(tmp_path):
    def mut(r):
        r["downtime_event"].append({"downtime_id": "D101", "equipment_id": "LA-M1", "line_id": "LA",
                                    "start_ts": T(2030, 3, 10, 7), "end_ts": T(2030, 3, 10, 8, 30), "duration_min": 90,
                                    "category": "unplanned", "reason_code": "JAM"})
    c = ctx_with(tmp_path, mut)
    res = business_impact(c, {"line": ["LA"], "start": "2030-03-10T00:00:00", "end": "2030-03-11T00:00:00"})
    assert res.data["lines"]["LA"]["stop_min"] == pytest.approx(150.0)        # union 06:00-08:30, not 120 + 90
    assert any("R4" in w for w in res.warnings)
    assert bucket(res, "downtime_cost")["value"] == pytest.approx(2500.0)


def test_missing_financial_inputs_are_unavailable(tmp_path):
    def mut(r):
        r["financial_parameter"] = [
            {"parameter": "late_penalty_pct_per_day", "scope": None, "value": 1.0, "unit": "%", "scope_raw": "Unknown Plant"}]
        r["product"][0]["unit_cost"] = None
    c = ctx_with(tmp_path, mut)
    res = business_impact(c, {"event_ids": ["W1"]})
    dc = bucket(res, "downtime_cost")
    assert dc["status"] == "unavailable" and dc["value"] is None
    assert any("downtime_cost_per_hour" in m and "LA" in m for m in dc["missing_inputs"])
    lm = bucket(res, "lost_contribution_margin")
    assert lm["status"] == "unavailable" and lm["value"] is None
    assert any("P1" in m for m in lm["missing_inputs"])
    pen = bucket(res, "penalty_exposure")
    assert pen["status"] == "unavailable" and pen["value"] is None
    assert any("unresolved scope" in n for n in pen["notes"])          # NULL-scope row never guessed
    # revenue at risk only needs order prices -> still available
    assert bucket(res, "revenue_at_risk_delayed_orders")["value"] == pytest.approx(14000.0)
    unavailable_claims = [f for f in res.findings if f.status == FindingStatus.insufficient]
    assert any("Downtime cost" in f.claim for f in unavailable_claims)
    step = next(s for s in res.data["impact_chain"] if s["entity_id"] == "downtime_cost")
    assert step["missing_inputs"] and step["status"] == "insufficient_evidence" and step["quantity"] is None


def test_site_scoped_rate_and_per_minute_parameter(tmp_path):
    def mut(r):
        r["financial_parameter"][0] = {"parameter": "downtime_cost_per_minute", "scope": "S1", "value": 20.0,
                                       "unit": "XCU/min", "scope_raw": "Plant One"}
    res = business_impact(ctx_with(tmp_path, mut), {"event_ids": ["W1"]})
    assert bucket(res, "downtime_cost")["value"] == pytest.approx(2 * 20.0 * 60)


def test_orders_late_vs_at_risk_and_exclusions(ctx):
    res = business_impact(ctx, {"event_ids": ["W1"]})
    o = res.data["orders"]
    assert sorted(x["order_id"] for x in o["late_already"]) == ["O2", "O3"]
    assert [x["order_id"] for x in o["at_risk"]] == ["O4"]
    assert o["excluded"]["cancelled"] == 1 and o["excluded"]["due_before_event"] == 1
    assert o["lost_output_covers_late_qty"] is False        # 1400 units late > 966.7 lost good units
    late = {x["order_id"]: x for x in o["late_already"]}
    assert late["O2"]["days_late"] == 1 and late["O3"]["days_late"] == 0
    cust = {c["customer_id"]: c for c in res.data["customers"]}
    assert cust["C1"]["late"] == ["O2"] and cust["C2"]["at_risk"] == ["O4"]
    st = [s for s in res.data["impact_chain"] if s["stage"] == "order"]
    assert any(s["realized"] for s in st) and any(not s["realized"] for s in st)


def test_inventory_projection_and_attribution(ctx):
    res = business_impact(ctx, {"event_ids": ["W1"]})
    inv = res.data["inventory"]["P1"]
    fa = inv["first_after"]
    assert fa["date"] == "2030-03-10" and fa["on_hand"] == 1500 and fa["below_safety_stock"] is True
    assert fa["projected_without_event"] == pytest.approx(1500 + 120 * 2900 / 360, abs=0.01)
    assert inv["attribution"] == "breach_attributable_to_event"   # 2466.7 >= 2000 without the stop


def test_capacity_basis_when_no_runs(tmp_path):
    def mut(r):
        r["production_run"] = [x for x in r["production_run"] if x["line_id"] != "LA"]
    res = business_impact(ctx_with(tmp_path, mut), {"event_ids": ["W1"]})
    lp = res.data["lost_production"]["LA"]
    assert lp["primary_basis"] == "capacity" and lp["primary_value"] == pytest.approx(1200.0)
    assert lp["lost_good_units"] is None
    assert bucket(res, "lost_contribution_margin")["status"] == "unavailable"


def test_no_events_is_insufficient(ctx):
    res = business_impact(ctx, {"line": ["LB"], "start": "2030-03-10T00:00:00", "end": "2030-03-11T00:00:00"})
    assert res.status == "insufficient"
    assert business_impact(ctx, {}).status == "insufficient"


def test_incident_grouping_and_intervals(ctx):
    with InvestigationData(ctx) as d:
        dt, cov = select_downtime(d, event_ids=["W1"])
        inc = group_incidents(dt)
    assert len(inc) == 1 and inc[0].equipment_id == "UT-AIR" and inc[0].lines == ["LA"]
    assert inc[0].line_minutes == pytest.approx(120.0)
    assert merge_intervals([(T(2030, 1, 1, 1), T(2030, 1, 1, 3)), (T(2030, 1, 1, 2), T(2030, 1, 1, 4)),
                            (T(2030, 1, 1, 5), T(2030, 1, 1, 6))]) == [(T(2030, 1, 1, 1), T(2030, 1, 1, 4)),
                                                                       (T(2030, 1, 1, 5), T(2030, 1, 1, 6))]


def test_utility_failure_on_two_lines_is_one_incident(tmp_path):
    def mut(r):
        r["downtime_event"].append({"downtime_id": "D100b", "equipment_id": "UT-AIR", "line_id": "LB",
                                    "start_ts": T(2030, 3, 10, 6), "end_ts": T(2030, 3, 10, 8), "duration_min": 120,
                                    "category": "unplanned"})
    c = ctx_with(tmp_path, mut)
    with InvestigationData(c) as d:
        dt, _ = select_downtime(d, equipment=["UT-AIR"])
        inc = group_incidents(dt)
    assert len(inc) == 1 and inc[0].lines == ["LA", "LB"]
    assert inc[0].line_minutes == pytest.approx(240.0) and inc[0].max_minutes == pytest.approx(120.0)
