"""Embedding providers (provider-independent) with a persistent vector cache.

* ``OpenAIEmbeddings``  — ``text-embedding-3-small`` by default (1536-d, multilingual, $0.02/1M tokens);
  key from ``OPENAI_API_KEY`` (env or ``.env``), batching, retries with exponential backoff,
  timeout. ``base_url`` allows any OpenAI-compatible embedding server (e.g. a local one later).
* ``LocalEmbeddings``   — fastembed ONNX ``sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2``
  (~220 MB, 384-d, 50+ languages incl. Azerbaijani; 128 word-piece input limit, so the index
  embeds long chunks as several windows). Model files live under ``settings.model_cache_dir`` (default ``data_dir/models``).
* ``NoEmbeddings``      — explicit "dense retrieval disabled" (BM25 only).

``get_embedding_provider(settings)`` honours ``NEXUS_EMBEDDING_PROVIDER`` = auto | openai | local | none
(auto: OpenAI if a key is configured, else local if fastembed is importable, else none).
Every provider returns L2-normalised ``float32`` arrays, so cosine similarity = dot product.
Vectors are cached on disk in SQLite keyed by ``(model_id, sha1(text))``.
"""
from __future__ import annotations

import hashlib
import logging
import sqlite3
import threading
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Callable, Sequence

import numpy as np

log = logging.getLogger(__name__)

DEFAULT_OPENAI_MODEL = "text-embedding-3-small"
DEFAULT_LOCAL_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"

# Known input limits (model tokens). Used to window long chunks for small-context models.
_MAX_INPUT_TOKENS = {
    "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2": 128,
    "sentence-transformers/paraphrase-multilingual-mpnet-base-v2": 128,
    "intfloat/multilingual-e5-large": 512,
    "text-embedding-3-small": 8191,
    "text-embedding-3-large": 8191,
    "text-embedding-ada-002": 8191,
}
_OPENAI_DIMS = {"text-embedding-3-small": 1536, "text-embedding-3-large": 3072, "text-embedding-ada-002": 1536}


class EmbeddingUnavailable(RuntimeError):
    """Raised when a provider cannot produce embeddings (no key, model missing, API down)."""


def _l2_normalize(m: np.ndarray) -> np.ndarray:
    m = np.asarray(m, dtype=np.float32)
    if m.ndim == 1:
        n = float(np.linalg.norm(m))
        return m / n if n > 0 else m
    n = np.linalg.norm(m, axis=1, keepdims=True)
    n[n == 0] = 1.0
    return (m / n).astype(np.float32)


class EmbeddingProvider(ABC):
    """Interface every embedding backend implements."""

    provider: str = "abstract"
    model: str = ""
    max_input_tokens: int = 512
    # cosine levels used by corrective retrieval: below ``weak`` a top dense hit is weak evidence,
    # above ``strong`` it is trusted even when the query's words are absent (cross-lingual queries)
    weak_similarity: float = 0.3
    strong_similarity: float = 0.6

    @property
    def model_id(self) -> str:
        return f"{self.provider}:{self.model}"

    @property
    def available(self) -> bool:
        return True

    @abstractmethod
    def _embed(self, texts: list[str]) -> np.ndarray:
        """Embed raw texts -> (n, dim) array (not necessarily normalised)."""

    def embed_documents(self, texts: Sequence[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, 0), dtype=np.float32)
        return _l2_normalize(self._embed([t if t.strip() else " " for t in texts]))

    def embed_query(self, text: str) -> np.ndarray:
        return self.embed_documents([text])[0]

    def spec(self) -> dict[str, Any]:
        return {"provider": self.provider, "model": self.model, "max_input_tokens": self.max_input_tokens}


class NoEmbeddings(EmbeddingProvider):
    provider = "none"
    model = "none"

    @property
    def available(self) -> bool:
        return False

    def _embed(self, texts: list[str]) -> np.ndarray:
        raise EmbeddingUnavailable("dense embeddings are disabled (NEXUS_EMBEDDING_PROVIDER=none or no backend)")


