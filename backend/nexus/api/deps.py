"""Application state and FastAPI dependencies.

``AppState`` is created once per app (``create_app(settings)``) and holds:

* settings, the warehouse manager and **one AppContext per published version** — each
  context is pinned to its version for its lifetime, so a rebuild that publishes while a
  copilot investigation runs never mixes data of two versions;
* the background job manager (builds), the answer store (copilot answers by id, needed by
  reports and SQL re-runs), a small result cache keyed by version (immutable data);
* lazily resolved colleague modules (LLM factory, orchestrator, conversation memory, tool
  registrations). Every one of them is imported defensively: a missing or broken module
  degrades the affected endpoints to HTTP 503 with a clear error code instead of breaking
  the whole API.
"""
from __future__ import annotations

import importlib
import json
from datetime import datetime, timezone
import logging
import os
import pkgutil
import re
import secrets
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable

from fastapi import Depends, Request

from nexus.core.config import Settings, provider_api_key
from nexus.core.context import AppContext
from nexus.storage.warehouse import WarehouseError, WarehouseManager, parse_version

from .errors import ApiError, no_warehouse
from .jobs import JobManager

log = logging.getLogger("nexus.api")

SAFE_ID = re.compile(r"^[A-Za-z0-9_.:\-]{1,128}$")
CONV_ID = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
ANSWER_ID = re.compile(r"^ans_[0-9a-f]{16}$")
ACTOR_RE = re.compile(r"[^A-Za-z0-9_.@\-]")

# Investigation tools runnable directly through the API (forecasting / simulation / maintenance optimisation were
# removed from the product scope; anomaly detection stays an internal tool of the AI investigation).
ANALYTICS_TOOLS: tuple[str, ...] = ("kpi_calculate", "root_cause_analysis", "business_impact")


class _Unset:
    pass


_UNSET = _Unset()


