"""API basics: health/status, error envelope, request ids, CORS, body limits, empty-warehouse behaviour."""
from __future__ import annotations

import json

import pytest

from .api_support import build_fixture_warehouse, client_for, make_settings


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    s, files, report = build_fixture_warehouse(tmp_path_factory.mktemp("api_core"))
    return {"settings": s, "client": client_for(s), "report": report}


@pytest.fixture()
def empty(tmp_path):
    s = make_settings(tmp_path / "var")
    return client_for(s)


def test_health(env):
    r = env["client"].get("/api/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"


def test_status_reports_version_counts_llm_and_synthetic(env):
    st = env["client"].get("/api/status").json()
    wh = st["warehouse"]
    assert wh["ready"] and wh["version"] == env["report"].version
    assert wh["as_of"].startswith("2024-03-31")
    assert wh["counts"]["downtime_event"] == env["report"].canonical_counts["downtime_event"]
    assert wh["pending_aliases"] >= 1 and wh["documents"] >= 2
    assert st["synthetic"] is True and "downtime_log_csv" in st["synthetic_sources"]
    assert st["llm"]["available"] is False and st["llm"]["default_mode"] == "offline"
    assert st["graph"]["loaded"] and st["graph"]["nodes"] > 0
    assert st["data_dir"] is None  # server paths never leak


def test_status_and_endpoints_without_warehouse(empty):
    st = empty.get("/api/status").json()
    assert st["warehouse"]["ready"] is False and st["warehouse"]["version"] is None
    for url in ("/api/overview", "/api/quality", "/api/entities/review", "/api/graph/overview", "/api/tables"):
        r = empty.get(url)
        assert r.status_code == 409, url
        assert r.json()["error"]["code"] == "no_warehouse"
    r = empty.post("/api/build")
    assert r.status_code == 409 and r.json()["error"]["code"] == "no_sources"


def test_error_envelope_and_request_id(env):
    c = env["client"]
    r = c.get("/api/nope", headers={"X-Request-ID": "abcdef1234567890"})
    assert r.status_code == 404
    body = r.json()
    assert set(body["error"]) == {"code", "message", "detail", "request_id"}
    assert body["error"]["code"] == "not_found"
    assert r.headers["x-request-id"] == "abcdef1234567890" == body["error"]["request_id"]
    # invalid incoming ids are replaced by a fresh one
    r = c.get("/api/health", headers={"X-Request-ID": "bad id\n"})
    assert r.headers["x-request-id"] != "bad id\n" and len(r.headers["x-request-id"]) == 16


def test_validation_errors_are_structured(env):
    r = env["client"].post("/api/copilot/ask", json={"question": ""})
    assert r.status_code == 422
    e = r.json()["error"]
    assert e["code"] == "invalid_request" and e["detail"][0]["loc"][-1] == "question"
    r = env["client"].post("/api/copilot/ask", json={"question": "x", "unexpected": 1})
    assert r.status_code == 422


def test_cors_preflight_allows_frontend_origin_only(env):
    c = env["client"]
    r = c.options("/api/status", headers={"Origin": "http://localhost:3000", "Access-Control-Request-Method": "GET"})
    assert r.status_code == 200 and r.headers["access-control-allow-origin"] == "http://localhost:3000"
    r = c.options("/api/status", headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "GET"})
    assert r.headers.get("access-control-allow-origin") is None


def test_json_body_limit_with_content_length(env):
    big = {"question": "x" * 10, "pad": "y" * (3 * 1024 * 1024)}
    r = env["client"].post("/api/copilot/ask", content=json.dumps(big), headers={"Content-Type": "application/json"})
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "payload_too_large"


def test_json_body_limit_when_streamed_without_length(env):
    def gen():
        for _ in range(40):
            yield b"a" * (100 * 1024)

    r = env["client"].post("/api/analytics/kpi_calculate", content=gen(), headers={"Content-Type": "application/json"})
    assert r.status_code == 413
    assert r.json()["error"]["code"] == "payload_too_large"


def test_version_parameter_is_validated(env):
    c = env["client"]
    assert c.get("/api/tables?version=../../etc").status_code == 400
    assert c.get("/api/tables?version=v999").status_code == 404
    assert c.get(f"/api/tables?version={env['report'].version}").status_code == 200


def test_audit_endpoint_verifies_chain(env):
    r = env["client"].get("/api/audit?limit=5").json()
    assert r["chain_ok"] is True and r["entries"]
    assert any(e["action"] == "warehouse.build" for e in r["entries"])


def test_eval_results_empty_or_listed(env):
    r = env["client"].get("/api/eval/results")
    assert r.status_code == 200 and isinstance(r.json()["results"], list)


def test_openapi_lists_all_route_groups(env):
    paths = env["client"].get("/api/openapi.json").json()["paths"]
    for p in ("/api/health", "/api/status", "/api/sources", "/api/sources/upload", "/api/build", "/api/jobs/{job_id}",
              "/api/mappings/override", "/api/quality", "/api/entities/review/{review_id}", "/api/tables/{name}/rows",
              "/api/overview", "/api/copilot/ask", "/api/copilot/stream", "/api/conversations/{conversation_id}",
              "/api/graph/search", "/api/graph/neighborhood", "/api/graph/path", "/api/graph/dependencies",
              "/api/graph/propagation", "/api/graph/timeline", "/api/graph/overview", "/api/evidence/records",
              "/api/evidence/document/{doc_id}/page/{n}", "/api/evidence/document/{doc_id}/file", "/api/evidence/sql",
              "/api/analytics/{tool_name}", "/api/tools", "/api/simulate", "/api/simulate/compare", "/api/reports",
              "/api/eval/results"):
        assert p in paths, p


def test_cors_headers_on_errors_and_limits(env):
    c = env["client"]
    h = {"Origin": "http://localhost:3000"}
    r = c.get("/api/nope", headers=h)
    assert r.headers["access-control-allow-origin"] == "http://localhost:3000"
    big = c.post("/api/copilot/ask", content=b"x" * (3 * 1024 * 1024), headers={**h, "Content-Type": "application/json"})
    assert big.status_code == 413 and big.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert "x-request-id" in {k.lower() for k in r.headers}
