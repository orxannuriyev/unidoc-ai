"""Dynamic measures: schema-derived catalog, question resolution, comparison periods and guarded execution."""
from __future__ import annotations

from datetime import datetime

import duckdb
import pytest

from nexus.analytics import measures as M
from nexus.semantic.layer import load_semantic_layer


@pytest.fixture(scope="module")
def sem():
    return load_semantic_layer()


class _U:
    def __init__(self, sem, q, lang="az"):
        self.tables = [t for h in sem.glossary_lookup(q) for t in h.tables]
        self.resolved, self.language, self.time_grain, self.group_by = [], lang, None, []


def _keys(sem, table):
    return {m.key: m for m in M.catalog(sem)[table]}


def test_catalog_derives_value_and_never_sums_prices(sem):
    ms = _keys(sem, "sales_order")
    v = ms["sales_order.qty*sales_order.unit_price"]
    assert v.role == "value" and v.additive and v.currency == "t.currency"
    assert not ms["sales_order.unit_price"].additive          # a price is averaged, never added up
    # the transaction's own price wins over the master-data list price; cost comes from the product master
    assert "sales_order.qty*product.unit_price" not in ms
    assert "sales_order.qty*product.unit_cost" in ms
    assert any(m.role == "margin" for m in ms.values())


def test_snapshot_and_reference_columns(sem):
    ms = _keys(sem, "inventory_snapshot")
    assert "inventory_snapshot.on_hand_qty" in ms
    # reference values (safety stock, planned qty) never become value products
    assert not any("safety_stock*" in k for k in ms)
    assert not any("planned_qty*" in k for k in _keys(sem, "production_run"))


@pytest.mark.parametrize("q,table,measure,agg", [
    ("Keçən ay satışlarımızın vəziyyəti düşdümü?", "sales_order", "sales_order.qty*sales_order.unit_price", "sum"),
    ("Neçə müştəri Oktyabrda sifariş verib?", "sales_order", "sales_order.count", "count_distinct"),
    ("Neçə müştəri sifarişi gecikib?", "sales_order", "sales_order.count", "count"),
    ("Brak miqdarı xətt üzrə", "production_run", "production_run.scrap_qty", "sum"),
    ("Dayanmaların orta müddəti necə dəyişib?", "downtime_event", "downtime_event.duration_min", "avg"),
    ("Ötən ay neçə partiya istehsal olunub?", "product_batch", "product_batch.count", "count"),
    ("Ehtiyat hissə xərcləri artıb?", "maintenance_work_order", "maintenance_work_order.parts_cost", "sum"),
])
def test_understand(sem, q, table, measure, agg):
    r = M.understand(sem, q, _U(sem, q))
    p = r["params"]
    assert (p["table"], p["measure"], p["agg"]) == (table, measure, agg)


def test_revenue_uses_completion_basis_and_change_cues(sem):
    q = "What was our revenue last month?"
    p = M.understand(sem, q, _U(sem, q, "en"))["params"]
    assert p["basis"] == "done" and p["semantic_note"] == "revenue"
    assert M.understand(sem, "Satışlar necə dəyişib?", _U(sem, "Satışlar necə dəyişib?"))["compare_kind"] == "previous"
    # "necə" (how) is not "neçə" (how many)
    p2 = M.understand(sem, "Mənfəətimiz necə dəyişib?", _U(sem, "Mənfəətimiz necə dəyişib?"))["params"]
    assert p2["agg"] == "sum" and "-" in p2["measure"]


def test_no_guess_without_a_column(sem):
    r = M.understand(sem, "Orta yoxlama nümunə ölçüsü nə qədərdir?", _U(sem, "Orta yoxlama nümunə ölçüsü nə qədərdir?"))
    assert r is None or "params" not in r


def test_comparison_windows_and_alignment():
    w = M.make_window(datetime(2026, 10, 1), datetime(2026, 11, 1), "Asia/Baku", grain="month")
    c = M.comparison_window(w)
    assert c["local_start"].startswith("2026-09-01") and c["local_end"].startswith("2026-10-01")
    assert c["start"].startswith("2026-08-31T20:00")           # converted to UTC
    y = M.comparison_window(w, "yoy")
    assert y["local_start"].startswith("2025-10-01")
    cur = M.make_window(datetime(2026, 11, 1), datetime(2026, 12, 1), None, grain="month")
    a, b, days = M.align(cur, M.comparison_window(cur), datetime(2026, 11, 29).date())
    assert days == 29 and a["local_end"].startswith("2026-11-30") and b["local_end"].startswith("2026-10-30")


class _Ctx:
    def __init__(self, path, sem):
        self.path, self.semantic, self.version = path, sem, "test"

    def connect(self):
        return duckdb.connect(self.path, read_only=True)