class OpenAIEmbeddings(EmbeddingProvider):
    provider = "openai"
    # text-embedding-3 cosines are compressed compared to SBERT models. NOT yet calibrated on our
    # data (no API key during development) — re-run eval_retrieval with OpenAI to tune.
    weak_similarity = 0.25
    strong_similarity = 0.5

    def __init__(
        self,
        model: str = DEFAULT_OPENAI_MODEL,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout_s: float = 30.0,
        max_retries: int = 3,
        batch_size: int = 128,
        dimensions: int | None = None,
        client: Any = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.model = model
        self.max_input_tokens = _MAX_INPUT_TOKENS.get(model, 8191)
        self.batch_size = max(1, batch_size)
        self.max_retries = max(0, max_retries)
        self.dimensions = dimensions
        self._sleep = sleep
        self._api_key = api_key
        if client is not None:
            self._client = client
        else:
            if not api_key:
                raise EmbeddingUnavailable("OPENAI_API_KEY is not set")
            from openai import OpenAI

            # SDK-level retries off: we retry ourselves with backoff to control total latency
            self._client = OpenAI(api_key=api_key, base_url=base_url, timeout=timeout_s, max_retries=0)

    def _call(self, batch: list[str]) -> list[list[float]]:
        kwargs: dict[str, Any] = {"model": self.model, "input": batch}
        if self.dimensions:
            kwargs["dimensions"] = self.dimensions
        last: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                resp = self._client.embeddings.create(**kwargs)
                data = sorted(resp.data, key=lambda d: d.index)
                return [list(d.embedding) for d in data]
            except Exception as e:  # openai.APIError / timeouts / connection errors
                last = e
                status = getattr(e, "status_code", None)
                if status is not None and 400 <= int(status) < 500 and int(status) not in (408, 409, 429):
                    break  # non-retryable (bad request, auth)
                if attempt < self.max_retries:
                    self._sleep(min(8.0, 0.5 * (2 ** attempt)))
        raise EmbeddingUnavailable(f"OpenAI embeddings failed: {type(last).__name__}: {last}")

    def _embed(self, texts: list[str]) -> np.ndarray:
        out: list[list[float]] = []
        # ~4 chars/token is conservative for EN; AZ is denser in tokens, so cap characters lower
        max_chars = self.max_input_tokens * 3
        for i in range(0, len(texts), self.batch_size):
            batch = [t[:max_chars] for t in texts[i:i + self.batch_size]]
            out.extend(self._call(batch))
        return np.asarray(out, dtype=np.float32)


class LocalEmbeddings(EmbeddingProvider):
    provider = "local"
    # measured on the fixture eval (MiniLM-L12 multilingual): answerable top cosine 0.35-0.79,
    # unanswerable 0.07-0.58 -> cosine alone cannot separate; combined with OOV/coverage signals
    weak_similarity = 0.35
    strong_similarity = 0.65

    def __init__(self, model: str = DEFAULT_LOCAL_MODEL, *, cache_dir: Path | None = None, threads: int | None = None,
                 batch_size: int = 32) -> None:
        self.model = model
        self.max_input_tokens = _MAX_INPUT_TOKENS.get(model, 512)
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.threads = threads
        self.batch_size = batch_size
        self._model: Any = None
        self._lock = threading.Lock()

    @property
    def available(self) -> bool:
        try:
            import fastembed  # noqa: F401
        except Exception:
            return False
        return True

    def _load(self) -> Any:
        with self._lock:
            if self._model is None:
                try:
                    from fastembed import TextEmbedding

                    kw: dict[str, Any] = {}
                    if self.cache_dir:
                        self.cache_dir.mkdir(parents=True, exist_ok=True)
                        kw["cache_dir"] = str(self.cache_dir)
                    if self.threads:
                        kw["threads"] = self.threads
                    self._model = TextEmbedding(self.model, **kw)
                except Exception as e:
                    raise EmbeddingUnavailable(f"local embedding model '{self.model}' unavailable: {e}") from e
        return self._model

    def _embed(self, texts: list[str]) -> np.ndarray:
        m = self._load()
        return np.asarray(list(m.embed(texts, batch_size=self.batch_size)), dtype=np.float32)


class CachedEmbeddings(EmbeddingProvider):
    """Decorator adding a persistent SQLite vector cache keyed by (model_id, sha1(text))."""

    def __init__(self, inner: EmbeddingProvider, db_path: Path) -> None:
        self.inner = inner
        self.provider = inner.provider
        self.model = inner.model
        self.max_input_tokens = inner.max_input_tokens
        self.weak_similarity = inner.weak_similarity
        self.strong_similarity = inner.strong_similarity
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        with self._conn() as c:
            c.execute("CREATE TABLE IF NOT EXISTS vec (model TEXT, key TEXT, dim INT, v BLOB, PRIMARY KEY(model, key))")
        self.hits = 0
        self.misses = 0

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path, timeout=30)

    @property
    def available(self) -> bool:
        return self.inner.available

    @staticmethod
    def _key(text: str) -> str:
        return hashlib.sha1(text.encode("utf-8")).hexdigest()

    def _embed(self, texts: list[str]) -> np.ndarray:  # pragma: no cover - embed_documents overrides
        return self.inner._embed(texts)

    def embed_documents(self, texts: Sequence[str]) -> np.ndarray:
        if not texts:
            return np.zeros((0, 0), dtype=np.float32)
        texts = [t if t.strip() else " " for t in texts]
        keys = [self._key(t) for t in texts]
        found: dict[str, np.ndarray] = {}
        with self._lock, self._conn() as c:
            uniq = list(dict.fromkeys(keys))
            for i in range(0, len(uniq), 500):
                part = uniq[i:i + 500]
                q = f"SELECT key, dim, v FROM vec WHERE model=? AND key IN ({','.join('?' * len(part))})"
                for k, dim, blob in c.execute(q, [self.model_id, *part]):
                    found[k] = np.frombuffer(blob, dtype=np.float32, count=dim)
        missing = [i for i, k in enumerate(keys) if k not in found]
        self.hits += len(keys) - len(missing)
        self.misses += len(missing)
        if missing:
            todo_keys = list(dict.fromkeys(keys[i] for i in missing))
            first_idx = {}
            for i in missing:
                first_idx.setdefault(keys[i], i)
            vecs = self.inner.embed_documents([texts[first_idx[k]] for k in todo_keys])
            with self._lock, self._conn() as c:
                c.executemany(
                    "INSERT OR REPLACE INTO vec(model, key, dim, v) VALUES (?,?,?,?)",
                    [(self.model_id, k, int(v.shape[0]), v.astype(np.float32).tobytes()) for k, v in zip(todo_keys, vecs)],
                )
            for k, v in zip(todo_keys, vecs):
                found[k] = v
        return _l2_normalize(np.stack([found[k] for k in keys]))

    def spec(self) -> dict[str, Any]:
        return self.inner.spec()


