"""Versioned DuckDB warehouses (ARCHITECTURE.md §3, CONTRACT).

Layout::

    var/warehouse/
      CURRENT                 # text file holding the active version id, e.g. "v3"
      v1/warehouse.duckdb     # immutable once published (+ graph / doc index artefacts)
      v2/...
      .staging-v3-<token>/    # in-progress build; renamed to v3 on publish
      .build.lock             # inter-process build lock

Publishing is atomic: the fully built staging directory is renamed to ``v{N}``
(same filesystem ⇒ atomic ``rename``) and only then ``CURRENT`` is replaced via
``os.replace``. Readers therefore always see a complete DB + graph + doc index
of the same version.

Query connections are opened read-only with external access disabled and the
configuration locked, so generated SQL cannot read files, attach databases or
write (see :data:`READONLY_CONFIG`). DuckDB refuses two in-process connections
to the same file with different configs, so every read-only consumer MUST use
:func:`connect_readonly` (or exactly :data:`READONLY_CONFIG`).
"""
from __future__ import annotations

import contextlib
import fcntl
import os
import re
import secrets
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import duckdb

DB_FILE = "warehouse.duckdb"
CURRENT_FILE = "CURRENT"
_VERSION_RE = re.compile(r"^v(\d+)$")

#: Exact config for every read-only query connection (contract; do not add keys —
#: DuckDB rejects same-file connections whose configs differ within one process).
READONLY_CONFIG: dict[str, object] = {"enable_external_access": False, "lock_configuration": True}


class WarehouseError(RuntimeError):
    pass


class NoWarehouseError(WarehouseError):
    """Raised when no version has been published yet."""


def parse_version(version: str | int) -> int:
    if isinstance(version, int):
        return version
    m = _VERSION_RE.match(str(version).strip())
    if not m:
        raise WarehouseError(f"invalid warehouse version id: {version!r}")
    return int(m.group(1))


def version_id(n: int) -> str:
    return f"v{n}"


def connect_readonly(db_path: str | Path) -> duckdb.DuckDBPyConnection:
    """Open a sandboxed read-only connection (no file/network access, config locked)."""
    p = Path(db_path)
    if not p.exists():
        raise NoWarehouseError(f"warehouse file not found: {p}")
    return duckdb.connect(str(p), read_only=True, config=dict(READONLY_CONFIG))


@dataclass
class StagingArea:
    """A private directory where one build writes its DB, graph and index."""

    version: str
    path: Path

    @property
    def db_path(self) -> Path:
        return self.path / DB_FILE


class WarehouseManager:
    """Manages ``var/warehouse`` versions, the CURRENT pointer and build locking."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ versions
    @property
    def current_file(self) -> Path:
        return self.root / CURRENT_FILE

    def list_versions(self) -> list[str]:
        out = []
        for p in self.root.iterdir():
            if p.is_dir() and _VERSION_RE.match(p.name) and (p / DB_FILE).exists():
                out.append(p.name)
        return sorted(out, key=parse_version)

    def current_version(self) -> str | None:
        try:
            v = self.current_file.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return None
        if not v or not _VERSION_RE.match(v) or not (self.root / v / DB_FILE).exists():
            return None
        return v

    def next_version(self) -> str:
        nums = [parse_version(v) for v in self.list_versions()]
        # also skip numbers reserved by staging dirs of concurrent/crashed builds
        for p in self.root.glob(".staging-v*"):
            m = re.match(r"^\.staging-v(\d+)-", p.name)
            if m:
                nums.append(int(m.group(1)))
        return version_id(max(nums, default=0) + 1)

    def version_dir(self, version: str | None = None) -> Path:
        v = version or self.current_version()
        if v is None:
            raise NoWarehouseError("no published warehouse version")
        parse_version(v)  # validates, prevents path traversal via version ids
        return self.root / v

    def db_path(self, version: str | None = None) -> Path:
        return self.version_dir(version) / DB_FILE

    # ------------------------------------------------------------------ connections
    def connect(self, version: str | None = None) -> duckdb.DuckDBPyConnection:
        """Read-only sandboxed connection to ``version`` (default: CURRENT)."""
        return connect_readonly(self.db_path(version))

    @contextlib.contextmanager
    def connection(self, version: str | None = None) -> Iterator[duckdb.DuckDBPyConnection]:
        con = self.connect(version)
        try:
            yield con
        finally:
            con.close()

    # ------------------------------------------------------------------ build lifecycle
    @contextlib.contextmanager
    def build_lock(self) -> Iterator[None]:
        """Exclusive inter-process lock: only one build at a time."""
        lock_path = self.root / ".build.lock"
        with open(lock_path, "a+") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    def create_staging(self, version: str | None = None) -> StagingArea:
        v = version or self.next_version()
        parse_version(v)
        path = self.root / f".staging-{v}-{secrets.token_hex(4)}"
        path.mkdir(parents=True, exist_ok=False)
        return StagingArea(version=v, path=path)

    def discard_staging(self, staging: StagingArea) -> None:
        shutil.rmtree(staging.path, ignore_errors=True)

    def publish(self, staging: StagingArea) -> str:
        """Atomically promote a staging area to ``v{N}`` and switch CURRENT to it."""
        if not staging.db_path.exists():
            raise WarehouseError("staging area has no warehouse.duckdb; refusing to publish")
        target = self.root / staging.version
        if target.exists():
            raise WarehouseError(f"version {staging.version} already exists")
        os.rename(staging.path, target)
        self._write_current(staging.version)
        return staging.version

    def set_current(self, version: str) -> None:
        """Roll back / forward to an existing published version."""
        if not (self.root / version / DB_FILE).exists():
            raise WarehouseError(f"unknown version {version}")
        self._write_current(version)

    def _write_current(self, version: str) -> None:
        tmp = self.root / f".CURRENT.{secrets.token_hex(4)}.tmp"
        tmp.write_text(version + "\n", encoding="utf-8")
        with open(tmp, "rb") as fh:
            os.fsync(fh.fileno())
        os.replace(tmp, self.current_file)

    def prune(self, keep: int = 5) -> list[str]:
        """Delete old versions, never the CURRENT one. Returns removed version ids."""
        cur = self.current_version()
        versions = self.list_versions()
        removable = [v for v in versions[:-keep] if v != cur] if keep > 0 else []
        for v in removable:
            shutil.rmtree(self.root / v, ignore_errors=True)
        return removable


def get_manager(settings=None) -> WarehouseManager:  # noqa: ANN001 - Settings imported lazily
    from nexus.core.config import get_settings

    s = settings or get_settings()
    return WarehouseManager(s.warehouse_dir)


@contextlib.contextmanager
def query_connection(version: str | None = None, settings=None) -> Iterator[duckdb.DuckDBPyConnection]:  # noqa: ANN001
    """Connection helper for the API: ``with query_connection() as con: con.sql(...)``."""
    with get_manager(settings).connection(version) as con:
        yield con
