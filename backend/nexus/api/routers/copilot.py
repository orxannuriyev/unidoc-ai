"""AI Industrial Copilot: ask (JSON), stream (Server-Sent Events) and conversation memory.

The orchestrator (``nexus.agent.orchestrator.Orchestrator``) does the investigation; this router
pins a warehouse version, assigns the conversation id, stores the final Answer under an
``answer_id`` (used by reports and SQL re-runs) and writes an audit entry per question.
"""
from __future__ import annotations

import json
import logging
import queue
import secrets
import threading
import time
from typing import Any, Iterator

from fastapi import Request, Query, APIRouter, Depends, Path
from fastapi.responses import StreamingResponse

from nexus.core.audit import audit_event
from nexus.core.evidence import Answer

from ..deps import CONV_ID, AppState, get_actor, get_state, to_jsonable
from ..errors import ApiError, not_found
from ..schemas import AskRequest

router = APIRouter(tags=["copilot"])
log = logging.getLogger("nexus.api.copilot")
HEARTBEAT_S = 15.0
STREAM_TIMEOUT_S = 600.0


def _prepare(state: AppState, req: AskRequest) -> tuple[Any, Any, str]:
    ctx = state.context()
    if req.mode == "llm" and state.llm() is None:
        raise ApiError(409, "llm_unavailable", "LLM mode requested but no LLM provider is configured "
                       "(set OPENAI_API_KEY); use mode 'auto' or 'offline'", detail=state.llm_status())
    orch = state.make_orchestrator(ctx)
    conv = req.conversation_id or f"conv_{secrets.token_hex(8)}"
    return ctx, orch, conv


def _finish(state: AppState, req: AskRequest, answer: Any, conv: str, actor: str, ms: float) -> dict[str, Any]:
    ans = answer if isinstance(answer, Answer) else Answer.model_validate(to_jsonable(answer))
    aid = state.answers.save(ans, conversation_id=conv, actor=actor)
    audit_event("copilot.ask", actor=actor, target=aid, settings=state.settings, details={
        "question": req.question[:500], "conversation_id": conv, "mode_requested": req.mode, "mode": ans.mode,
        "abstained": ans.abstained, "evidence": len(ans.evidence), "findings": len(ans.findings),
        "warehouse_version": ans.warehouse_version, "duration_ms": round(ms, 1)})
    return {"answer_id": aid, "conversation_id": conv, **ans.model_dump(mode="json")}



# ---- public demo: AI mode with a budget (daily cap + per-visitor rate); over the limit -> Standard mode
import os as _os
import time as _time
from collections import deque as _deque

_AI_DAY: dict[str, int] = {}
_AI_IP: dict[str, _deque] = {}


def _public_mode(request: Request, req: Any) -> Any:
    if not (request.scope.get("state") or {}).get("public_demo"):
        return req
    daily = int(_os.environ.get("NEXUS_PUBLIC_AI_DAILY", "0") or 0)
    if req.mode == "offline" or daily <= 0:
        return req.model_copy(update={"mode": "offline"})
    day = _time.strftime("%Y-%m-%d")
    ip = (request.headers.get("x-forwarded-for") or "?").split(",")[0].strip()
    q = _AI_IP.setdefault(ip, _deque())
    now = _time.time()
    while q and now - q[0] > 60:
        q.popleft()
    if _AI_DAY.get(day, 0) >= daily or len(q) >= 4:
        return req.model_copy(update={"mode": "offline"})
    _AI_DAY[day] = _AI_DAY.get(day, 0) + 1
    q.append(now)
    return req