# ============================================================================ answer store
class AnswerStore:
    """Copilot answers persisted as JSON (``<data_dir>/answers/<answer_id>.json``)."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def save(self, answer: Any, *, conversation_id: str | None = None, actor: str = "anonymous") -> str:
        aid = f"ans_{secrets.token_hex(8)}"
        body = answer.model_dump(mode="json") if hasattr(answer, "model_dump") else dict(answer)
        doc = {"answer_id": aid, "conversation_id": conversation_id, "actor": actor, "answer": body}
        tmp = self.root / f".{aid}.tmp"
        tmp.write_text(json.dumps(doc, ensure_ascii=False, default=str), encoding="utf-8")
        os.replace(tmp, self.root / f"{aid}.json")
        summary = self._summary(doc)
        summary["saved_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with (self.root / "_index.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(summary, ensure_ascii=False, default=str) + "\n")
        return aid

    @staticmethod
    def _summary(doc: dict[str, Any]) -> dict[str, Any]:
        a = doc.get("answer") or {}
        ver = a.get("verification") or {}
        return {
            "answer_id": doc.get("answer_id"), "conversation_id": doc.get("conversation_id"),
            "question": a.get("question"), "intent": a.get("intent"), "mode": a.get("mode"),
            "abstained": a.get("abstained"), "warehouse_version": a.get("warehouse_version"),
            "evidence_count": len(a.get("evidence") or []), "findings_count": len(a.get("findings") or []),
            "claims_supported": ver.get("supported"), "claims_total": ver.get("claims_total"),
        }

    def list(self, limit: int = 100) -> list[dict[str, Any]]:
        """Newest first. Uses the append-only index; answers saved before the index existed are scanned."""
        idx = self.root / "_index.jsonl"
        rows: list[dict[str, Any]] = []
        if idx.is_file():
            for line in idx.read_text(encoding="utf-8").splitlines():
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        known = {r.get("answer_id") for r in rows}
        for p in sorted(self.root.glob("ans_*.json"), key=lambda x: x.stat().st_mtime):
            if p.stem in known:
                continue
            doc = self.get(p.stem)
            if doc:
                r = self._summary(doc)
                r["saved_at"] = datetime.fromtimestamp(p.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")
                rows.append(r)
        rows = [r for r in rows if (self.root / f"{r.get('answer_id')}.json").is_file()]
        rows.sort(key=lambda r: str(r.get("saved_at") or ""), reverse=True)
        return rows[: max(1, min(limit, 500))]

    def get(self, answer_id: str) -> dict[str, Any] | None:
        if not ANSWER_ID.match(answer_id or ""):
            return None
        p = self.root / f"{answer_id}.json"
        if not p.is_file():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None


# ============================================================================ result cache
class ResultCache:
    """Tiny thread-safe LRU for results of immutable warehouse versions (key includes the version).

    Concurrent requests for the same key wait for the one computation in flight instead of
    computing it again (e.g. the post-build warm-up and the first page load).
    """

    def __init__(self, maxsize: int = 64):
        self.maxsize = maxsize
        self._d: OrderedDict[Any, Any] = OrderedDict()
        self._lock = threading.Lock()
        self._inflight: dict[Any, threading.Lock] = {}

    def get_or_compute(self, key: Any, fn: Callable[[], Any]) -> Any:
        with self._lock:
            if key in self._d:
                self._d.move_to_end(key)
                return self._d[key]
            klock = self._inflight.setdefault(key, threading.Lock())
        with klock:
            with self._lock:
                if key in self._d:
                    return self._d[key]
            try:
                val = fn()
            finally:
                with self._lock:
                    self._inflight.pop(key, None)
            with self._lock:
                self._d[key] = val
                while len(self._d) > self.maxsize:
                    self._d.popitem(last=False)
            return val

    def clear(self) -> None:
        with self._lock:
            self._d.clear()


# ============================================================================ app state
class AppState:
    def __init__(self, settings: Settings):
        self.settings = settings
        for p in (settings.data_dir, settings.warehouse_dir, settings.uploads_dir, settings.index_dir):
            Path(p).mkdir(parents=True, exist_ok=True)
        self.warehouse = WarehouseManager(settings.warehouse_dir)
        self.jobs = JobManager(Path(settings.data_dir) / "jobs")
        self.answers = AnswerStore(Path(settings.data_dir) / "answers")
        self.cache = ResultCache()
        self._contexts: OrderedDict[str, AppContext] = OrderedDict()
        self._ctx_lock = threading.Lock()
        self._llm: Any = _UNSET
        self._llm_error: str | None = None
        self._tools_loaded = False
        self.tool_load_errors: dict[str, str] = {}
        self._tools_lock = threading.Lock()
        #: overridable factories (tests inject fakes here)
        self.orchestrator_factory: Callable[[AppContext, Any], Any] | None = None
        self.conversation_store_factory: Callable[[Settings], Any] | None = None
        self.llm_factory: Callable[[Settings], Any] | None = None

    # ------------------------------------------------------------------ contexts
    def current_version(self) -> str | None:
        return self.warehouse.current_version()

    def context(self, version: str | None = None, *, required: bool = True) -> AppContext | None:
        """Context pinned to ``version`` (default: CURRENT). Contexts are cached per version."""
        if version is not None:
            try:
                parse_version(version)
            except WarehouseError as e:
                raise ApiError(400, "invalid_version", str(e)) from e
            if version not in self.warehouse.list_versions():
                raise ApiError(404, "unknown_version", f"warehouse version {version!r} does not exist")
        v = version or self.warehouse.current_version()
        if v is None:
            if required:
                raise no_warehouse()
            return None
        with self._ctx_lock:
            ctx = self._contexts.get(v)
            if ctx is None:
                ctx = AppContext(self.settings, version=v)
                self._contexts[v] = ctx
                while len(self._contexts) > 3:
                    self._contexts.popitem(last=False)
            else:
                self._contexts.move_to_end(v)
            return ctx

    def on_new_version(self) -> None:
        """Called after a build publishes: caches keyed by version stay valid; drop stale contexts."""
        cur = self.warehouse.current_version()
        with self._ctx_lock:
            for v in list(self._contexts):
                if v != cur and len(self._contexts) > 2:
                    self._contexts.pop(v, None)

    # ------------------------------------------------------------------ LLM
    def llm(self) -> Any:
        if self._llm is _UNSET:
            client, err = None, None
            try:
                if self.llm_factory is not None:
                    client = self.llm_factory(self.settings)
                else:
                    from nexus.agent.llm.factory import get_llm  # type: ignore[import-not-found]

                    client = get_llm(self.settings)
            except ImportError as e:
                err = f"LLM layer not available: {e}"
            except Exception as e:  # noqa: BLE001 - bad config must not break the API
                err = f"{type(e).__name__}: {e}"
            self._llm, self._llm_error = client, err
        return self._llm

    def llm_status(self) -> dict[str, Any]:
        s = self.settings
        client = self.llm()
        key_present = bool(provider_api_key(s.llm_provider)) if s.llm_provider not in ("none", "") else False
        return {
            "provider": s.llm_provider,
            "available": client is not None,
            "api_key_present": key_present,
            "default_mode": "llm" if client is not None else "offline",
            "models": {"default": s.llm_model, "strong": s.llm_model_strong, "fast": s.llm_model_fast},
            "error": self._llm_error,
        }

    # ------------------------------------------------------------------ tools
    def ensure_tools_loaded(self) -> None:
        """Import the agent tool registry (``nexus.agent.tools``) and analytics modules (guarded)."""
        if self._tools_loaded:
            return
        with self._tools_lock:
            if self._tools_loaded:
                return
            mods = ["nexus.agent.tools"]
            try:
                import nexus.analytics as an

                mods += [f"nexus.analytics.{m.name}" for m in pkgutil.iter_modules(an.__path__) if not m.name.startswith("_")]
            except Exception as e:  # noqa: BLE001
                self.tool_load_errors["nexus.analytics"] = repr(e)
            for m in mods:
                try:
                    importlib.import_module(m)
                except Exception as e:  # noqa: BLE001 - colleague module missing or broken
                    self.tool_load_errors[m] = f"{type(e).__name__}: {e}"
                    log.warning("tool module %s not loaded: %s", m, e)
            self._tools_loaded = True

    # ------------------------------------------------------------------ orchestrator / memory
    def make_orchestrator(self, ctx: AppContext) -> Any:
        llm = self.llm()
        if self.orchestrator_factory is not None:
            return self.orchestrator_factory(ctx, llm)
        self.ensure_tools_loaded()
        try:
            from nexus.agent.orchestrator import Orchestrator  # type: ignore[import-not-found]
        except ImportError as e:
            raise ApiError(503, "copilot_unavailable", "the agent orchestrator is not available in this build",
                           detail=str(e)) from e
        return Orchestrator(ctx, llm)

    def conversation_store(self) -> Any:
        if self.conversation_store_factory is not None:
            return self.conversation_store_factory(self.settings)
        try:
            from nexus.agent.memory import ConversationStore  # type: ignore[import-not-found]
        except ImportError:
            return FileConversationStore(Path(self.settings.data_dir) / "conversations")
        for attempt in (lambda: ConversationStore(self.settings), lambda: ConversationStore(settings=self.settings),
                        lambda: ConversationStore(Path(self.settings.data_dir) / "conversations"), ConversationStore):
            try:
                return attempt()
            except TypeError:
                continue
        return FileConversationStore(Path(self.settings.data_dir) / "conversations")


class FileConversationStore:
    """Read-only fallback over ``<data_dir>/conversations/*.json`` when ``nexus.agent.memory`` is missing."""

    def __init__(self, root: Path):
        self.root = Path(root)

    def list(self) -> list[dict[str, Any]]:
        out = []
        if not self.root.is_dir():
            return out
        for p in sorted(self.root.glob("*.json")):
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            out.append({"conversation_id": d.get("conversation_id") or p.stem, "title": d.get("title"),
                        "updated_at": d.get("updated_at"), "turns": len(d.get("turns") or d.get("messages") or [])})
        return out

    def get(self, conversation_id: str) -> Any:
        p = self.root / f"{conversation_id}.json"
        if not CONV_ID.match(conversation_id) or not p.is_file():
            return None
        return json.loads(p.read_text(encoding="utf-8"))

    def delete(self, conversation_id: str) -> bool:
        p = self.root / f"{conversation_id}.json"
        if not CONV_ID.match(conversation_id) or not p.is_file():
            return False
        p.unlink()
        return True


# ============================================================================ dependencies
def get_state(request: Request) -> AppState:
    return request.app.state.nexus


def get_ctx(state: AppState = Depends(get_state)) -> AppContext:
    ctx = state.context()
    assert ctx is not None
    return ctx


def get_actor(request: Request) -> str:
    """Actor for the audit log: ``X-User`` header (sanitised), else ``anonymous``.

    The demo API has no authentication; the header is a self-declared label, recorded as such.
    """
    raw = request.headers.get("x-user") or ""
    a = ACTOR_RE.sub("", raw)[:64]
    return a or "anonymous"


def to_jsonable(obj: Any) -> Any:
    from fastapi.encoders import jsonable_encoder

    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    return jsonable_encoder(obj)
