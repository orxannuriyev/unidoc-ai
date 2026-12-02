"""Source registry (``var/sources.json``) — the set of files every warehouse build re-ingests.

A build always re-ingests **all registered sources** deterministically
(ARCHITECTURE.md §3). Each entry records the file's sha256 (so a build report can
say exactly which bytes were ingested), its kind (tabular / document), origin
(upload / demo / local) and whether it is **synthetic**.

Synthetic labelling: a directory may contain a ``_SYNTHETIC_MANIFEST.json``. It
is honoured (files it lists / the whole directory are flagged synthetic) and is
never registered as a data source itself. Any file whose name starts with ``_``
or ``.`` is treated as metadata and skipped by :meth:`SourceRegistry.register_directory`.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import secrets
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO, Literal

from pydantic import BaseModel, Field

from .uploads import (
    DEFAULT_ALLOWED_EXT,
    UploadRejected,
    ensure_within,
    file_kind,
    sniff_content,
    validate_upload,
)

MANIFEST_NAMES = ("_SYNTHETIC_MANIFEST.json", "_synthetic_manifest.json", "SYNTHETIC_MANIFEST.json")
_ID_SAFE = re.compile(r"[^a-z0-9_]+")


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")


def sha256_file(path: str | Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def make_source_id(file_name: str, taken: set[str]) -> str:
    """Stable, human-readable id from the file name (``'Downtime Log.csv' -> 'downtime_log_csv'``).

    The extension is kept so ``x.csv`` and ``x.xlsx`` never collide; collisions get a
    numeric suffix. Ids are stable across rebuilds because they are stored in the registry.
    """
    from nexus.ingest.text import transliterate  # local import: avoid heavy import at module load

    base = _ID_SAFE.sub("_", transliterate(file_name)).strip("_")[:60] or "source"
    if base[0].isdigit():
        base = "s_" + base
    sid, i = base, 2
    while sid in taken:
        sid, i = f"{base}_{i}", i + 1
    return sid


class SourceRecord(BaseModel):
    source_id: str
    file_name: str
    path: str = Field(description="absolute path of the stored file")
    kind: Literal["tabular", "document"]
    ext: str
    sha256: str
    size_bytes: int
    synthetic: bool = False
    origin: Literal["upload", "demo", "local"] = "local"
    registered_at: str = Field(default_factory=utcnow_iso)
    registered_by: str = "system"
    note: str | None = None
    excluded: bool = Field(default=False, description="kept on disk and listed, but not built into the warehouse")
    excluded_reason: str | None = None

    @property
    def file_path(self) -> Path:
        return Path(self.path)


# ---------------------------------------------------------------------------
# synthetic manifest
# ---------------------------------------------------------------------------
def find_manifest(directory: Path) -> Path | None:
    for n in MANIFEST_NAMES:
        p = directory / n
        if p.is_file():
            return p
    return None


def load_synthetic_manifest(directory: str | Path) -> tuple[bool, dict[str, bool]] | None:
    """Interpret a synthetic-data manifest tolerantly.

    Returns ``(default_synthetic, per_file_flags)`` or ``None`` when there is no manifest.
    A manifest's presence means the directory's data is synthetic unless an entry
    explicitly says ``"synthetic": false``. Recognised shapes::

        {"synthetic": true, "files": ["a.csv", {"name"|"file"|"path": "b.xlsx", "synthetic": true}, ...]}
        {"files": {"a.csv": {...}, "b.xlsx": {...}}}
        ["a.csv", "b.xlsx"]
    """
    d = Path(directory)
    mp = find_manifest(d)
    if mp is None:
        return None
    try:
        doc = json.loads(mp.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        # an unreadable manifest still signals synthetic data: fail safe (label synthetic)
        return True, {}
    default = True
    flags: dict[str, bool] = {}

    def add_entry(entry: Any, key_hint: str | None = None) -> None:
        if isinstance(entry, str):
            flags[Path(entry).name] = default
            flags[entry.lstrip("./")] = default
        elif isinstance(entry, dict):
            name = key_hint or entry.get("name") or entry.get("file") or entry.get("path") or entry.get("filename")
            if name:
                flag = bool(entry.get("synthetic", default))
                flags[Path(str(name)).name] = flag
                flags[str(name).lstrip("./")] = flag

    if isinstance(doc, dict):
        if isinstance(doc.get("synthetic"), bool):
            default = doc["synthetic"]
        files = doc.get("files") or doc.get("sources") or doc.get("datasets")
        if isinstance(files, list):
            for e in files:
                add_entry(e)
        elif isinstance(files, dict):
            for k, v in files.items():
                add_entry(v if isinstance(v, dict) else k, key_hint=k)
    elif isinstance(doc, list):
        for e in doc:
            add_entry(e)
    return default, flags


def synthetic_flag_for(path: Path, root: Path | None = None) -> bool:
    """Synthetic flag from the nearest manifest in ``path``'s directory or its ancestors up to ``root``.

    Manifest entries may name files by base name or by path relative to the manifest's directory.
    """
    p = Path(path).resolve()
    stop = Path(root).resolve() if root else p.parent
    d = p.parent
    while True:
        m = load_synthetic_manifest(d)
        if m is not None:
            default, flags = m
            rel = str(p.relative_to(d)) if p.is_relative_to(d) else p.name
            return flags.get(rel, flags.get(p.name, default))
        if d == stop or d.parent == d or not d.is_relative_to(stop):
            return False
        d = d.parent


def is_metadata_file(path: Path) -> bool:
    return path.name.startswith(("_", ".")) or path.name in MANIFEST_NAMES


# ---------------------------------------------------------------------------
# registry
# ---------------------------------------------------------------------------
class SourceRegistry:
    """JSON-file backed registry with an inter-process lock and atomic writes."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    # -------------------------------------------------------------- persistence
    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        lock = self.path.with_suffix(self.path.suffix + ".lock")
        with open(lock, "a+") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    def _load(self) -> dict[str, SourceRecord]:
        if not self.path.exists():
            return {}
        doc = json.loads(self.path.read_text(encoding="utf-8") or "{}")
        items = doc.get("sources", []) if isinstance(doc, dict) else []
        return {d["source_id"]: SourceRecord.model_validate(d) for d in items}

    def _save(self, items: dict[str, SourceRecord]) -> None:
        payload = {"version": 1, "sources": [items[k].model_dump() for k in sorted(items)]}
        tmp = self.path.with_name(f".{self.path.name}.{secrets.token_hex(4)}.tmp")
        tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)

    # -------------------------------------------------------------- queries
    def list(self) -> list[SourceRecord]:
        return sorted(self._load().values(), key=lambda r: r.source_id)

    def get(self, source_id: str) -> SourceRecord | None:
        return self._load().get(source_id)

    # -------------------------------------------------------------- mutations
    def register_file(
        self,
        path: str | Path,
        *,
        origin: Literal["upload", "demo", "local"] = "local",
        synthetic: bool | None = None,
        actor: str = "system",
        file_name: str | None = None,
        allowed_ext: tuple[str, ...] = DEFAULT_ALLOWED_EXT,
        manifest_root: Path | None = None,
    ) -> SourceRecord:
        """Register (or refresh) a file. Re-registering the same path keeps its source_id."""
        p = Path(path).resolve()
        if not p.is_file():
            raise FileNotFoundError(p)
        ext = p.suffix.lower()
        if ext not in allowed_ext:
            raise UploadRejected(f"file type {ext or '(none)'} not allowed")
        sniff_content(p, ext)
        name = file_name or p.name
        syn = synthetic if synthetic is not None else synthetic_flag_for(p, manifest_root)
        with self._locked():
            items = self._load()
            existing = next((r for r in items.values() if Path(r.path) == p), None)
            sid = existing.source_id if existing else make_source_id(name, set(items))
            rec = SourceRecord(
                source_id=sid, file_name=name, path=str(p), kind=file_kind(ext), ext=ext,  # type: ignore[arg-type]
                sha256=sha256_file(p), size_bytes=p.stat().st_size, synthetic=syn, origin=origin,
                registered_by=actor,
                registered_at=existing.registered_at if existing else utcnow_iso(),
            )
            items[sid] = rec
            self._save(items)
        return rec

    def register_directory(
        self, directory: str | Path, *, origin: Literal["upload", "demo", "local"] = "demo", actor: str = "system",
        recursive: bool = True, allowed_ext: tuple[str, ...] = DEFAULT_ALLOWED_EXT,
    ) -> list[SourceRecord]:
        """Register every allowed file in ``directory`` (sub-directories too by default).

        The synthetic manifest is honoured (searched from each file's directory up to
        ``directory``); metadata files (``_*``, ``.*``) and hidden directories are skipped.
        """
        d = Path(directory).resolve()
        files = sorted(d.rglob("*") if recursive else d.iterdir())
        out = []
        for p in files:
            rel_parts = p.relative_to(d).parts
            if any(part.startswith((".", "_")) for part in rel_parts[:-1]):
                continue
            if not p.is_file() or is_metadata_file(p) or p.suffix.lower() not in allowed_ext:
                continue
            out.append(self.register_file(p, origin=origin, actor=actor, allowed_ext=allowed_ext, manifest_root=d))
        return out

    def set_excluded(self, source_id: str, excluded: bool, reason: str | None = None) -> SourceRecord | None:
        """Leave a file out of (or bring it back into) the industrial dataset without deleting anything."""
        with self._locked():
            items = self._load()
            rec = items.get(source_id)
            if rec is None:
                return None
            rec.excluded, rec.excluded_reason = excluded, (reason if excluded else None)
            self._save(items)
            return rec

    def unregister(self, source_id: str, *, delete_file: bool = False, uploads_dir: Path | None = None) -> bool:
        """Remove a source. Files are deleted only for uploads living inside ``uploads_dir``."""
        with self._locked():
            items = self._load()
            rec = items.pop(source_id, None)
            if rec is None:
                return False
            self._save(items)
        if delete_file and rec.origin == "upload" and uploads_dir is not None:
            try:
                p = ensure_within(uploads_dir, Path(rec.path))
                p.unlink(missing_ok=True)
            except UploadRejected:
                pass
        return True

    def set_synthetic(self, source_id: str, synthetic: bool) -> SourceRecord:
        with self._locked():
            items = self._load()
            rec = items[source_id].model_copy(update={"synthetic": synthetic})
            items[source_id] = rec
            self._save(items)
        return rec