@router.post("/copilot/ask")
def ask(req: AskRequest, request: Request, state: AppState = Depends(get_state), actor: str = Depends(get_actor)) -> dict[str, Any]:
    """Run one investigation and return the evidence-backed Answer (plus ``answer_id`` / ``conversation_id``)."""
    req = _public_mode(request, req)       # public visitors: AI within a daily budget, else Standard
    ctx, orch, conv = _prepare(state, req)
    t0 = time.perf_counter()
    try:
        answer = orch.ask(req.question, conversation_id=conv, mode=req.mode,
                          overrides=req.overrides.model_dump() if req.overrides else None)
    except ApiError:
        raise
    except Exception as e:  # noqa: BLE001
        log.exception("copilot failed")
        audit_event("copilot.error", actor=actor, target=conv, settings=state.settings,
                    details={"question": req.question[:500], "error": f"{type(e).__name__}: {e}"[:500]})
        raise ApiError(500, "copilot_failed", "the investigation failed", detail={"type": type(e).__name__}) from e
    return _finish(state, req, answer, conv, actor, (time.perf_counter() - t0) * 1000)


def _sse(event: str, data: Any, eid: int | None = None) -> str:
    payload = json.dumps(to_jsonable(data), ensure_ascii=False, default=str)
    head = f"id: {eid}\n" if eid is not None else ""
    return f"{head}event: {event}\ndata: {payload}\n\n"


@router.post("/copilot/stream")
def stream(req: AskRequest, request: Request, state: AppState = Depends(get_state), actor: str = Depends(get_actor)) -> StreamingResponse:
    """Server-Sent Events: orchestrator events (status, understanding, plan, tool_call, tool_result, evidence,
    finding, answer_delta, error) followed by one final ``answer`` event and a ``done`` event."""
    req = _public_mode(request, req)
    ctx, orch, conv = _prepare(state, req)
    q: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=10_000)
    cancelled = threading.Event()

    def on_event(ev: dict[str, Any]) -> None:
        if cancelled.is_set():
            return
        try:
            q.put_nowait(("event", ev))
        except queue.Full:  # a client that stopped reading must not block the investigation
            pass

    def worker() -> None:
        t0 = time.perf_counter()
        try:
            answer = orch.ask(req.question, conversation_id=conv, mode=req.mode, on_event=on_event,
                              overrides=req.overrides.model_dump() if req.overrides else None)
            q.put(("answer", _finish(state, req, answer, conv, actor, (time.perf_counter() - t0) * 1000)))
        except Exception as e:  # noqa: BLE001
            log.exception("copilot stream failed")
            audit_event("copilot.error", actor=actor, target=conv, settings=state.settings,
                        details={"question": req.question[:500], "error": f"{type(e).__name__}: {e}"[:500]})
            q.put(("error", {"type": "error", "code": "copilot_failed", "message": "the investigation failed",
                             "detail": {"type": type(e).__name__}}))
        finally:
            q.put(("end", None))

    threading.Thread(target=worker, name=f"copilot-{conv}", daemon=True).start()

    def gen() -> Iterator[str]:
        n = 0
        deadline = time.monotonic() + STREAM_TIMEOUT_S
        yield "retry: 5000\n\n"
        yield _sse("status", {"type": "status", "stage": "started", "conversation_id": conv,
                              "warehouse_version": ctx.version}, n)
        try:
            while True:
                if time.monotonic() > deadline:
                    yield _sse("error", {"type": "error", "code": "timeout", "message": "stream timed out"})
                    break
                try:
                    kind, payload = q.get(timeout=HEARTBEAT_S)
                except queue.Empty:
                    yield ": keep-alive\n\n"
                    continue
                n += 1
                if kind == "end":
                    yield _sse("done", {"type": "done", "conversation_id": conv}, n)
                    break
                if kind == "event":
                    et = str((payload or {}).get("type") or "status") if isinstance(payload, dict) else "status"
                    if et == "answer":  # replaced by the stored answer below (carries answer_id)
                        continue
                    yield _sse(et, payload, n)
                elif kind == "answer":
                    yield _sse("answer", {"type": "answer", **payload}, n)
                else:
                    yield _sse("error", payload, n)
        finally:
            cancelled.set()

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"})


# ============================================================================ conversations
def _dump(x: Any) -> Any:
    return to_jsonable(x)


