"""Copilot ask / SSE stream / conversations / stored answers / evidence SQL re-run.

The orchestrator is replaced by a scripted fake that follows the WF2 contract, so these tests
exercise the API layer only; one smoke test runs the real orchestrator offline when available.
"""
from __future__ import annotations

import sys

import pytest

from nexus.core.audit import get_audit_log
from nexus.core.evidence import Answer

from .api_support import FakeOrchestrator, build_fixture_warehouse, client_for, parse_sse, sample_answer


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    s, files, report = build_fixture_warehouse(tmp_path_factory.mktemp("api_copilot"))
    c = client_for(s)
    state = c.app.state.nexus
    state.orchestrator_factory = lambda ctx, llm: FakeOrchestrator(ctx, llm)
    return {"settings": s, "client": c, "state": state, "report": report}


def test_ask_returns_answer_with_ids_and_stores_it(env):
    c = env["client"]
    FakeOrchestrator.calls.clear()
    r = c.post("/api/copilot/ask", json={"question": "Why did line L1 stop last week?"}, headers={"X-User": "op"})
    assert r.status_code == 200, r.text
    a = r.json()
    assert a["answer_id"].startswith("ans_") and a["conversation_id"].startswith("conv_")
    Answer.model_validate({k: v for k, v in a.items() if k not in ("answer_id", "conversation_id")})
    assert a["evidence"][1]["locators"][0]["source_file"] == "downtime_log.csv"
    call = FakeOrchestrator.calls[-1]
    assert call["conversation_id"] == a["conversation_id"] and call["mode"] == "auto"
    assert call["version"] == env["report"].version
    stored = c.get(f"/api/answers/{a['answer_id']}").json()
    assert stored["answer_markdown"] == a["answer_markdown"]
    e = get_audit_log(env["settings"]).read(limit=3, action="copilot.ask")[0]
    assert e["target"] == a["answer_id"] and e["actor"] == "op" and e["details"]["question"].startswith("Why did")
    # follow-up keeps the conversation id
    r2 = c.post("/api/copilot/ask", json={"question": "and line L2?", "conversation_id": a["conversation_id"],
                                          "mode": "offline"})
    assert r2.json()["conversation_id"] == a["conversation_id"] and FakeOrchestrator.calls[-1]["mode"] == "offline"
    env["answer_id"] = a["answer_id"]


