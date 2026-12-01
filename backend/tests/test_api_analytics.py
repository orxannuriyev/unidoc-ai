"""Analytics runner, tool catalog and simulator endpoints (fake tools injected via the registry)."""
from __future__ import annotations

import pytest
from pydantic import BaseModel, Field

from nexus.core import tooling
from nexus.core.evidence import EvidenceKind, EvidenceRef, ToolResult

from .api_support import build_fixture_warehouse, client_for


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    s, files, report = build_fixture_warehouse(tmp_path_factory.mktemp("api_analytics"))
    c = client_for(s)
    return {"settings": s, "client": c, "state": c.app.state.nexus, "report": report}


class _SimParams(BaseModel):
    line: str = Field(min_length=1)
    downtime_reduction_pct: float = Field(ge=0, le=100)


def _fake_sim(ctx, p: _SimParams) -> ToolResult:
    base = 100.0
    return ToolResult(tool="scenario_simulate", summary=f"{p.line}: -{p.downtime_reduction_pct}% downtime",
                      data={"baseline": {"downtime_min": base},
                            "scenario": {"downtime_min": base * (1 - p.downtime_reduction_pct / 100)},
                            "assumptions": ["linear"], "flag": True},
                      evidence=[EvidenceRef(id="E1", kind=EvidenceKind.computation, title="sim", formula="b*(1-r)")])


@pytest.fixture()
def fake_sim(monkeypatch, env):
    env["state"].ensure_tools_loaded()
    spec = tooling.ToolSpec(name="scenario_simulate", description="fake", params=_SimParams, fn=_fake_sim,
                            category="impact")
    monkeypatch.setitem(tooling._REGISTRY, "scenario_simulate", spec)
    return spec


def test_tool_catalog(env):
    r = env["client"].get("/api/tools").json()
    names = {t["name"] for t in r["tools"]}
    assert "kpi_calculate" in names
    kpi = next(t for t in r["tools"] if t["name"] == "kpi_calculate")
    assert kpi["api"] == "analytics" and "metric" in kpi["parameters"]["properties"]
    assert set(r["analytics_runnable"]) >= {"kpi_calculate", "anomaly_detect", "root_cause_analysis"}
    assert all(t["read_only"] for t in r["tools"])


def test_kpi_via_analytics_runner_matches_engine(env):
    c = env["client"]
    r = c.post("/api/analytics/kpi_calculate", json={"metric": "downtime", "group_by": ["line"],
                                                      "time_expression": "last 30 days"})
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["status"] == "ok" and res["warehouse_version"] == env["report"].version
    assert res["evidence"][0]["kind"] == "computation" and res["evidence"][0]["formula"]
    assert res["evidence"][1]["locators"][0]["source_file"]
    assert {b["line_id"] for b in res["data"]["breakdown"]} == {"L1", "L2"}
    bad = c.post("/api/analytics/kpi_calculate", json={"metric": "oee", "group_by": ["planet"]})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_params"
    unknown_metric = c.post("/api/analytics/kpi_calculate", json={"metric": "happiness"}).json()
    assert unknown_metric["status"] == "error"


def test_kpi_fallback_when_registry_lacks_tool(env, monkeypatch):
    env["state"].ensure_tools_loaded()
    monkeypatch.delitem(tooling._REGISTRY, "kpi_calculate", raising=False)
    r = env["client"].post("/api/analytics/kpi_calculate", json={"metric": "unplanned_downtime"})
    assert r.status_code == 200 and r.json()["tool"] == "kpi_calculate" and r.json()["status"] == "ok"


def test_runner_allowlist_and_unavailable_tools(env, monkeypatch):
    c = env["client"]
    for name in ("sql_query", "text_to_sql", "source_records", "graph_path", "chart_build"):
        r = c.post(f"/api/analytics/{name}", json={})
        assert r.status_code == 404 and r.json()["error"]["code"] == "unknown_tool", name
    assert c.post("/api/analytics/Bad-Name", json={}).status_code == 422
    env["state"].ensure_tools_loaded()
    monkeypatch.delitem(tooling._REGISTRY, "failure_risk", raising=False)
    r = c.post("/api/analytics/failure_risk", json={})
    assert r.status_code == 503 and r.json()["error"]["code"] == "tool_unavailable"
    assert c.post("/api/analytics/kpi_calculate", content=b"[1,2]",
                  headers={"Content-Type": "application/json"}).status_code == 422


def test_registered_analytics_tool_runs(env):
    """Every allow-listed tool that a colleague registered runs through the generic runner."""
    env["state"].ensure_tools_loaded()
    c = env["client"]
    ran = 0
    for name in ("anomaly_detect", "statistics_summary"):
        spec = tooling.registry().get(name)
        if spec is None:
            continue
        try:
            spec.params.model_validate({})
        except Exception:  # noqa: BLE001 - tool needs parameters we cannot guess generically
            continue
        r = c.post(f"/api/analytics/{name}", json={})
        assert r.status_code == 200 and r.json()["tool"] == name and r.json()["status"] in (
            "ok", "insufficient", "error", "rejected")
        ran += 1
    if not ran:
        pytest.skip("no parameter-free analytics tool registered yet")


def test_simulate_and_compare(env, fake_sim):
    c = env["client"]
    r = c.post("/api/simulate", json={"line": "L1", "downtime_reduction_pct": 20})
    assert r.status_code == 200 and r.json()["data"]["scenario"]["downtime_min"] == 80.0
    bad = c.post("/api/simulate", json={"line": "L1", "downtime_reduction_pct": 500})
    assert bad.status_code == 422
    cmp_ = c.post("/api/simulate/compare", json={"scenarios": [
        {"label": "A", "params": {"line": "L1", "downtime_reduction_pct": 10}},
        {"label": "B", "params": {"line": "L1", "downtime_reduction_pct": 50}}]})
    assert cmp_.status_code == 200, cmp_.text
    body = cmp_.json()
    rows = {r["metric"]: r for r in body["comparison"]["rows"]}
    assert rows["scenario.downtime_min"]["A"] == 90.0 and rows["scenario.downtime_min"]["B"] == 50.0
    assert "flag" not in rows  # booleans are not treated as numbers
    assert body["comparison"]["columns"] == ["metric", "A", "B"]
    assert c.post("/api/simulate/compare", json={"scenarios": []}).status_code == 422
    assert c.post("/api/simulate/compare", json={"scenarios": [{"params": {}}] * 7}).status_code == 422
