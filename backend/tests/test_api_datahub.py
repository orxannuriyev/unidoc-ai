"""Data Hub endpoints: sources, uploads (validation), builds as background jobs, profiles, mappings,
quality, entity review queue (confirm / reject -> overrides + audit), relationships and tables."""
from __future__ import annotations

import io
import json
import shutil
import time
import zipfile

import pytest

from nexus.core.audit import get_audit_log
from nexus.storage.overrides import get_override_store

from .api_support import build_fixture_warehouse, client_for, make_settings


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    root = tmp_path_factory.mktemp("api_datahub")
    s, files, report = build_fixture_warehouse(root, upload_max_mb=1)
    return {"settings": s, "client": client_for(s), "report": report, "files": files, "root": root}


def _wait(c, job_id, timeout=240):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = c.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("succeeded", "failed"):
            return j
        time.sleep(0.25)
    raise AssertionError("job did not finish")


# ------------------------------------------------------------------ sources
def test_list_sources_merges_registry_and_warehouse(env):
    r = env["client"].get("/api/sources").json()
    by = {s["source_id"]: s for s in r["sources"]}
    assert "downtime_log_csv" in by and "compressor_service_guide_pdf" in by
    d = by["downtime_log_csv"]
    assert "path" not in d
    assert d["warehouse"]["rows"] >= 9 and d["warehouse"]["same_file"] is True and d["needs_rebuild"] is False
    assert 0 <= d["warehouse"]["quality_score"] <= 100
    assert by["compressor_service_guide_pdf"]["warehouse"]["document_chunks"] >= 2
    assert r["rebuild_suggested"] is False


def test_source_profile(env):
    r = env["client"].get("/api/sources/downtime_log_csv/profile").json()
    assert r["ingested"] and r["tables"][0]["canonical_table"] == "downtime_event"
    cols = {c["column"]: c for c in r["columns"]}
    assert cols["Start Time"]["mapping"]["canonical_column"] == "start_ts"
    assert isinstance(cols["Start Time"]["examples"], list)
    assert env["client"].get("/api/sources/nope_csv/profile").status_code == 404
    assert env["client"].get("/api/sources/..%2F..%2Fetc/profile").status_code in (404, 422)