def get_registry(settings: Any = None) -> SourceRegistry:
    from nexus.core.config import get_settings

    s = settings or get_settings()
    return SourceRegistry(Path(s.data_dir) / "sources.json")


def store_upload(
    filename: str,
    data: bytes | BinaryIO,
    *,
    settings: Any = None,
    registry: SourceRegistry | None = None,
    actor: str = "anonymous",
    synthetic: bool = False,
) -> SourceRecord:
    """Validate and persist an uploaded file, then register it.

    Validation: extension allowlist, size limit (checked while streaming), sanitized
    file name, no path traversal, content sniffing (zip-bomb-safe for Office files;
    archives rejected). The stored name gets a short random prefix so uploads with
    the same name never overwrite each other.
    """
    from nexus.core.audit import audit_event
    from nexus.core.config import get_settings

    s = settings or get_settings()
    reg = registry or get_registry(s)
    max_bytes = int(s.upload_max_mb) * 1024 * 1024
    uploads = Path(s.uploads_dir)
    uploads.mkdir(parents=True, exist_ok=True)
    # validate the name first with a nominal size (real size is checked while writing)
    v = validate_upload(filename, 1, max_mb=s.upload_max_mb, allowed_ext=tuple(s.allowed_upload_ext))
    target = ensure_within(uploads, uploads / f"{secrets.token_hex(4)}_{v.safe_name}")
    tmp = target.with_name("." + target.name + ".part")
    size = 0
    try:
        with open(tmp, "xb") as out:
            if isinstance(data, (bytes, bytearray)):
                size = len(data)
                if size > max_bytes:
                    raise UploadRejected(f"file exceeds the {s.upload_max_mb} MB limit")
                out.write(data)
            else:
                for block in iter(lambda: data.read(1 << 20), b""):
                    size += len(block)
                    if size > max_bytes:
                        raise UploadRejected(f"file exceeds the {s.upload_max_mb} MB limit")
                    out.write(block)
        if size == 0:
            raise UploadRejected("empty file")
        sniff_content(tmp, v.ext)
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    rec = reg.register_file(target, origin="upload", synthetic=synthetic, actor=actor, file_name=v.safe_name,
                            allowed_ext=tuple(s.allowed_upload_ext))
    audit_event("upload", actor=actor, target=rec.source_id,
                details={"file_name": rec.file_name, "sha256": rec.sha256, "size_bytes": size}, settings=s)
    return rec
