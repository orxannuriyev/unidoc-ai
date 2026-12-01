"""Real local multilingual embedding model (fastembed MiniLM). Skipped when the model is not
cached under settings.data_dir/models (no network download inside the test-suite)."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from nexus.core.config import get_settings
from nexus.documents.embeddings import DEFAULT_LOCAL_MODEL, LocalEmbeddings
from nexus.documents.index import HybridIndex
from nexus.documents.parser import parse_document

FIX = Path(__file__).parent / "fixtures" / "docs"
MODELS = Path(get_settings().data_dir) / "models"
_cached = any(MODELS.glob("models--*paraphrase-multilingual-MiniLM-L12-v2*"))

pytestmark = pytest.mark.skipif(not _cached, reason="local embedding model not cached (var/models)")


@pytest.fixture(scope="module")
def emb() -> LocalEmbeddings:
    return LocalEmbeddings(DEFAULT_LOCAL_MODEL, cache_dir=MODELS)


def test_local_vectors_normalised_and_cross_lingual(emb: LocalEmbeddings):
    v = emb.embed_documents([
        "The pump bearing temperature is too high.",
        "Nasosun podşipnik temperaturu çox yüksəkdir.",
        "The customer ordered five hundred bottles.",
    ])
    assert v.shape == (3, 384)
    assert np.allclose(np.linalg.norm(v, axis=1), 1.0, atol=1e-5)
    assert float(v[0] @ v[1]) > float(v[0] @ v[2]) + 0.2  # AZ translation closer than unrelated EN


def test_dense_only_cross_lingual_retrieval(emb: LocalEmbeddings):
    chunks = []
    for name in ("centrifugal_pump_P200_manual.pdf", "kompressor_CMP07_insident_hesabati.pdf", "sop_lockout_tagout.md",
                 "quality_notes_filling_L1.txt"):
        chunks += parse_document(FIX / name, name)
    idx = HybridIndex.build(chunks, embedder=emb)
    assert idx.has_dense and idx._dense is not None and idx._dense.shape[0] >= len(chunks)  # multi-window
    hits = idx.search("kompressorun dayanmasının səbəbi", k=3, mode="dense")
    assert hits[0].chunk.source_file == "kompressor_CMP07_insident_hesabati.pdf"
    hits = idx.search("why did the compressor stop", k=3, mode="dense")
    assert hits[0].chunk.source_file == "kompressor_CMP07_insident_hesabati.pdf"  # EN query -> AZ document