def _db(tmp_path):
    p = str(tmp_path / "w.duckdb")
    con = duckdb.connect(p)
    lin = "_record_id VARCHAR, _source_file VARCHAR, _source_sheet VARCHAR, _source_row INT, _is_duplicate BOOLEAN"
    con.execute(f"CREATE TABLE sales_order (order_id VARCHAR, customer_id VARCHAR, product_id VARCHAR, qty DOUBLE, order_date DATE, "
                f"due_date DATE, ship_date DATE, status VARCHAR, unit_price DOUBLE, currency VARCHAR, late_penalty_per_day DOUBLE, {lin})")
    con.execute(f"CREATE TABLE product (product_id VARCHAR, name VARCHAR, family VARCHAR, unit_price DOUBLE, unit_cost DOUBLE, currency VARCHAR, {lin})")
    con.execute(f"CREATE TABLE customer (customer_id VARCHAR, name VARCHAR, segment VARCHAR, country VARCHAR, {lin})")
    rows = [  # Sep: 100 + 50 ; Oct: 120 + cancelled 999 + one without price
        ("O1", "C1", "P1", 10, "2026-09-05", "AZN", 10.0, "Shipped"), ("O2", "C2", "P1", 5, "2026-09-20", "AZN", 10.0, "Shipped"),
        ("O3", "C1", "P1", 12, "2026-10-03", "AZN", 10.0, "Shipped"), ("O4", "C2", "P1", 999, "2026-10-04", "AZN", 10.0, "Cancelled"),
        ("O5", "C3", "P1", 7, "2026-10-09", "AZN", None, "Open"),
    ]
    for i, (oid, c, pr, q, d, cur, price, st) in enumerate(rows):
        con.execute("INSERT INTO sales_order VALUES (?,?,?,?,?,NULL,NULL,?,?,?,NULL,?,?,?,?,false)",
                    [oid, c, pr, q, d, st, price, cur, f"so:s:{i + 2}", "so.csv", "-", i + 2])
    con.execute("INSERT INTO product VALUES ('P1','Water','W',11,6,'AZN','p:s:2','p.csv','-',2,false)")
    con.close()
    return p


def test_engine_compares_excludes_cancelled_and_counts_missing(tmp_path, sem):
    ctx = _Ctx(_db(tmp_path), sem)
    cur = M.make_window(datetime(2026, 10, 1), datetime(2026, 11, 1), None, grain="month")
    p = M.MeasureParams(table="sales_order", measure="sales_order.qty*sales_order.unit_price", window=cur,
                        compare=M.comparison_window(cur), lang="en", secondary=["sales_order.count"])
    res = M.measure_tool(ctx, p)
    assert res.status == "ok", res.summary
    d = res.data
    assert d["current"]["value"] == pytest.approx(120.0)        # cancelled 9 990 excluded, missing price left out
    # the data ends on 9 October: both months are compared over their first 9 days (like-for-like)
    assert d["methodology"]["comparison"]["aligned_days"] == 9
    assert d["previous"]["value"] == pytest.approx(100.0)
    assert d["current"]["missing"] == 1
    assert any("Cancelled" in f for f in d["methodology"]["filters"])
    change = res.findings[0]
    assert "increased" in change.claim and "+20.0%" in change.claim
    ids = {e.id for e in res.evidence}
    assert all(set(f.evidence_ids) <= ids for f in res.findings)
    comp = [e for e in res.evidence if e.kind.value == "computation"]
    assert comp and comp[0].output["change"] == pytest.approx(20.0)


def test_engine_says_no_data_after_the_data_ends(tmp_path, sem):
    ctx = _Ctx(_db(tmp_path), sem)
    w = M.make_window(datetime(2026, 12, 1), datetime(2027, 1, 1), None, grain="month")
    res = M.measure_tool(ctx, M.MeasureParams(table="sales_order", measure="sales_order.count", agg="count", window=w))
    assert res.status == "insufficient" and "no data" in res.summary


def test_iso_month_is_a_period():
    from nexus.semantic.timeparse import parse_time_expressions as p
    r = p("BKU-L1 xəttinin 2026-10 ayında OEE-si", datetime(2026, 11, 30, 20))
    assert r and r[0].label == "October 2026"
    assert [x.label for x in p("2026-10-14 tarixində", datetime(2026, 11, 30))] == ["2026-10-14"]
    assert p("version 3.2026-1", datetime(2026, 11, 30)) == []


def test_overrides_remove_condition_and_change_period(sem):
    from nexus.agent.router import Understanding, apply_overrides
    u = Understanding(question="q", language="az", resolved=["ProductionLine:L1"],
                      value_terms={"late": {"sales_order": ["t.x > 1"]}}, value_filters={"sales_order": ["t.x > 1"]},
                      glossary_terms=["late"])
    u.time_window = M.make_window(datetime(2026, 10, 1), datetime(2026, 11, 1), None, grain="month")
    u.compare = M.comparison_window(u.time_window)
    apply_overrides(None, u, {"remove_terms": ["late"], "remove_entities": ["ProductionLine:L1"],
                              "period": {"start": "2026-08-01", "end": "2026-08-31"}})
    assert u.value_filters == {} and u.resolved == []
    assert u.time_window["local_start"].startswith("2026-08-01") and u.time_window["local_end"].startswith("2026-09-01")
    assert u.compare["local_start"].startswith("2026-07-01")      # comparison follows the new period
    apply_overrides(None, u, {"compare": False})
    assert u.compare is None
