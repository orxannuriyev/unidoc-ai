"""Document intelligence: structure-aware parsing, page-faithful chunking, hybrid retrieval.

Public entry points (import from the submodules to keep this package import cheap):

* ``parser.parse_document(path, source_id) -> list[Chunk]`` / ``parser.extract_document``
* ``chunker.chunk_document(parsed, ChunkConfig())``
* ``embeddings.get_embedding_provider(settings)`` (OpenAI | local fastembed | none)
* ``index.build_index(chunks, out_dir, ...)``, ``index.HybridIndex.load(out_dir)``,
  ``HybridIndex.search / retrieve / assess``, ``index.hit_to_evidence``
* ``linking.link_mentions(chunks, alias_index)``
* ``glossary.default_industrial_glossary()`` / ``glossary_from_canonical_schema()``
* ``pipeline.build_document_index(...)`` / ``pipeline.search_to_tool_result(...)``
* ``eval_retrieval`` — measured retrieval benchmark (``python -m nexus.documents.eval_retrieval``)
"""
