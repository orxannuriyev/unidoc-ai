"""Smoke test: build the demo dataset into a temp data dir through the API (register demo + build job)
and hit the Command Center, graph overview and evidence endpoints on real-sized data."""
from __future__ import annotations

import time

import pytest

from nexus.core.config import REPO_ROOT

from .api_support import client_for, make_settings

DEMO = REPO_ROOT / "data" / "demo" / "raw"


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    if not DEMO.is_dir():
        pytest.skip("demo dataset not generated")
    s = make_settings(tmp_path_factory.mktemp("api_demo") / "var", demo_data_dir=DEMO)
    c = client_for(s)
    r = c.post("/api/sources/demo", json={"build": True})
    assert r.status_code == 200 and r.json()["count"] >= 10 and r.json()["job_created"]
    jid = r.json()["job"]["job_id"]
    t0 = time.time()
    while time.time() - t0 < 900:
        job = c.get(f"/api/jobs/{jid}").json()
        if job["status"] in ("succeeded", "failed"):
            break
        time.sleep(1)
    assert job["status"] == "succeeded", job
    return {"client": c, "job": job}


def test_demo_status(demo):
    st = demo["client"].get("/api/status").json()
    assert st["warehouse"]["ready"] and st["synthetic"] is True
    assert st["warehouse"]["counts"]["downtime_event"] > 100 and st["graph"]["loaded"]


def test_demo_overview(demo):
    c = demo["client"]
    t0 = time.time()
    ov = c.get("/api/overview", params={"window": "last 30 days"}).json()
    first = time.time() - t0
    assert ov["synthetic"] is True and len(ov["sites"]) >= 2 and len(ov["lines"]) >= 3
    k = ov["kpis"]
    assert k["oee"]["status"] == "ok" and 0 < k["oee"]["value"] <= 1
    assert k["downtime"]["value"] > 0 and k["mttr"]["formula"]
    assert any(ln["kpis"]["oee"]["value"] is not None for ln in ov["lines"])
    assert ov["top_downtime_assets"]["items"] and ov["critical_events"]["items"]
    for item in ov["critical_events"]["items"][:5]:
        assert item["locator"]["record_id"] and item["locator"]["source_file"]
    t0 = time.time()
    again = c.get("/api/overview", params={"window": "last 30 days"}).json()
    assert again["kpis"]["oee"]["value"] == k["oee"]["value"] and time.time() - t0 < first  # cached per version
    demo["overview"] = ov


def test_demo_graph_overview(demo):
    g = demo["client"].get("/api/graph/overview").json()
    assert len(g["hierarchy"]) >= 2 and g["flow"]["nodes"] and g["flow"]["edges"]
    assert g["stats"]["nodes_by_class"]["Equipment"] > 10


def test_demo_evidence_records_from_overview(demo):
    c = demo["client"]
    ov = demo.get("overview") or c.get("/api/overview").json()
    ids = [e["locator"]["record_id"] for e in ov["critical_events"]["items"][:5]]
    r = c.get("/api/evidence/records", params=[("ids", i) for i in ids]).json()
    assert not r["missing"] and len(r["records"]) == len(ids)
    for rec in r["records"]:
        assert rec["locator"]["source_file"] and rec["locator"]["row"]
        assert rec["raw"] is not None and rec["source"]["synthetic"] is True
