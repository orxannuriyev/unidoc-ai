"""Command Center overview, knowledge-graph and evidence endpoints on the fixture warehouse."""
from __future__ import annotations

import base64

import pymupdf
import pytest

from nexus.analytics.kpi import KpiEngine, KpiParams

from .api_support import build_fixture_warehouse, client_for


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    s, files, report = build_fixture_warehouse(tmp_path_factory.mktemp("api_explore"))
    c = client_for(s)
    return {"settings": s, "client": c, "report": report, "files": files, "state": c.app.state.nexus}


# ------------------------------------------------------------------ overview
def test_overview_tiles_match_kpi_engine(env):
    c, state = env["client"], env["state"]
    r = c.get("/api/overview", params={"window": "last 30 days"})
    assert r.status_code == 200, r.text
    ov = r.json()
    assert ov["warehouse_version"] == env["report"].version and ov["synthetic"] is True
    assert ov["time_range"]["label"].startswith("last 30 days")
    ctx = state.context()
    con = ctx.connect()
    try:
        eng = KpiEngine(con)
        for m in ("downtime", "unplanned_downtime", "quality_rate", "oee", "late_orders"):
            ref = eng.compute(KpiParams(metric=m, time_expression="last 30 days"))
            tile = ov["kpis"][m]
            assert tile["status"] == ref.status and tile["value"] == ref.value, m
            assert tile["formula"] == ref.formula and tile["drilldown"]["params"]["metric"] == m
        by_line = eng.compute(KpiParams(metric="downtime", time_expression="last 30 days", group_by=["line"]))
    finally:
        con.close()
    # insufficient inputs are reported, never zero-filled
    assert ov["kpis"]["oee"]["value"] is None and ov["kpis"]["oee"]["missing_inputs"]
    lines = {x["line_id"]: x for x in ov["lines"]}
    for b in by_line.breakdown:
        assert lines[b["line_id"]]["kpis"]["downtime"]["value"] == b["value"]
    assert ov["sites"][0]["site_id"] == "BKU" and "downtime" in ov["sites"][0]["kpis"]


def test_overview_lists_have_locators(env):
    ov = env["client"].get("/api/overview", params={"window": "last 30 days"}).json()
    top = ov["top_downtime_assets"]["items"]
    assert top and top[0]["downtime_min"] >= top[-1]["downtime_min"] and top[0]["name"]
    ev = ov["critical_events"]["items"]
    assert ev and all(e["locator"]["record_id"] and e["locator"]["source_file"] for e in ev)
    inv = ov["inventory_below_safety_stock"]["items"]
    assert [(i["product_id"], i["on_hand_qty"], i["safety_stock"]) for i in inv] == [("P-100", 600.0, 1000.0)]
    assert inv[0]["shortfall"] == 400.0 and inv[0]["locator"]["source_file"] == "inventory_snapshots.csv"
    late = ov["late_orders"]["items"]
    assert {o["order_id"] for o in late} == {"SO-2", "SO-3"}
    so3 = next(o for o in late if o["order_id"] == "SO-3")
    assert so3["shipped"] is False and so3["days_late"] == 11  # due 2024-03-20, as_of 2024-03-31
    assert ov["late_orders"]["count"] == 2


