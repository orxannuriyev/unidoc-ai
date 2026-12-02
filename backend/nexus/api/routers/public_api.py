"""Public integration API (``/api/v1``) for other systems: ERP, MES, BI tools, portals, chat bots.

* Authentication: ``Authorization: Bearer <key>`` or ``X-API-Key: <key>``. Keys are created in Data → API, shown
  once, stored only as a SHA-256 hash (``<data_dir>/api_keys.json``) and can be revoked at any time.
* Read-only: callers can ask questions and read answers; they cannot upload, delete or change anything.
* Every call is audited with the key's name; a simple per-key rate limit protects the server and AI credits.

Key management (``/api/integration/keys``) is for the UI of this installation, not for API callers.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from nexus.core.audit import audit_event

from ..deps import AppState, get_actor, get_state
from ..errors import ApiError, not_found

router = APIRouter(tags=["integration"])
_LOCK = threading.Lock()
RATE_PER_MIN = 30
_HITS: dict[str, deque[float]] = {}


def _path(state: AppState) -> Path:
    return Path(state.settings.data_dir) / "api_keys.json"


def _load(state: AppState) -> list[dict[str, Any]]:
    p = _path(state)
    if not p.is_file():
        return []
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []


def _save(state: AppState, keys: list[dict[str, Any]]) -> None:
    p = _path(state)
    p.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(keys, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _public(k: dict[str, Any]) -> dict[str, Any]:
    return {x: k.get(x) for x in ("id", "name", "prefix", "created_at", "created_by", "last_used", "uses", "revoked_at", "allow_ai")}


def require_key(request: Request, state: AppState = Depends(get_state)) -> dict[str, Any]:
    raw = request.headers.get("x-api-key") or ""
    auth = request.headers.get("authorization") or ""
    if not raw and auth.lower().startswith("bearer "):
        raw = auth[7:].strip()
    if not raw:
        raise ApiError(401, "api_key_missing", "send the key as 'Authorization: Bearer <key>' or 'X-API-Key: <key>'")
    h = _hash(raw)
    keys = _load(state)
    k = next((x for x in keys if x.get("hash") == h), None)
    if k is None or k.get("revoked_at"):
        raise ApiError(401, "api_key_invalid", "unknown or revoked API key")
    now = time.time()
    with _LOCK:
        q = _HITS.setdefault(k["id"], deque())
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= RATE_PER_MIN:
            raise ApiError(429, "rate_limited", f"more than {RATE_PER_MIN} requests per minute for this key")
        q.append(now)
    k["last_used"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    k["uses"] = int(k.get("uses") or 0) + 1
    _save(state, keys)
    return k


# ------------------------------------------------------------------------------------------ key management (UI)
class KeyRequest(BaseModel):
    name: str = Field(min_length=2, max_length=60, description="who / which system uses the key, e.g. 'SAP portal'")
    allow_ai: bool = Field(default=False, description="may the key use AI mode (spends LLM credits)")


@router.get("/integration/keys")
def list_keys(state: AppState = Depends(get_state)) -> dict[str, Any]:
    return {"keys": [_public(k) for k in _load(state)], "rate_limit_per_minute": RATE_PER_MIN}


@router.post("/integration/keys")
def create_key(req: KeyRequest, state: AppState = Depends(get_state), actor: str = Depends(get_actor)) -> dict[str, Any]:
    key = "udai_" + secrets.token_urlsafe(32)
    k = {"id": f"key_{secrets.token_hex(5)}", "name": req.name.strip(), "prefix": key[:10] + "…", "hash": _hash(key),
         "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "created_by": actor,
         "last_used": None, "uses": 0, "revoked_at": None, "allow_ai": req.allow_ai}
    keys = _load(state)
    keys.append(k)
    _save(state, keys)
    audit_event("api_key.create", actor=actor, target=k["id"], settings=state.settings, details={"name": k["name"], "allow_ai": req.allow_ai})
    return {**_public(k), "key": key, "note": "shown once — store it now"}


@router.post("/integration/keys/{kid}/revoke")
def revoke_key(kid: str, state: AppState = Depends(get_state), actor: str = Depends(get_actor)) -> dict[str, Any]:
    keys = _load(state)
    k = next((x for x in keys if x.get("id") == kid), None)
    if k is None:
        raise not_found("api_key", kid)
    k["revoked_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    _save(state, keys)
    audit_event("api_key.revoke", actor=actor, target=kid, settings=state.settings)
    return _public(k)


# ------------------------------------------------------------------------------------------ public v1
class V1AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    mode: Literal["standard", "ai"] = Field(default="standard", description="standard: deterministic, no AI cost")


def _compact(doc: dict[str, Any], base: str) -> dict[str, Any]:
    """A stable, integration-friendly view of an answer (full detail stays available at answer_url)."""
    ev = {e.get("id"): e for e in doc.get("evidence") or []}
    headline = next((l for l in (doc.get("answer_markdown") or "").splitlines() if l.strip()), "")
    import re
    headline = re.sub(r"\[E\d+\]", "", headline.replace("**", "")).strip()
    return {
        "answer_id": doc.get("answer_id"),
        "question": doc.get("question"),
        "answered": not doc.get("abstained"),
        "headline": headline,
        "answer_markdown": doc.get("answer_markdown"),
        "findings": [{"text": f.get("claim"), "status": f.get("status"),
                      "sources": [{"evidence_id": i, "kind": (ev.get(i) or {}).get("kind"), "title": (ev.get(i) or {}).get("title")}
                                  for i in f.get("evidence_ids") or []]}
                     for f in doc.get("findings") or []],
        "methodology": doc.get("methodology") or [],
        "filters": [{"kind": f.get("kind"), "label": f.get("label"), "detail": f.get("detail")} for f in doc.get("filters") or []],
        "verification": {k: (doc.get("verification") or {}).get(k) for k in ("supported", "claims_total", "numbers_matched", "numbers_checked")},
        "data_version": doc.get("warehouse_version"),
        "mode": doc.get("mode"),
        "answer_url": f"{base}/investigations/{doc.get('answer_id')}" if base else None,
    }


@router.get("/v1/health")
def v1_health(state: AppState = Depends(get_state), key: dict[str, Any] = Depends(require_key)) -> dict[str, Any]:
    try:
        version = getattr(state.context(), "version", None)
    except Exception:  # noqa: BLE001 — no data built yet: the API itself is still reachable
        version = None
    return {"ok": True, "key": key["name"], "data_ready": version is not None, "data_version": version}


@router.post("/v1/ask")
def v1_ask(req: V1AskRequest, request: Request, state: AppState = Depends(get_state),
           key: dict[str, Any] = Depends(require_key)) -> dict[str, Any]:
    mode = "llm" if req.mode == "ai" else "offline"
    if mode == "llm" and not key.get("allow_ai"):
        raise ApiError(403, "ai_not_allowed", "this key may only use mode 'standard'")
    if mode == "llm" and state.llm() is None:
        raise ApiError(409, "llm_unavailable", "AI mode is not configured on this server")
    ctx = state.context()
    orch = state.make_orchestrator(ctx)
    conv = f"conv_api_{secrets.token_hex(6)}"
    t0 = time.perf_counter()
    ans = orch.ask(req.question, conversation_id=conv, mode=mode)
    actor = f"api:{key['name']}"
    aid = state.answers.save(ans, conversation_id=conv, actor=actor)
    audit_event("api.ask", actor=actor, target=aid, settings=state.settings,
                details={"question": req.question[:300], "mode": mode, "ms": round((time.perf_counter() - t0) * 1000)})
    origin = request.headers.get("x-forwarded-host") or ""
    base = f"https://{origin}" if origin else ""
    return _compact({"answer_id": aid, **ans.model_dump(mode="json")}, base)


@router.get("/v1/answers/{answer_id}")
def v1_answer(answer_id: str, state: AppState = Depends(get_state), key: dict[str, Any] = Depends(require_key)) -> dict[str, Any]:
    doc = state.answers.get(answer_id)
    if not doc:
        raise not_found("answer", answer_id)
    return _compact({"answer_id": answer_id, **doc}, "")