def test_ask_validation(env):
    c = env["client"]
    assert c.post("/api/copilot/ask", json={"question": "x", "conversation_id": "../etc"}).status_code == 422
    assert c.post("/api/copilot/ask", json={"question": "x", "mode": "turbo"}).status_code == 422
    assert c.post("/api/copilot/ask", json={"question": "x" * 4001}).status_code == 422
    r = c.post("/api/copilot/ask", json={"question": "x", "mode": "llm"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "llm_unavailable"
    assert c.get("/api/answers/ans_0000000000000000").status_code == 404
    assert c.get("/api/answers/../../x").status_code in (404, 422)


def test_orchestrator_failure_is_structured_and_audited(env):
    state, c = env["state"], env["client"]
    prev = state.orchestrator_factory
    state.orchestrator_factory = lambda ctx, llm: FakeOrchestrator(ctx, llm, fail=True)
    try:
        r = c.post("/api/copilot/ask", json={"question": "boom?"})
        assert r.status_code == 500 and r.json()["error"]["code"] == "copilot_failed"
        assert "tool exploded" not in r.text  # internals are not leaked
        assert get_audit_log(env["settings"]).read(limit=2, action="copilot.error")
        s = c.post("/api/copilot/stream", json={"question": "boom?"})
        evs = parse_sse(s.text)
        assert [e for e, _ in evs][-2:] == ["error", "done"]
    finally:
        state.orchestrator_factory = prev


def test_stream_emits_events_then_final_answer(env):
    r = env["client"].post("/api/copilot/stream", json={"question": "What caused the downtime on CMP01?"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    evs = parse_sse(r.text)
    types = [t for t, _ in evs]
    assert types[0] == "status" and types[-1] == "done" and types[-2] == "answer"
    for t in ("plan", "tool_call", "tool_result", "answer_delta"):
        assert t in types
    assert types.count("answer") == 1  # the orchestrator's own answer event is replaced by the stored one
    final = evs[-2][1]
    assert final["answer_id"].startswith("ans_") and final["findings"][0]["status"] == "verified"
    assert env["client"].get(f"/api/answers/{final['answer_id']}").status_code == 200


def test_copilot_unavailable_when_orchestrator_missing(env, monkeypatch):
    state = env["state"]
    prev = state.orchestrator_factory
    state.orchestrator_factory = None
    monkeypatch.setitem(sys.modules, "nexus.agent.orchestrator", None)  # import fails
    try:
        r = env["client"].post("/api/copilot/ask", json={"question": "x"})
        assert r.status_code == 503 and r.json()["error"]["code"] == "copilot_unavailable"
    finally:
        state.orchestrator_factory = prev


def test_conversations_list_get_delete(env):
    store = env["state"].conversation_store()
    store.create("conv_test_1", title="Downtime question")
    store.append_turn("conv_test_1", {"question": "q1", "answer_markdown": "a1"})
    c = env["client"]
    ids = [x.get("id") or x.get("conversation_id") for x in c.get("/api/conversations").json()["conversations"]]
    assert "conv_test_1" in ids
    g = c.get("/api/conversations/conv_test_1").json()
    assert g["turns"][0]["question"] == "q1"
    assert c.get("/api/conversations/bad.id").status_code == 422
    assert c.get("/api/conversations/conv_missing").status_code == 404
    d = c.delete("/api/conversations/conv_test_1")
    assert d.status_code == 200 and c.get("/api/conversations/conv_test_1").status_code == 404
    assert get_audit_log(env["settings"]).read(limit=2, action="conversation.delete")[0]["target"] == "conv_test_1"


def test_evidence_sql_rerun_is_read_only_and_guarded(env):
    c, state = env["client"], env["state"]
    aid = env.get("answer_id") or c.post("/api/copilot/ask", json={"question": "q"}).json()["answer_id"]
    r = c.post("/api/evidence/sql", json={"answer_id": aid, "evidence_id": "E1"})
    assert r.status_code == 200, r.text
    body = r.json()
    run = body["runs"][0]
    assert run["status"] == "ok" and run["evidence"][0]["kind"] == "sql"
    assert body["warehouse_version"] == env["report"].version
    assert c.post("/api/evidence/sql", json={"answer_id": aid, "evidence_id": "E3"}).status_code == 422  # no SQL
    assert c.post("/api/evidence/sql", json={"answer_id": aid, "evidence_id": "E99"}).status_code == 404
    assert c.post("/api/evidence/sql", json={"answer_id": aid, "evidence_id": "1; DROP"}).status_code == 422
    # a tampered / malicious stored SQL is still rejected by the guard
    ctx = state.context()
    bad = sample_answer(ctx, "q", sql="COPY (SELECT 1) TO '/tmp/x.csv'")
    bad_id = state.answers.save(bad)
    rr = c.post("/api/evidence/sql", json={"answer_id": bad_id, "evidence_id": "E1"}).json()
    assert rr["runs"][0]["status"] == "rejected"
    bad2 = state.answers.save(sample_answer(ctx, "q", sql="SELECT * FROM read_csv('/etc/passwd')"))
    rr2 = c.post("/api/evidence/sql", json={"answer_id": bad2, "evidence_id": "E1"}).json()
    assert rr2["runs"][0]["status"] in ("rejected", "error") and "root:" not in str(rr2)


def test_real_orchestrator_offline_smoke(env):
    try:
        from nexus.agent.orchestrator import Orchestrator  # noqa: F401
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"orchestrator not importable: {e}")
    state = env["state"]
    prev = state.orchestrator_factory
    state.orchestrator_factory = None
    try:
        r = env["client"].post("/api/copilot/ask", json={"question": "Total downtime on line L1 in March 2024?",
                                                         "mode": "offline"})
        assert r.status_code == 200, r.text
        a = r.json()
        assert a["mode"] == "offline" and a["answer_id"].startswith("ans_")
        ev_ids = {e["id"] for e in a["evidence"]}
        for f in a["findings"]:
            assert set(f["evidence_ids"]) <= ev_ids
    finally:
        state.orchestrator_factory = prev
