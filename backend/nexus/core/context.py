"""AppContext — the single handle tools, the agent and the API receive.

Attribute names are a contract: ``ctx.settings``, ``ctx.version``, ``ctx.connect()``,
``ctx.graph``, ``ctx.doc_index``, ``ctx.semantic``.

A context is **pinned to one warehouse version** (CURRENT at creation time, or an
explicit version), so one investigation never mixes data from two versions even if
a rebuild publishes meanwhile. Call :meth:`AppContext.refresh` (or create a new
context) to move to the newest version.

Graph, document index and semantic layer are loaded lazily from the version
directory by pluggable loaders (``register_loader``), so this module does not
depend on colleagues' modules at import time and degrades to ``None`` when an
artefact or module is unavailable (``ctx.load_errors`` says why).
"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Callable

import duckdb

from .config import Settings, get_settings

Loader = Callable[["AppContext"], Any]
_LOADERS: dict[str, Loader] = {}

#: artefact locations inside a version directory (written by the build hooks)
GRAPH_SUBDIR = "."              # IndustrialGraph.save(version_dir) writes its files here
DOC_INDEX_SUBDIR = "doc_index"


def register_loader(name: str, fn: Loader) -> None:
    """Override how a lazy handle (``graph`` | ``doc_index`` | ``semantic``) is loaded."""
    _LOADERS[name] = fn


def _default_graph_loader(ctx: "AppContext") -> Any:
    from nexus.graph.store import IndustrialGraph  # noqa: PLC0415

    vdir = ctx.version_dir
    if vdir is None:
        return None
    from nexus.graph import store as _store

    fname = getattr(_store, "GRAPH_FILE", "graph.pkl")
    p = vdir / GRAPH_SUBDIR / fname
    if not p.exists():
        return None
    return IndustrialGraph.load(p.parent)


def _default_doc_index_loader(ctx: "AppContext") -> Any:
    vdir = ctx.version_dir
    if vdir is None:
        return None
    d = vdir / DOC_INDEX_SUBDIR
    if not d.exists():
        return None
    import nexus.documents.index as idx  # noqa: PLC0415

    import inspect

    fn = getattr(idx, "load_index", None)
    if not callable(fn):
        cls = getattr(idx, "HybridIndex", None)
        fn = getattr(cls, "load", None) if cls is not None else None
    if callable(fn):
        try:
            accepts_settings = "settings" in inspect.signature(fn).parameters
        except (TypeError, ValueError):
            accepts_settings = False
        return fn(d, settings=ctx.settings) if accepts_settings else fn(d)
    raise RuntimeError("nexus.documents.index exposes neither load_index() nor HybridIndex.load()")


def _default_semantic_loader(ctx: "AppContext") -> Any:
    import nexus.semantic.layer as layer  # noqa: PLC0415

    for name in ("load_semantic_layer", "load_layer", "get_semantic_layer"):
        fn = getattr(layer, name, None)
        if callable(fn):
            base = fn()
            # learned memory: approved business terms become metric aliases
            from nexus.semantic.memory import approved_terms, learned_layer  # noqa: PLC0415

            return learned_layer(base, approved_terms(getattr(ctx, "settings", None)))
    cls = getattr(layer, "SemanticLayer", None)
    if cls is not None:
        return cls.load() if hasattr(cls, "load") else cls()
    raise RuntimeError("nexus.semantic.layer exposes no known loader")


_DEFAULTS: dict[str, Loader] = {
    "graph": _default_graph_loader,
    "doc_index": _default_doc_index_loader,
    "semantic": _default_semantic_loader,
}


class AppContext:
    def __init__(self, settings: Settings | None = None, version: str | None = None):
        from nexus.storage.warehouse import WarehouseManager

        self.settings: Settings = settings or get_settings()
        self.warehouse = WarehouseManager(self.settings.warehouse_dir)
        self.version: str | None = version or self.warehouse.current_version()
        self._cache: dict[str, Any] = {}
        self.load_errors: dict[str, str] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ warehouse
    @property
    def version_dir(self) -> Path | None:
        return self.warehouse.version_dir(self.version) if self.version else None

    @property
    def has_warehouse(self) -> bool:
        return self.version is not None

    def connect(self) -> duckdb.DuckDBPyConnection:
        """New sandboxed read-only connection to this context's version (caller closes it)."""
        from nexus.storage.warehouse import NoWarehouseError

        if self.version is None:
            raise NoWarehouseError("no published warehouse version — run a build first")
        return self.warehouse.connect(self.version)

    @property
    def sql_executor(self) -> Any:
        """Guarded read-only SQL executor bound to this context's version (cached, built lazily)."""
        ex = self._cache.get("sql_executor")
        if ex is None:
            from nexus.sql.executor import SqlExecutor  # noqa: PLC0415

            ex = SqlExecutor.from_settings(self.connect, warehouse_version=self.version)
            self._cache["sql_executor"] = ex
        return ex

    def refresh(self) -> "AppContext":
        """Re-pin to the current CURRENT version and drop cached handles if it changed."""
        cur = self.warehouse.current_version()
        if cur != self.version:
            with self._lock:
                self.version = cur
                self._cache.clear()
                self.load_errors.clear()
        return self

    # ------------------------------------------------------------------ lazy handles
    def forget(self, name: str) -> None:
        """Drop a lazily loaded handle so the next access reloads it (e.g. after a terminology change)."""
        with self._lock:
            self._cache.pop(name, None)

    def _lazy(self, name: str) -> Any:
        if name in self._cache:
            return self._cache[name]
        with self._lock:
            if name in self._cache:
                return self._cache[name]
            loader = _LOADERS.get(name) or _DEFAULTS[name]
            try:
                val = loader(self)
            except Exception as e:  # missing module / artefact: degrade, never crash callers
                val = None
                self.load_errors[name] = f"{type(e).__name__}: {e}"
            self._cache[name] = val
            return val

    @property
    def graph(self) -> Any:
        return self._lazy("graph")

    @property
    def doc_index(self) -> Any:
        return self._lazy("doc_index")

    @property
    def semantic(self) -> Any:
        return self._lazy("semantic")

    def invalidate(self, name: str | None = None) -> None:
        with self._lock:
            if name:
                self._cache.pop(name, None)
                self.load_errors.pop(name, None)
            else:
                self._cache.clear()
                self.load_errors.clear()

    # ------------------------------------------------------------------ misc
    @property
    def audit(self) -> Any:
        from .audit import get_audit_log

        return get_audit_log(self.settings)

    def __repr__(self) -> str:
        return f"AppContext(version={self.version!r}, data_dir={str(self.settings.data_dir)!r})"


_DEFAULT_CTX: AppContext | None = None
_DEFAULT_LOCK = threading.Lock()


def get_context(refresh: bool = True) -> AppContext:
    """Process-wide default context (refreshed to CURRENT on each call by default)."""
    global _DEFAULT_CTX
    with _DEFAULT_LOCK:
        if _DEFAULT_CTX is None:
            _DEFAULT_CTX = AppContext()
        elif refresh:
            _DEFAULT_CTX.refresh()
        return _DEFAULT_CTX