def test_upload_valid_csv_is_registered_and_audited(env):
    c = env["client"]
    data = b"Machine,Start,Minutes\nBKU-L1-CMP01,2024-03-20 08:00,30\n"
    r = c.post("/api/sources/upload", files=[("files", ("../../etc/new downtime.csv", data, "text/csv"))],
               data={"synthetic": "true"}, headers={"X-User": "alice <script>"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["accepted"] == 1 and body["rebuild_required"] is True
    src = body["results"][0]["source"]
    assert src["file_name"] == "new downtime.csv" and src["origin"] == "upload" and src["synthetic"] is True
    stored = list(env["settings"].uploads_dir.glob("*new downtime.csv"))
    assert len(stored) == 1 and stored[0].read_bytes() == data
    e = get_audit_log(env["settings"]).read(limit=5, action="upload")[0]
    assert e["target"] == src["source_id"] and e["actor"] == "alicescript"
    lst = {s["source_id"]: s for s in c.get("/api/sources").json()["sources"]}
    assert lst[src["source_id"]]["needs_rebuild"] is True and lst[src["source_id"]]["warehouse"] is None
    env["uploaded"] = src["source_id"]


@pytest.mark.parametrize("name,data,code", [
    ("evil.exe", b"MZ....", 415),
    ("archive.csv", b"PK\x03\x04" + b"0" * 100, 400),
    ("fake.pdf", b"not a pdf at all", 400),
    ("empty.csv", b"", 400),
    ("bin.csv", b"a,b\n\x00\x01\x02", 400),
])
def test_upload_rejections(env, name, data, code):
    r = env["client"].post("/api/sources/upload", files=[("files", (name, data, "application/octet-stream"))])
    assert r.status_code == code, r.text
    assert r.json()["error"]["code"] == "upload_rejected"


def test_upload_zip_bomb_xlsx_rejected(env):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("xl/bomb.xml", "0" * 5_000_000)
    r = env["client"].post("/api/sources/upload", files=[("files", ("bomb.xlsx", buf.getvalue(), "application/zip"))])
    assert r.status_code == 400 and "zip bomb" in r.json()["error"]["message"]


def test_upload_size_limit(env):
    big = b"a,b\n" + b"1,2\n" * (700 * 1024)  # ~2.8 MB > 1 MB limit (+1 MB multipart allowance)
    r = env["client"].post("/api/sources/upload", files=[("files", ("big.csv", big, "text/csv"))])
    assert r.status_code == 413
    assert r.json()["error"]["code"] in ("payload_too_large", "upload_rejected")
    assert not list(env["settings"].uploads_dir.glob("*big.csv"))


def test_upload_partial_success(env):
    r = env["client"].post("/api/sources/upload", files=[
        ("files", ("ok2.csv", b"a,b\n1,2\n", "text/csv")), ("files", ("bad.exe", b"x", "application/octet-stream"))])
    assert r.status_code == 201
    st = [x["status"] for x in r.json()["results"]]
    assert st == ["accepted", "rejected"]
    sid = r.json()["results"][0]["source"]["source_id"]
    assert env["client"].delete(f"/api/sources/{sid}").status_code == 200


def test_delete_source_removes_uploaded_file_only(env):
    c = env["client"]
    sid = env["uploaded"]
    r = c.delete(f"/api/sources/{sid}")
    assert r.status_code == 200 and r.json()["file_deleted"] is True
    assert not list(env["settings"].uploads_dir.glob("*new downtime.csv"))
    assert c.delete(f"/api/sources/{sid}").status_code == 404
    assert get_audit_log(env["settings"]).read(limit=3, action="source.delete")[0]["target"] == sid


# ------------------------------------------------------------------ mappings / overrides
def test_mappings_listing(env):
    r = env["client"].get("/api/mappings?source_id=downtime_log_csv").json()
    assert r["tables"][0]["canonical_table"] == "downtime_event"
    assert any(m["canonical_column"] == "start_ts" for m in r["columns"])
    assert "downtime_event" in r["canonical"]
    assert env["client"].get("/api/mappings?status=bogus").status_code == 422


def test_mapping_override_validation_and_storage(env):
    c = env["client"]
    bad = c.post("/api/mappings/override", json={"source_id": "downtime_log_csv", "source_column": "Comment",
                                                   "canonical_table": "nope", "canonical_column": "x"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "unknown_canonical_table"
    bad = c.post("/api/mappings/override", json={"source_id": "downtime_log_csv", "source_column": "Comment",
                                                   "canonical_table": "downtime_event", "canonical_column": "nope"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "unknown_canonical_column"
    bad = c.post("/api/mappings/override", json={"source_id": "downtime_log_csv"})
    assert bad.status_code == 422
    assert c.post("/api/mappings/override", json={"source_id": "ghost", "source_column": "a", "status": "rejected"}
                  ).status_code == 404
    ok = c.post("/api/mappings/override", json={"source_id": "downtime_log_csv", "source_column": "Comment",
                                                  "canonical_table": "downtime_event", "canonical_column": "description",
                                                  "note": "checked"}, headers={"X-User": "eng1"})
    assert ok.status_code == 200 and ok.json()["rebuild_required"] is True
    ov = get_override_store(env["settings"]).load()
    assert ov.column_mappings[-1].canonical_column == "description" and ov.column_mappings[-1].by == "eng1"
    assert get_audit_log(env["settings"]).read(limit=3, action="mapping.override")[0]["actor"] == "eng1"
    t = c.post("/api/mappings/override", json={"kind": "table", "source_id": "misc_notes_csv", "status": "rejected"})
    assert t.status_code == 200 and t.json()["override"]["canonical_table"] is None


# ------------------------------------------------------------------ quality
def test_quality_issues_scores_and_filters(env):
    c = env["client"]
    r = c.get("/api/quality?limit=5").json()
    assert r["total"] >= len(r["issues"]) and len(r["issues"]) <= 5
    assert r["score_formula"] and "completeness" in r["score_formula"]
    assert all(0 <= (s["quality_score"] or 0) <= 100 for s in r["sources"])
    sev = c.get("/api/quality?severity=medium").json()
    assert sev["issues"] and all(i["severity"] == "medium" for i in sev["issues"])
    by = c.get("/api/quality?source_id=downtime_log_csv").json()
    assert by["issues"] and {i["source_id"] for i in by["issues"]} == {"downtime_log_csv"}
    assert c.get("/api/quality?severity=extreme").status_code == 422


# ------------------------------------------------------------------ entity review
def test_entity_review_confirm_and_reject(env):
    c = env["client"]
    r = c.get("/api/entities/review").json()
    item = next(i for i in r["items"] if i["alias"] == "Compressor")
    assert len(item["candidates"]) >= 1 and item["decision"] is None
    rid = item["review_id"]
    # confirming an id that does not exist in the canonical table is refused
    bad = c.post(f"/api/entities/review/{rid}", json={"action": "confirm", "canonical_id": "NOPE-1"})
    assert bad.status_code == 422
    # rejecting something that was never proposed is refused
    bad = c.post(f"/api/entities/review/{rid}", json={"action": "reject", "canonical_id": "BKU-L2-PKG01"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "not_a_candidate"
    cand = item["candidates"][0]["canonical_id"]
    ok = c.post(f"/api/entities/review/{rid}", json={"action": "confirm", "canonical_id": cand, "note": "same asset"},
                headers={"X-User": "reviewer"})
    assert ok.status_code == 200 and ok.json()["rebuild_suggested"] is True
    assert ok.json()["decision"]["status"] == "confirmed"
    e = get_audit_log(env["settings"]).read(limit=3, action="alias.confirm")[0]
    assert e["actor"] == "reviewer" and e["details"]["canonical_id"] == cand
    again = c.get("/api/entities/review").json()
    it2 = next(i for i in again["items"] if i["review_id"] == rid)
    assert it2["decision"] == [{"canonical_id": cand, "status": "confirmed"}]
    assert c.get("/api/entities/review?include_decided=false").json()["undecided"] == again["undecided"]
    assert c.post("/api/entities/review/0000000000000000", json={"action": "confirm", "canonical_id": cand}
                  ).status_code == 404


# ------------------------------------------------------------------ relationships / tables
def test_relationships(env):
    r = env["client"].get("/api/relationships").json()
    assert any(x["from_table"] == "downtime_event" and x["to_table"] == "equipment" for x in r["relationships"])
    assert r["graph"]["edges_by_rel"]["HAD_DOWNTIME"] > 0


def test_tables_and_paged_rows_with_lineage(env):
    c = env["client"]
    t = {x["name"]: x for x in c.get("/api/tables").json()["tables"]}
    assert t["downtime_event"]["rows"] >= 9 and t["downtime_event"]["duplicates"] >= 1
    r = c.get("/api/tables/downtime_event/rows?limit=3&offset=1").json()
    assert r["total"] == t["downtime_event"]["rows"] and len(r["rows"]) == 3 and r["offset"] == 1
    row = r["rows"][0]
    assert {"_record_id", "_source_file", "_source_row"} <= set(row)
    one = c.get("/api/tables/downtime_event/rows", params={"record_id": row["_record_id"]}).json()
    assert one["total"] == 1 and one["rows"][0]["_record_id"] == row["_record_id"]
    f = c.get("/api/tables/downtime_event/rows", params={"column": "equipment_id", "value": "BKU-L1-CMP01"}).json()
    assert f["total"] >= 1 and all(x["equipment_id"] == "BKU-L1-CMP01" for x in f["rows"])
    nodup = c.get("/api/tables/downtime_event/rows?include_duplicates=false").json()
    assert nodup["total"] == t["downtime_event"]["rows"] - t["downtime_event"]["duplicates"]
    o = c.get("/api/tables/downtime_event/rows?order_by=duration_min&desc=true&limit=2").json()
    assert o["rows"][0]["duration_min"] >= o["rows"][1]["duration_min"]
    raw = c.get("/api/tables?schema=raw").json()["tables"]
    rt = next(x for x in raw if x["source_id"] == "downtime_log_csv")
    rr = c.get(f"/api/tables/{rt['name']}/rows?schema=raw&limit=2").json()
    assert rr["rows"][0]["_source_row"] == 2
    # identifiers are validated, never interpolated
    assert c.get("/api/tables/downtime_event/rows?column=x%22%3B%20DROP").status_code == 400
    assert c.get("/api/tables/downtime_event/rows?order_by=1;").status_code == 400
    assert c.get("/api/tables/sources/rows").status_code == 404  # meta tables are not exposed here
    assert c.get("/api/tables/x;drop/rows").status_code in (404, 422)
    assert c.get("/api/tables/downtime_event/rows?schema=meta").status_code == 422


# ------------------------------------------------------------------ demo + build jobs (last: mutates the warehouse)
def test_demo_registration_and_build_job(env, tmp_path):
    c = env["client"]
    s = env["settings"]
    demo = tmp_path / "demo_raw"
    shutil.copytree(env["root"] / "raw", demo)
    s.demo_data_dir = demo
    r = c.post("/api/sources/demo", json={"build": False}, headers={"X-User": "ops"})
    assert r.status_code == 200 and r.json()["count"] >= 10
    assert all(x["synthetic"] for x in r.json()["registered"])
    assert "path" not in r.json()["registered"][0]
    # start a build; a second request while it runs is refused with the running job id
    r1 = c.post("/api/build", json={"as_of": "2024-03-31T00:00:00"}, headers={"X-User": "ops"})
    assert r1.status_code == 202 and r1.headers["location"].endswith(r1.json()["job_id"])
    jid = r1.json()["job_id"]
    r2 = c.post("/api/build")
    if r2.status_code == 409:
        assert r2.json()["error"]["code"] == "build_in_progress" and r2.json()["error"]["detail"]["job_id"] == jid
    job = _wait(c, jid)
    assert job["status"] == "succeeded", job
    assert job["result"]["published"] and job["result"]["version"] != env["report"].version
    st = c.get("/api/status").json()
    assert st["warehouse"]["version"] == job["result"]["version"]
    # the confirmed alias decision is applied by the rebuild: no longer pending
    items = c.get("/api/entities/review").json()["items"]
    assert not any(i["alias"] == "Compressor" for i in items)
    assert c.get("/api/jobs").json()["jobs"][0]["job_id"] in (jid, r2.json().get("job_id"))
    assert c.get("/api/jobs/job_000000000000").status_code == 404
    assert c.get("/api/jobs/../../x").status_code in (404, 422)
    acts = [e["action"] for e in get_audit_log(s).read(limit=20)]
    assert "build.requested" in acts and "source.register_demo" in acts and "warehouse.build" in acts


def test_demo_missing_directory(tmp_path):
    s = make_settings(tmp_path / "var", demo_data_dir=tmp_path / "missing")
    r = client_for(s).post("/api/sources/demo")
    assert r.status_code == 404 and r.json()["error"]["code"] == "demo_data_missing"


def test_jobs_persist_across_app_instances(env):
    jobs = list((env["settings"].data_dir / "jobs").glob("job_*.json"))
    assert jobs
    jid = json.loads(jobs[0].read_text())["job_id"]
    other = client_for(env["settings"])
    assert other.get(f"/api/jobs/{jid}").json()["job_id"] == jid