@router.get("/conversations")
def list_conversations(state: AppState = Depends(get_state)) -> dict[str, Any]:
    store = state.conversation_store()
    return {"conversations": _dump(store.list())}


@router.get("/conversations/{conversation_id}")
def get_conversation(conversation_id: str = Path(pattern=CONV_ID.pattern),
                     state: AppState = Depends(get_state)) -> Any:
    conv = state.conversation_store().get(conversation_id)
    if conv is None:
        raise not_found("conversation", conversation_id)
    return _dump(conv)


@router.delete("/conversations/{conversation_id}")
def delete_conversation(conversation_id: str = Path(pattern=CONV_ID.pattern), state: AppState = Depends(get_state),
                        actor: str = Depends(get_actor)) -> dict[str, Any]:
    ok = state.conversation_store().delete(conversation_id)
    if not ok:
        raise not_found("conversation", conversation_id)
    audit_event("conversation.delete", actor=actor, target=conversation_id, settings=state.settings)
    return {"deleted": True, "conversation_id": conversation_id}


@router.get("/answers")
def list_answers(limit: int = Query(100, ge=1, le=500), state: AppState = Depends(get_state)) -> Any:
    """Saved investigations (stored copilot answers), newest first — summaries only, each with its data freshness."""
    from ..living import freshness

    rows = state.answers.list(limit)
    for r in rows:
        doc = state.answers.get(str(r.get("answer_id")))
        if doc is not None:
            f = freshness(state.warehouse, doc)
            r["freshness"] = {"status": f["status"], "changed": len(f["changed"]), "added": len(f["added"]),
                              "current_version": f["current_version"]}
    return {"answers": rows}


@router.get("/answers/{answer_id}/freshness")
def answer_freshness(answer_id: str = Path(pattern=r"^ans_[0-9a-f]{16}$"), state: AppState = Depends(get_state)) -> Any:
    """Has the data this answer was built on changed since? (per-source fingerprints, not timestamps)"""
    from ..living import freshness

    doc = state.answers.get(answer_id)
    if doc is None:
        raise not_found("answer", answer_id)
    return freshness(state.warehouse, doc)


@router.post("/answers/{answer_id}/revalidate")
def revalidate_answer(answer_id: str = Path(pattern=r"^ans_[0-9a-f]{16}$"), mode: str = Query("offline", pattern="^(offline|llm|auto)$"),
                      state: AppState = Depends(get_state), actor: str = Depends(get_actor)) -> Any:
    """Re-run the same question on the CURRENT data, save the new answer and compare statements before / after."""
    from ..living import compare, freshness

    doc = state.answers.get(answer_id)
    if doc is None:
        raise not_found("answer", answer_id)
    old = doc["answer"]
    req = AskRequest(question=str(old.get("question") or ""), mode=mode)  # type: ignore[arg-type]
    _ctx, orch, _conv = _prepare(state, req)
    t0 = time.perf_counter()
    new = orch.ask(req.question, conversation_id=None, mode=req.mode)
    saved = _finish(state, req, new, f"conv_{secrets.token_hex(8)}", actor, (time.perf_counter() - t0) * 1000)
    audit_event("answer.revalidate", actor=actor, target=answer_id, settings=state.settings,
                details={"new_answer_id": saved["answer_id"], "from_version": old.get("warehouse_version"),
                         "to_version": saved.get("warehouse_version")})
    return {"answer_id": answer_id, "new_answer_id": saved["answer_id"], "freshness": freshness(state.warehouse, doc),
            "comparison": compare(old, saved)}


@router.get("/answers/{answer_id}")
def get_answer(answer_id: str = Path(pattern=r"^ans_[0-9a-f]{16}$"), state: AppState = Depends(get_state)) -> Any:
    """A stored copilot answer (for deep links, the investigation workspace and reports)."""
    doc = state.answers.get(answer_id)
    if doc is None:
        raise not_found("answer", answer_id)
    return {"answer_id": doc["answer_id"], "conversation_id": doc.get("conversation_id"), **doc["answer"]}
