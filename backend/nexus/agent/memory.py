"""Conversation memory: JSON files under ``<settings.data_dir>/conversations``.

One file per conversation (``<id>.json``)::

    {"id", "created_at", "updated_at", "title", "turns": [
        {"question", "answer_markdown", "intent", "entities", "time_window", "metric",
         "language", "mode", "abstained", "ts", "evidence_ids", "clarification"}]}

Only what follow-up questions need is stored (resolved entities, time window, metric,
intent, language) plus the answer text for display; evidence payloads are not persisted
(they are re-derived by re-running an investigation). Writes are atomic (temp + rename)
and guarded by a process-wide lock. Ids are validated so a conversation id can never
escape the conversations directory.
"""
from __future__ import annotations

import json
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

__all__ = ["ConversationStore", "new_conversation_id"]

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_LOCK = threading.RLock()
MAX_TURNS = 50


def new_conversation_id() -> str:
    return uuid.uuid4().hex[:16]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class ConversationStore:
    def __init__(self, settings: Any = None, root: str | Path | None = None) -> None:
        if root is None:
            if settings is None:
                from nexus.core.config import get_settings

                settings = get_settings()
            root = Path(settings.data_dir) / "conversations"
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ paths
    def _path(self, conversation_id: str) -> Path:
        if not isinstance(conversation_id, str) or not _ID_RE.match(conversation_id):
            raise ValueError(f"invalid conversation id {conversation_id!r}")
        return self.root / f"{conversation_id}.json"

    # ------------------------------------------------------------------ CRUD
    def list(self, limit: int = 100) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for p in self.root.glob("*.json"):
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            out.append({"id": d.get("id", p.stem), "title": d.get("title"), "created_at": d.get("created_at"),
                        "updated_at": d.get("updated_at"), "turns": len(d.get("turns", []))})
        out.sort(key=lambda d: d.get("updated_at") or "", reverse=True)
        return out[:limit]

    def get(self, conversation_id: str) -> dict[str, Any] | None:
        p = self._path(conversation_id)
        if not p.exists():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def delete(self, conversation_id: str) -> bool:
        p = self._path(conversation_id)
        with _LOCK:
            if p.exists():
                p.unlink()
                return True
        return False

    def create(self, conversation_id: str | None = None, title: str | None = None) -> dict[str, Any]:
        cid = conversation_id or new_conversation_id()
        with _LOCK:
            existing = self.get(cid)
            if existing is not None:
                return existing
            d = {"id": cid, "created_at": _now(), "updated_at": _now(), "title": title, "turns": []}
            self._write(cid, d)
            return d

    def append_turn(self, conversation_id: str, turn: dict[str, Any]) -> dict[str, Any]:
        with _LOCK:
            d = self.get(conversation_id) or self.create(conversation_id)
            t = dict(turn)
            t.setdefault("ts", _now())
            d.setdefault("turns", []).append(t)
            d["turns"] = d["turns"][-MAX_TURNS:]
            if not d.get("title"):
                d["title"] = str(t.get("question") or "")[:80] or None
            d["updated_at"] = _now()
            self._write(conversation_id, d)
            return d

    def last_turn(self, conversation_id: str | None) -> dict[str, Any] | None:
        if not conversation_id:
            return None
        d = self.get(conversation_id)
        turns = (d or {}).get("turns") or []
        return turns[-1] if turns else None

    def context(self, conversation_id: str | None, n: int = 3) -> list[dict[str, Any]]:
        """The last ``n`` turns (oldest first) — what the router / LLM uses for follow-ups."""
        if not conversation_id:
            return []
        d = self.get(conversation_id)
        return list(((d or {}).get("turns") or [])[-n:])

    # ------------------------------------------------------------------ io
    def _write(self, conversation_id: str, data: dict[str, Any]) -> None:
        p = self._path(conversation_id)
        tmp = p.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        os.replace(tmp, p)