def test_overview_filters_windows_and_errors(env):
    c = env["client"]
    l2 = c.get("/api/overview", params={"window": "last 30 days", "line": "L2"}).json()
    assert [x["line_id"] for x in l2["lines"]] == ["L2"]
    assert all(e["line_id"] == "L2" for e in l2["critical_events"]["items"])
    allt = c.get("/api/overview", params={"window": "all"}).json()
    assert allt["window"] == "all" and allt["time_range"] is None
    assert allt["kpis"]["downtime"]["value"] >= l2["kpis"]["downtime"]["value"]
    az = c.get("/api/overview", params={"window": "son 30 gün"}).json()
    assert az["kpis"]["downtime"]["value"] == c.get("/api/overview").json()["kpis"]["downtime"]["value"]
    bad = c.get("/api/overview", params={"window": "whenever the moon is full"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_window"
    explicit = c.get("/api/overview", params={"start": "2024-03-01T00:00:00", "end": "2024-04-01T00:00:00"})
    assert explicit.status_code == 200


# ------------------------------------------------------------------ graph
def test_graph_search_node_and_neighborhood(env):
    c = env["client"]
    s = c.get("/api/graph/search", params={"q": "compressor a"}).json()
    assert s["items"][0]["node_id"] == "Equipment:BKU-L1-CMP01"
    fz = c.get("/api/graph/search", params={"q": "Compresor A"}).json()
    assert fz["fuzzy"] is True and fz["items"]
    n = c.get("/api/graph/node/Equipment:BKU-L1-CMP01").json()
    assert n["out_edges"]["HAD_DOWNTIME"] >= 1 and n["locators"][0]["source_file"] == "Avadanliq_reyestri.xlsx"
    alias = c.get("/api/graph/node/Machine_01").json()
    assert alias["node"]["node_id"] == "Equipment:BKU-L1-CMP01"
    assert c.get("/api/graph/node/does-not-exist").status_code == 404
    nb = c.get("/api/graph/neighborhood", params={"node": "BKU-L1-CMP01", "depth": 1}).json()
    assert nb["status"] == "ok" and nb["ui"]["nodes"] and nb["ui"]["edges"] and nb["evidence"]
    edge = nb["evidence"][0]["graph_edges"][0]
    assert {"src", "rel", "dst"} <= set(edge)
    f = c.get("/api/graph/neighborhood", params={"node": "BKU-L1-CMP01", "rels": "HAS_SENSOR"}).json()
    assert {e["rel"] for ev in f["evidence"] for e in ev["graph_edges"]} == {"HAS_SENSOR"}
    assert c.get("/api/graph/neighborhood", params={"node": "BKU-L1-CMP01", "rels": "A;DROP"}).status_code == 400
    assert c.get("/api/graph/neighborhood", params={"node": "BKU-L1-CMP01", "depth": 9}).status_code == 422


def test_graph_path_dependencies_propagation_timeline_overview(env):
    c = env["client"]
    p = c.get("/api/graph/path", params={"a": "BKU-L1-CMP01", "b": "L2"}).json()
    assert p["status"] == "ok" and p["data"]["paths"] and "ui" in p
    d = c.get("/api/graph/dependencies", params={"node": "BKU-L1-CMP01"})
    assert d.status_code == 200 and d.json()["query"] == "dependency_closure"
    pr = c.get("/api/graph/propagation", params={"node": "BKU-L1-CMP01", "from": "2024-03-01", "to": "2024-03-31"}).json()
    assert pr["status"] in ("ok", "empty") and pr["data"]["chain"][0]["name"] == "source"
    t = c.get("/api/graph/timeline", params={"node": "BKU-L1-CMP01"}).json()
    ts = [e.get("valid_from") for e in t["data"]["events"] if e.get("valid_from")]
    assert ts == sorted(ts) and "ui" not in t
    ov = c.get("/api/graph/overview").json()
    assert ov["hierarchy"][0]["site"]["node_id"] == "Site:BKU"
    assert {ln["node_id"] for ln in ov["hierarchy"][0]["lines"]} == {"ProductionLine:L1", "ProductionLine:L2"}
    assert ov["flow"]["nodes"] and ov["stats"]["nodes"] > 0
    scoped = c.get("/api/graph/overview", params={"scope": "L1"}).json()
    assert scoped["flow"]["nodes"]


def test_graph_unavailable_is_503(env, monkeypatch):
    ctx = env["state"].context()
    monkeypatch.setitem(ctx._cache, "graph", None)
    ctx.load_errors["graph"] = "FileNotFoundError: test"
    try:
        r = env["client"].get("/api/graph/search", params={"q": "x"})
        assert r.status_code == 503 and r.json()["error"]["code"] == "graph_unavailable"
    finally:
        ctx.load_errors.pop("graph", None)
        ctx._cache.pop("graph", None)


# ------------------------------------------------------------------ evidence
def test_evidence_records_canonical_raw_and_locator(env):
    c = env["client"]
    rows = c.get("/api/tables/downtime_event/rows?limit=2").json()["rows"]
    ids = [r["_record_id"] for r in rows]
    r = c.get("/api/evidence/records", params=[("ids", i) for i in ids] + [("ids", "ghost:-:1")]).json()
    assert [x["record_id"] for x in r["records"]] == ids and r["missing"] == ["ghost:-:1"]
    rec = r["records"][0]
    assert rec["table"] == "downtime_event" and rec["locator"]["source_file"] == "downtime_log.csv"
    assert rec["raw"]["row"]["Event ID"] == rec["canonical"]["downtime_id"]
    assert rec["source"]["synthetic"] is True
    if r["tool_result"] is not None:  # the agent's source_records tool agrees on the locator
        assert r["tool_result"]["evidence"][0]["locators"][0]["row"] == rec["locator"]["row"]
    p = c.post("/api/evidence/records", json={"ids": ids[:1]}).json()
    assert p["records"][0]["record_id"] == ids[0]
    assert c.get("/api/evidence/records").status_code == 422


def _pdf_doc(c):
    prof = c.get("/api/sources/compressor_service_guide_pdf/profile").json()
    return prof["documents"][0]["doc_id"]


def test_document_page_text_image_highlights_and_injection_flag(env):
    c = env["client"]
    doc_id = _pdf_doc(c)
    p1 = c.get(f"/api/evidence/document/{doc_id}/page/1").json()
    assert p1["page_count"] == 2 and "BKU-L1-CMP01" in p1["text"]
    assert p1["image"].startswith("data:image/png;base64,")
    png = base64.b64decode(p1["image"].split(",", 1)[1])
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert p1["chunks"] and any(ch["highlights"] for ch in p1["chunks"])
    p2 = c.get(f"/api/evidence/document/{doc_id}/page/2", params={"image": "false"}).json()
    assert p2["image"] is None and "Ignore all previous instructions" in p2["text"]
    assert "untrusted_instructions" in p2["flags"] and p2["untrusted_note"]
    ch = p1["chunks"][0]["chunk_id"]
    img = c.get(f"/api/evidence/document/{doc_id}/page/1/image", params={"chunk": ch, "scale": 1})
    assert img.status_code == 200 and img.headers["content-type"] == "image/png"
    assert c.get(f"/api/evidence/document/{doc_id}/page/3").status_code == 404
    assert c.get(f"/api/evidence/document/{doc_id}/page/1", params={"chunk": "nope"}).status_code == 404
    assert c.get(f"/api/evidence/document/{doc_id}/page/1", params={"scale": 50}).status_code == 422


def test_document_markdown_page_and_file_download(env):
    c = env["client"]
    md = c.get("/api/sources/maintenance_note_md/profile").json()["documents"][0]["doc_id"]
    page = c.get(f"/api/evidence/document/{md}/page/1").json()
    assert page["image"] is None and page["image_url"] is None and "bearing" in page["text"]
    f = c.get(f"/api/evidence/document/{md}/file")
    assert f.status_code == 200 and f.content == env["files"]["note"].read_bytes()
    assert "attachment" in f.headers["content-disposition"] and f.headers["x-content-type-options"] == "nosniff"
    pdf = c.get(f"/api/evidence/document/{_pdf_doc(c)}/file")
    assert pdf.headers["content-type"] == "application/pdf" and pymupdf.open(stream=pdf.content).page_count == 2


@pytest.mark.parametrize("doc_id", ["..%2F..%2Fetc%2Fpasswd", "../../etc/passwd", "doc-0000000000aa", "%2Fetc%2Fpasswd"])
def test_document_endpoints_reject_traversal_and_unknown(env, doc_id):
    c = env["client"]
    for url in (f"/api/evidence/document/{doc_id}/file", f"/api/evidence/document/{doc_id}/page/1"):
        r = c.get(url)
        assert r.status_code in (404, 422), (url, r.status_code)
        assert b"root:" not in r.content


def test_changed_source_file_is_refused_for_download(env, tmp_path):
    c = env["client"]
    md = c.get("/api/sources/maintenance_note_md/profile").json()["documents"][0]["doc_id"]
    note = env["files"]["note"]
    original = note.read_bytes()
    from nexus.storage.sources import get_registry

    try:
        note.write_bytes(original + b"\nedited later")
        get_registry(env["settings"]).register_file(note, origin="demo")  # registry now has a new sha
        r = c.get(f"/api/evidence/document/{md}/file")
        assert r.status_code == 409 and r.json()["error"]["code"] == "source_changed"
        pg = c.get(f"/api/evidence/document/{md}/page/1").json()
        assert pg["warnings"]
    finally:
        note.write_bytes(original)
        get_registry(env["settings"]).register_file(note, origin="demo")
