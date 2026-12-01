"""Shared fixture for the agent / router / verifier tests: a SMALL warehouse built from the messy
ingestion fixtures (tests/fixtures/ingest/build_fixtures.py) with the production pipeline and the
default post-build hooks (knowledge graph + document index, no dense embeddings, no network).

Other test modules import ``fixture_ctx`` from here (session scope => built once per run).
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from nexus.core.config import Settings
from nexus.core.context import AppContext

FX_AS_OF = "2024-03-31T00:00:00"


def _load_fx():
    spec = importlib.util.spec_from_file_location(
        "agent_ingest_fx", Path(__file__).parent / "fixtures" / "ingest" / "build_fixtures.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def build_fixture_ctx(root: Path) -> AppContext:
    from nexus.ingest.pipeline import build_warehouse
    from nexus.storage.sources import SourceRegistry

    fx = _load_fx()
    fx.build(root / "raw")
    s = Settings(data_dir=root / "var", embedding_provider="none", llm_provider="none")
    for p in (s.data_dir, s.warehouse_dir, s.uploads_dir, s.index_dir):
        p.mkdir(parents=True, exist_ok=True)
    SourceRegistry(Path(s.data_dir) / "sources.json").register_directory(root / "raw", origin="demo")
    report = build_warehouse(settings=s, as_of=FX_AS_OF, actor="agent-tests")
    assert report.published, report
    return AppContext(s)


@pytest.fixture(scope="session")
def fixture_ctx(tmp_path_factory) -> AppContext:
    return build_fixture_ctx(tmp_path_factory.mktemp("agent_fx"))


def test_fixture_warehouse_has_graph_and_documents(fixture_ctx):
    assert fixture_ctx.version
    assert fixture_ctx.graph is not None, fixture_ctx.load_errors
    assert fixture_ctx.doc_index is not None, fixture_ctx.load_errors
    con = fixture_ctx.connect()
    try:
        assert con.execute("SELECT count(*) FROM main.downtime_event").fetchone()[0] > 0
    finally:
        con.close()