# ---------------------------------------------------------------------------
# factory
# ---------------------------------------------------------------------------
def _settings(settings: Any = None) -> Any:
    if settings is not None:
        return settings
    from nexus.core.config import get_settings

    return get_settings()


def _cache_path(s: Any) -> Path:
    return Path(s.data_dir) / "cache" / "embeddings.sqlite"


def make_provider(kind: str, settings: Any = None, *, cache: bool = True, model: str | None = None) -> EmbeddingProvider:
    """Build a concrete provider ('openai' | 'local' | 'none'), optionally wrapped with the disk cache."""
    s = _settings(settings)
    kind = (kind or "none").lower()
    prov: EmbeddingProvider
    if kind == "openai":
        from nexus.core.config import provider_api_key

        prov = OpenAIEmbeddings(
            model or getattr(s, "embedding_model", DEFAULT_OPENAI_MODEL),
            api_key=provider_api_key("openai"),
            base_url=getattr(s, "llm_base_url", None) if getattr(s, "llm_provider", "") == "openai_compatible" else None,
            timeout_s=float(getattr(s, "llm_timeout_s", 30.0)),
            max_retries=int(getattr(s, "llm_max_retries", 2)) + 1,
        )
    elif kind == "local":
        prov = LocalEmbeddings(model or getattr(s, "local_embedding_model", DEFAULT_LOCAL_MODEL),
                               cache_dir=Path(getattr(s, "model_cache_dir", None) or Path(s.data_dir) / "models"))
    else:
        return NoEmbeddings()
    return CachedEmbeddings(prov, _cache_path(s)) if cache else prov


def get_embedding_provider(settings: Any = None, *, cache: bool = True) -> EmbeddingProvider:
    """Resolve ``settings.embedding_provider`` (auto | openai | local | none) to a provider.

    ``auto``: OpenAI when ``OPENAI_API_KEY`` is configured, else the local fastembed model when
    fastembed is importable, else ``NoEmbeddings`` (BM25-only retrieval).
    """
    s = _settings(settings)
    choice = str(getattr(s, "embedding_provider", "auto") or "auto").lower()
    if choice == "auto":
        from nexus.core.config import provider_api_key

        if provider_api_key("openai"):
            choice = "openai"
        elif LocalEmbeddings().available:
            choice = "local"
        else:
            choice = "none"
    try:
        return make_provider(choice, s, cache=cache)
    except EmbeddingUnavailable as e:
        log.warning("embedding provider '%s' unavailable (%s); dense retrieval disabled", choice, e)
        return NoEmbeddings()


def provider_from_spec(spec: dict[str, Any] | None, settings: Any = None, *, cache: bool = True) -> EmbeddingProvider:
    """Recreate the provider an index was built with (vectors are only comparable within one model)."""
    if not spec or spec.get("provider") in (None, "none"):
        return NoEmbeddings()
    try:
        return make_provider(spec["provider"], settings, cache=cache, model=spec.get("model"))
    except EmbeddingUnavailable as e:
        log.warning("cannot recreate embedding provider %s (%s); dense retrieval disabled", spec, e)
        return NoEmbeddings()
