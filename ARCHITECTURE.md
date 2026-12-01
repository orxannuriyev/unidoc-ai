# NexusFactory AI — Architecture

> Status: living document. Sections marked **CONTRACT** are binding interfaces between modules;
> change them only together with every consumer. See ARCHITECTURE_DECISIONS.md for rationale.

## 1. Big picture

```
 sources (CSV/XLSX/JSON/Parquet/PDF/MD)            ┌──────────── Agentic Orchestrator ────────────┐
        │                                          │ understand → resolve entities → plan          │
        ▼                                          │ → execute tools (parallel, bounded)           │
 Ingestion pipeline ──► raw.* tables (verbatim)    │ → verify claims → correct/retry → synthesize  │
   profile · DQ · schema-map · normalize           │ → abstain when evidence is insufficient       │
   units/time · entity resolution · lineage        └───────────────┬───────────────────────────────┘
        │                                                          │ tools (read-only)
        ▼                                                          ▼
 Warehouse version vN (DuckDB, immutable once published) ◄── SQL guard+executor · Text-to-SQL
   main.* canonical tables (+ _record_id lineage)         ◄── KPI / analytics / RCA / impact / sim
   meta.* sources, profiles, mappings, aliases, DQ        ◄── Knowledge graph vN (NetworkX, temporal)
        │                                                 ◄── Document index vN (BM25+dense+RRF+rerank)
        └── built together at publish ⇒ DB, graph and doc index are always the same version
```

Two orthogonal axes keep the system honest:
1. **Deterministic core, LLM at the edges.** Numbers come from SQL / Python analytics; the LLM
   plans, writes SQL (validated), and narrates. The verifier checks every number and citation
   in the narrative against tool outputs.
2. **Everything is evidence.** Every tool returns `EvidenceRef`s that resolve to original
   file/sheet/row/page (`nexus/core/evidence.py`).

## 2. Repository layout (CONTRACT)

```
backend/nexus/
  core/        config.py (Settings, env), evidence.py (EvidenceRef, Finding, ToolResult, Answer),
               tooling.py (@tool registry, run_tool, EvidenceLedger), audit.py, context.py (AppContext)
  storage/     warehouse.py — versioned DuckDB warehouses, read-only query connections
  ingest/      readers, profiling, quality, schema_mapping, normalize, entity_resolution,
               relationships, pipeline (build/publish a warehouse version)
  semantic/    canonical_schema.yaml (CONTRACT), ontology.yaml, semantic_layer.yaml, layer.py
  graph/       builder.py, store.py (IndustrialGraph), queries.py
  documents/   parser.py, chunker.py, embeddings.py, index.py (HybridIndex)
  sql/         guard.py (SQLGlot AST validation), executor.py, text2sql.py
  analytics/   kpi.py, anomaly.py, rca.py, impact.py, predictive.py, simulate.py, stats.py
  agent/       llm/ (provider abstraction), tools.py (registers all tools), planner.py,
               orchestrator.py, verifier.py, safety.py, memory.py
  reports/     pdf.py, excel.py
  api/         main.py (FastAPI app), routers/*
backend/tests/ pytest suites (unit + end-to-end on demo data)
data/generator synthetic dataset generator (+ held-out variant), data/demo, data/heldout
eval/          benchmark questions, runner, baselines, results
frontend/      Next.js app
```

## 3. Warehouse & lineage (CONTRACT)

* `var/warehouse/v{N}/warehouse.duckdb` — one immutable file per published version;
  `var/warehouse/CURRENT` holds the active version id. A build always re-ingests **all registered
  sources** (`var/sources.json`) deterministically, then the graph and document index for the same
  version are built, then `CURRENT` is switched atomically. ⇒ DB, KG and doc index never drift.
* Query connections: `duckdb.connect(path, read_only=True, config={"enable_external_access": False,
  "lock_configuration": True})` — generated SQL cannot read files, attach DBs or write.
* Schemas:
  * `raw.<source_slug>__<sheet_slug>` — verbatim source rows as text + `_source_row`.
  * `main.<canonical_table>` — tables from `semantic/canonical_schema.yaml`, typed + normalized,
    each row with `_record_id, _source_id, _source_file, _source_sheet, _source_row, _is_duplicate`,
    plus `<ref>_raw` (the reference value as written in the source) for every reference column.
    `_source_row` is the **physical 1-based row of the original file/sheet** (Excel row number, CSV
    text line on which the record starts, JSON array / Parquet record ordinal, JSONL line) — never a
    header-excluded data ordinal. `_record_id = "<source_id>:<sheet|->:<row>"` with suffixes
    `#<column>` (rows unpivoted from wide sensor tables), `#sensor:<measure>` (sensors derived from
    them) and `#<table>` (rows projected via `derive_from`, e.g. a failure derived from a corrective
    work order — same source row, same lineage).
    Rows from different sources describing the same fact are **not silently merged**; duplicates are
    flagged in `meta.quality_issues` and excluded via `_is_duplicate` boolean column where detected.
  * `meta.sources(source_id, file_name, kind, sha256, rows, sheets, ingested_at, synthetic BOOL)`
  * `meta.column_profiles(source_id, sheet, column, inferred_type, null_pct, distinct, examples, stats_json)`
  * `meta.column_mappings(source_id, sheet, source_column, canonical_table, canonical_column,
     method, score, status)` — status ∈ auto | confirmed | rejected | unmapped
  * `meta.entity_aliases(entity_type, alias, canonical_id, method, score, status, evidence)` —
     status ∈ auto (high confidence) | pending (needs human) | confirmed | rejected
  * `meta.quality_issues(source_id, sheet, row, column, issue_type, detail, severity)`
  * `meta.relationships(from_table, from_column, to_table, to_column, coverage, method)`
  * `meta.document_chunks(chunk_id, doc_id, source_file, page, section, lang, text, source_id, doc_title,
     doc_type, ordinal, kind, suspicious BOOL, injection_score)` — the contract columns first; extras may be ignored
  * `meta.document_mentions(chunk_id, doc_id, source_file, page, section, entity_type, entity_id, text, method, score)`
     — entity links used for MENTIONS edges (method ∈ exact_surface | alias_surface | alias_doc_context)
  * `meta.source_tables(source_id, sheet, raw_table, header_row, rows, columns, canonical_table, table_score,
     mapping_status, layout, completeness, validity, uniqueness, consistency, quality_score, notes)`
  * `meta.build_info(key, value)` (version, built_at, as_of, as_of_source, naive_timestamp_policy, counts, hooks, …).
     `as_of` is always written: explicit build parameter > settings.as_of > latest event timestamp (UTC).
  * Column names `"column"`, `"row"`, `"distinct"` in meta tables are reserved words: always quote them.
