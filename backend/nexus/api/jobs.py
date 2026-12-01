"""Background jobs (warehouse builds) run in daemon threads; state is kept in memory and
mirrored to ``<data_dir>/jobs/<job_id>.json`` so a restarted API can still report them.

Only one build runs at a time per process (the warehouse also holds an inter-process
build lock); a second request while one is queued/running gets HTTP 409 with the
running job id.
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import threading
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal

from pydantic import BaseModel, Field

log = logging.getLogger("nexus.api.jobs")
JOB_ID_RE = re.compile(r"^job_[0-9a-f]{12}$")


def _now() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="milliseconds") + "Z"


class Job(BaseModel):
    job_id: str
    kind: str
    status: Literal["queued", "running", "succeeded", "failed"] = "queued"
    actor: str = "anonymous"
    params: dict[str, Any] = Field(default_factory=dict)
    created_at: str = Field(default_factory=_now)
    started_at: str | None = None
    finished_at: str | None = None
    duration_ms: float | None = None
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None


class JobManager:
    def __init__(self, root: Path, max_kept: int = 200):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()
        self._threads: dict[str, threading.Thread] = {}
        self.max_kept = max_kept

    # ------------------------------------------------------------------ persistence
    def _persist(self, job: Job) -> None:
        tmp = self.root / f".{job.job_id}.{secrets.token_hex(3)}.tmp"
        try:
            tmp.write_text(job.model_dump_json(indent=1), encoding="utf-8")
            os.replace(tmp, self.root / f"{job.job_id}.json")
        except OSError as e:  # best effort; the in-memory copy stays authoritative
            log.warning("could not persist job %s: %s", job.job_id, e)
            tmp.unlink(missing_ok=True)

    def get(self, job_id: str) -> Job | None:
        if not JOB_ID_RE.match(job_id or ""):
            return None
        with self._lock:
            j = self._jobs.get(job_id)
        if j is not None:
            return j.model_copy(deep=True)
        p = self.root / f"{job_id}.json"
        if p.is_file():
            try:
                job = Job.model_validate_json(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return None
            if job.status in ("queued", "running"):  # process died while it ran
                job.status = "failed"
                job.error = {"code": "interrupted", "message": "the API process stopped before the job finished"}
            return job
        return None

    def list(self, limit: int = 50) -> list[Job]:
        with self._lock:
            jobs = [j.model_copy(deep=True) for j in self._jobs.values()]
        return sorted(jobs, key=lambda j: j.created_at, reverse=True)[:limit]

    def active(self, kind: str) -> Job | None:
        with self._lock:
            for j in self._jobs.values():
                if j.kind == kind and j.status in ("queued", "running"):
                    return j.model_copy(deep=True)
        return None

    # ------------------------------------------------------------------ execution
    def submit(self, kind: str, fn: Callable[[Job], dict[str, Any] | None], *, actor: str = "anonymous",
               params: dict[str, Any] | None = None, exclusive: bool = True) -> tuple[Job, bool]:
        """Start ``fn`` in a thread. Returns ``(job, created)``; with ``exclusive`` an already
        active job of the same kind is returned instead (``created=False``)."""
        with self._lock:
            if exclusive:
                for j in self._jobs.values():
                    if j.kind == kind and j.status in ("queued", "running"):
                        return j.model_copy(deep=True), False
            job = Job(job_id=f"job_{secrets.token_hex(6)}", kind=kind, actor=actor, params=params or {})
            self._jobs[job.job_id] = job
            self._prune_locked()
        self._persist(job)
        t = threading.Thread(target=self._run, args=(job.job_id, fn), name=f"nexus-{kind}-{job.job_id}", daemon=True)
        self._threads[job.job_id] = t
        t.start()
        return job.model_copy(deep=True), True

    def _update(self, job_id: str, **changes: Any) -> Job:
        with self._lock:
            job = self._jobs[job_id]
            for k, v in changes.items():
                setattr(job, k, v)
            snap = job.model_copy(deep=True)
        self._persist(snap)
        return snap

    def _run(self, job_id: str, fn: Callable[[Job], dict[str, Any] | None]) -> None:
        t0 = time.perf_counter()
        job = self._update(job_id, status="running", started_at=_now())
        try:
            result = fn(job)
            self._update(job_id, status="succeeded", result=result or {}, finished_at=_now(),
                         duration_ms=round((time.perf_counter() - t0) * 1000, 1))
            log.info("job finished", extra={"job_id": job_id, "kind": job.kind, "status": "succeeded"})
        except Exception as e:  # noqa: BLE001 - reported on the job, never crashes the API
            log.error("job failed", extra={"job_id": job_id, "kind": job.kind, "error": repr(e)})
            self._update(job_id, status="failed", finished_at=_now(),
                         duration_ms=round((time.perf_counter() - t0) * 1000, 1),
                         error={"code": type(e).__name__, "message": str(e)[:2000],
                                "trace_tail": traceback.format_exc(limit=3)[-1500:]})
        finally:
            self._threads.pop(job_id, None)

    def wait(self, job_id: str, timeout: float | None = None) -> Job | None:
        """Block until the job's thread ends (tests / CLI)."""
        t = self._threads.get(job_id)
        if t is not None:
            t.join(timeout)
        return self.get(job_id)

    def _prune_locked(self) -> None:
        done = [j for j in self._jobs.values() if j.status in ("succeeded", "failed")]
        if len(self._jobs) <= self.max_kept:
            return
        for j in sorted(done, key=lambda j: j.created_at)[: len(self._jobs) - self.max_kept]:
            self._jobs.pop(j.job_id, None)


def job_summary_json(obj: Any) -> dict[str, Any]:
    return json.loads(json.dumps(obj, default=str))
