"""Embedding providers: OpenAI path (mocked, no network), disk cache, provider selection."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from nexus.documents import embeddings as E


class FakeEmbeddingsAPI:
    """Mimics ``client.embeddings.create`` of the OpenAI SDK."""

    def __init__(self, fail_times: int = 0, status: int | None = None, dim: int = 8) -> None:
        self.calls: list[dict] = []
        self.fail_times = fail_times
        self.status = status
        self.dim = dim

    def create(self, **kw):
        self.calls.append(kw)
        if self.fail_times > 0:
            self.fail_times -= 1
            err = RuntimeError("transient")
            if self.status is not None:
                err.status_code = self.status  # type: ignore[attr-defined]
            raise err
        data = []
        # return out of order to check index-based re-ordering
        for i, t in reversed(list(enumerate(kw["input"]))):
            v = [float(len(t))] + [float(i + 1)] * (self.dim - 1)
            data.append(SimpleNamespace(index=i, embedding=v))
        return SimpleNamespace(data=data)


def _client(api: FakeEmbeddingsAPI):
    return SimpleNamespace(embeddings=api)


def test_openai_batching_order_and_normalisation():
    api = FakeEmbeddingsAPI()
    emb = E.OpenAIEmbeddings("text-embedding-3-small", client=_client(api), batch_size=2)
    out = emb.embed_documents(["a", "bb", "ccc", ""])
    assert out.shape == (4, 8) and out.dtype == np.float32
    assert len(api.calls) == 2 and all(c["model"] == "text-embedding-3-small" for c in api.calls)
    assert np.allclose(np.linalg.norm(out, axis=1), 1.0)
    # order preserved although the fake API answers in reverse
    raw0 = np.array([1.0] + [1.0] * 7)
    assert np.allclose(out[0], raw0 / np.linalg.norm(raw0))
    assert api.calls[1]["input"][1] == " "  # empty text replaced
    assert emb.model_id == "openai:text-embedding-3-small" and emb.max_input_tokens == 8191


def test_openai_retries_transient_errors():
    api = FakeEmbeddingsAPI(fail_times=2)
    sleeps: list[float] = []
    emb = E.OpenAIEmbeddings(client=_client(api), max_retries=3, sleep=sleeps.append)
    v = emb.embed_query("pump")
    assert v.shape == (8,)
    assert len(api.calls) == 3 and sleeps == [0.5, 1.0]


def test_openai_does_not_retry_auth_errors():
    api = FakeEmbeddingsAPI(fail_times=5, status=401)
    emb = E.OpenAIEmbeddings(client=_client(api), max_retries=3, sleep=lambda s: None)
    with pytest.raises(E.EmbeddingUnavailable):
        emb.embed_query("pump")
    assert len(api.calls) == 1


def test_openai_requires_key_without_client():
    with pytest.raises(E.EmbeddingUnavailable):
        E.OpenAIEmbeddings(api_key=None)


def test_openai_dimensions_parameter_passed():
    api = FakeEmbeddingsAPI()
    E.OpenAIEmbeddings(client=_client(api), dimensions=256).embed_query("x")
    assert api.calls[0]["dimensions"] == 256


def test_cache_avoids_recomputation(tmp_path: Path):
    api = FakeEmbeddingsAPI()
    inner = E.OpenAIEmbeddings(client=_client(api))
    cached = E.CachedEmbeddings(inner, tmp_path / "c.sqlite")
    a = cached.embed_documents(["x", "y", "x"])
    assert len(api.calls) == 1 and api.calls[0]["input"] == ["x", "y"]  # de-duplicated
    b = cached.embed_documents(["y", "x"])
    assert len(api.calls) == 1  # all from cache
    assert np.allclose(a[1], b[0]) and np.allclose(a[0], b[1])
    # persistent across instances, keyed by model
    again = E.CachedEmbeddings(E.OpenAIEmbeddings(client=_client(api)), tmp_path / "c.sqlite")
    again.embed_documents(["x"])
    assert len(api.calls) == 1
    other = E.CachedEmbeddings(E.OpenAIEmbeddings("text-embedding-3-large", client=_client(api)), tmp_path / "c.sqlite")
    other.embed_documents(["x"])
    assert len(api.calls) == 2


def test_no_embeddings_is_unavailable():
    n = E.NoEmbeddings()
    assert not n.available
    with pytest.raises(E.EmbeddingUnavailable):
        n.embed_documents(["x"])


def _settings(tmp_path: Path, provider: str = "auto") -> SimpleNamespace:
    return SimpleNamespace(data_dir=tmp_path, embedding_provider=provider, embedding_model="text-embedding-3-small",
                           local_embedding_model=E.DEFAULT_LOCAL_MODEL, llm_provider="openai", llm_base_url=None,
                           llm_timeout_s=5.0, llm_max_retries=1)


def test_auto_prefers_openai_when_key_present(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-not-a-real-key")
    p = E.get_embedding_provider(_settings(tmp_path))
    assert p.provider == "openai" and isinstance(p, E.CachedEmbeddings)
    assert isinstance(p.inner, E.OpenAIEmbeddings)


def test_auto_falls_back_to_local_without_key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OPENAI_API_KEY", "")
    import nexus.core.config as cfg

    monkeypatch.setattr(cfg, "provider_api_key", lambda provider: None)
    p = E.get_embedding_provider(_settings(tmp_path))
    assert p.provider == "local"
    assert isinstance(p.inner, E.LocalEmbeddings)  # type: ignore[attr-defined]
    assert p.inner.cache_dir == tmp_path / "models"  # type: ignore[attr-defined]


def test_explicit_none_and_spec_roundtrip(tmp_path: Path):
    assert isinstance(E.get_embedding_provider(_settings(tmp_path, "none")), E.NoEmbeddings)
    assert isinstance(E.provider_from_spec(None, _settings(tmp_path)), E.NoEmbeddings)
    p = E.provider_from_spec({"provider": "local", "model": E.DEFAULT_LOCAL_MODEL}, _settings(tmp_path), cache=False)
    assert isinstance(p, E.LocalEmbeddings) and p.model == E.DEFAULT_LOCAL_MODEL


def test_openai_spec_without_key_degrades(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import nexus.core.config as cfg

    monkeypatch.setattr(cfg, "provider_api_key", lambda provider: None)
    p = E.provider_from_spec({"provider": "openai", "model": "text-embedding-3-small"}, _settings(tmp_path))
    assert isinstance(p, E.NoEmbeddings)