* Human decisions (mapping/alias confirmations) persist in `var/overrides.json` and are applied on
  every rebuild.
* Post-build hooks run against the staged DB before publishing (`ingest/pipeline.py`):
  `graph` → `graph/builder.build_graph(con, mentions)` saved into `v{N}/`; `doc_index` →
  `documents/index.build_index(chunks with entity mentions attached)` saved into `v{N}/doc_index/`.
  A failing hook is reported in `build_report.json` / `meta.build_info.hooks` and does not block the
  publish unless `strict_hooks=True`. `core/context.AppContext` loads `ctx.graph`, `ctx.doc_index`,
  `ctx.semantic` and `ctx.sql_executor` lazily for its pinned version.

## 4. Knowledge graph (CONTRACT)

`IndustrialGraph` wraps a `networkx.MultiDiGraph`. Node id = `"<Class>:<id>"` (e.g.
`Equipment:BKU-L1-CMP01`), attrs `{cls, id, label, props..., record_id}`. Edge attrs `{rel, valid_from,
valid_to, record_ids, source}`. Relations (see `semantic/ontology.yaml`): HAS_LINE, HAS_EQUIPMENT,
FEEDS, SUPPLIES_UTILITY, HAS_COMPONENT, HAS_SENSOR, HAD_DOWNTIME, HAD_FAILURE, ADDRESSED_BY (failure→WO),
CAUSED_DOWNTIME, RAN (line→run), PRODUCED (run→batch), OF_PRODUCT, INSPECTED_BY, HAS_DEFECT,
USES_MATERIAL_LOT, ORDERED (customer→order), FOR_PRODUCT, STOCKED_AS, OPERATED_BY, MENTIONS (doc chunk→entity),
and additionally HAS_SITE (Enterprise→Site), EMPLOYS (Site→Operator), BACKUP_FOR (Equipment→Equipment),
HAS_WORK_ORDER (Equipment→MaintenanceWorkOrder), PRODUCED_ON (ProductBatch→ProductionLine),
HAS_CHUNK (Document→DocumentChunk) and the derived DURING (DowntimeEvent/Failure→ProductionRun on the same
line, overlapping in time). Extra edge attrs: `table, tables, derived, rule, verified, provenance`.
MENTIONS edges go from `DocumentChunk:<chunk_id>`, carry `source="document"` and `verified=False`.
Built deterministically from validated canonical tables; LLM-extracted edges (if ever added) carry
`source="llm"` and are never treated as verified.

## 5. Agent engine

Single controlled orchestrator (bounded state machine), not a swarm. Modes:
* **llm** — provider-independent client (`agent/llm/`, internal Message/ToolSpec/ToolCall/LLMResponse types).
  OpenAI is primary through the **Responses API** (strict tools / JSON schema, `store=false`, encrypted
  reasoning items replayed between tool turns — current OpenAI models do not support tool calling with
  reasoning through Chat Completions). A Chat Completions adapter remains for `openai_compatible` local servers.
* **offline** — deterministic semantic router (intent + entity + time parsing → tool plan templates
  driven by the semantic layer). Used when no API key / provider failure; clearly labeled in UI.
Verification: numbers and `[E#]` citations in the narrative must match tool outputs; unsupported
claims are downgraded to *inferred* or removed; insufficient evidence ⇒ abstain.

## 5b. Evidence contract additions (CONTRACT, `core/evidence.py`, all optional / backward compatible)

`EvidenceRef.flags` (e.g. `untrusted_instructions` on suspicious document chunks) and `conflicts_with`;
`Finding.id` (stable claim id `F3`); `ChartSpec.annotations` + `point_evidence`; typed
`Answer.timeline: list[TimelineEvent]`, `Answer.impact_chain: list[ImpactStep]` (realized vs potential,
`missing_inputs` for unknown magnitudes); `Answer.entities` (graph node ids) and `Answer.time_window`.

## 6. API (CONTRACT, prefix `/api`)

Defined in WF2; see `backend/nexus/api/`. SSE streaming for `/api/copilot/ask`.
