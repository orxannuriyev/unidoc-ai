"""Append-only JSONL audit log: who did what, when (uploads, builds, confirmations, agent tool calls).

Each line is one JSON object::

    {"seq": 12, "ts": "2026-12-01T10:00:00.123", "actor": "alice", "action": "alias.confirm",
     "target": "equipment:Compressor A", "details": {...}, "prev": "<sha256 of previous line>",
     "hash": "<sha256 of this entry without 'hash'>"}

Entries are hash-chained (``prev`` -> previous ``hash``) so truncation or editing of
earlier lines is detectable with :meth:`AuditLog.verify`. Writes take an exclusive
``flock`` and use ``O_APPEND``; the file is never rewritten. Secrets must never be
passed in ``details`` — values under keys that look like credentials are redacted.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_SECRET_KEY = re.compile(r"(api[_-]?key|secret|password|passwd|token|authorization|cookie)", re.I)
_GENESIS = "0" * 64


def _redact(obj: Any, depth: int = 0) -> Any:
    if depth > 6:
        return "…"
    if isinstance(obj, dict):
        return {str(k): ("[REDACTED]" if _SECRET_KEY.search(str(k)) else _redact(v, depth + 1)) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_redact(v, depth + 1) for v in list(obj)[:200]]
    if isinstance(obj, str) and len(obj) > 4000:
        return obj[:4000] + "…"
    if isinstance(obj, (int, float, bool)) or obj is None:
        return obj
    return str(obj) if not isinstance(obj, str) else obj


def _entry_hash(entry: dict[str, Any]) -> str:
    body = json.dumps({k: v for k, v in entry.items() if k != "hash"}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


class AuditLog:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _last(self, fh: Any) -> tuple[int, str]:
        """(last seq, last hash) — reads only the tail of the file."""
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        if size == 0:
            return 0, _GENESIS
        back = min(size, 65536)
        fh.seek(size - back)
        tail = fh.read(back).decode("utf-8", errors="replace").strip().splitlines()
        for line in reversed(tail):
            try:
                e = json.loads(line)
                return int(e.get("seq", 0)), str(e.get("hash", _GENESIS))
            except (json.JSONDecodeError, ValueError):
                continue
        return 0, _GENESIS

    def append(self, action: str, *, actor: str = "system", target: str | None = None,
               details: dict[str, Any] | None = None) -> dict[str, Any]:
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o640)
        with os.fdopen(fd, "r+b") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                seq, prev = self._last(fh)
                entry: dict[str, Any] = {
                    "seq": seq + 1,
                    "ts": datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="milliseconds"),
                    "actor": str(actor),
                    "action": str(action),
                    "target": target,
                    "details": _redact(details or {}),
                    "prev": prev,
                }
                entry["hash"] = _entry_hash(entry)
                fh.write((json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8"))
                fh.flush()
                os.fsync(fh.fileno())
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        return entry

    def read(self, *, limit: int = 200, action: str | None = None, actor: str | None = None) -> list[dict[str, Any]]:
        """Most recent entries first, optionally filtered by action prefix / actor."""
        if not self.path.exists():
            return []
        out: list[dict[str, Any]] = []
        with self.path.open(encoding="utf-8") as fh:
            lines = fh.readlines()
        for line in reversed(lines):
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            if action and not str(e.get("action", "")).startswith(action):
                continue
            if actor and e.get("actor") != actor:
                continue
            out.append(e)
            if len(out) >= limit:
                break
        return out

    def verify(self) -> tuple[bool, str]:
        """Check the hash chain. Returns (ok, message)."""
        if not self.path.exists():
            return True, "empty"
        prev = _GENESIS
        with self.path.open(encoding="utf-8") as fh:
            for n, line in enumerate(fh, 1):
                try:
                    e = json.loads(line)
                except json.JSONDecodeError:
                    return False, f"line {n}: not JSON"
                if e.get("prev") != prev:
                    return False, f"line {n}: chain broken"
                if _entry_hash(e) != e.get("hash"):
                    return False, f"line {n}: content modified"
                prev = e["hash"]
        return True, "ok"


def get_audit_log(settings: Any = None) -> AuditLog:
    from .config import get_settings

    s = settings or get_settings()
    return AuditLog(s.audit_log_path)


def audit_event(action: str, *, actor: str = "system", target: str | None = None,
                details: dict[str, Any] | None = None, settings: Any = None) -> dict[str, Any] | None:
    """Best-effort audit append (never raises into the caller's business logic)."""
    try:
        return get_audit_log(settings).append(action, actor=actor, target=target, details=details)
    except OSError:
        return None
