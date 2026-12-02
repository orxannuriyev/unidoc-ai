# Architecture Decisions (ADR log)

Format per entry: **Context** · **Decision** · **Alternatives** · **Evidence**. Newest integration
entries last. Numbers are measured on this machine unless marked otherwise.

---

## Foundation modules (WF1, recorded at integration on 2026-12-01)

### ADR-001 Synthetic dataset: simulate first, write messy files second
- **Context:** we need data whose answers are known exactly, with realistic mess (time zones, AZ headers, units, duplicates, partial master data, PDFs, prompt injection).
- **Decision:** `data/generator` simulates canonical truth (`sim.simulate`), then `writers.write_raw` renders it into per-system dialects and records every injected issue; `ground_truth/` (facts, scenarios, aliases, issues, conventions) is derived from the simulation, and `verify_ground_truth.py` re-derives every scriptable fact from the raw files with pandas only. A second variant (`heldout`) changes file names, formats, language (Russian), id schemes, sites, units and as-of.
- **Alternatives:** public datasets (no causal ground truth, licences unclear); hand-written fixtures (too small).
- **Evidence:** byte-identical regeneration; verifier 364/364 (demo) and 279/279 (heldout) scriptable facts. Known construction caveats (S1 shortage is searched-for, demand has stock feedback, stylized physics) are in DATA_MODEL.md.

### ADR-002 MTBF / MTTR definitions in the ground truth vs. the KPI engine
- **Context:** the generator defines MTBF on calendar time and MTTR as created→completed of corrective WOs; the KPI engine defines MTBF on line operating time (ISO 22400 style) and MTTR as time-to-restore from linked downtime.
- **Decision:** keep both. The KPI engine keeps the operational definitions (they are what a reliability engineer means). The end-to-end checker verifies the failure count through the KPI engine and applies the generator's calendar formula; MTTR is verified by SQL with the generator's formula. Every fact stores its formula.
- **Alternatives:** change the KPI engine to calendar MTBF (worse metric); add a second metric (not needed yet).
- **Evidence:** `tests/e2e_facts.py` `DEFINITION_NOTES`; 19/19 MTBF and 19/19 MTTR facts match on demo, 16/16 each on heldout.

### ADR-003 Ingestion: evidence-combining schema mapping, no silent merges
- **Context:** arbitrary files must land in the canonical model without per-dataset code.
- **Decision:** classify each source table by header (synonyms, fuzzy, qualifiers), value profile, id overlap with known masters (second pass once masters are loaded), optional embedding / LLM hooks (LLM capped at `needs_review`). Status `auto` ≥ 0.80, `needs_review` ≥ 0.55 (applied, flagged), else raw-only. Human overrides in `var/overrides.json` win.
- **Alternatives:** LLM-only mapping (non-deterministic, needs key); strict header dictionaries (brittle).
- **Evidence:** demo 18/18 tables, 129/129 columns; heldout 17/17 and 120/120 after ADR-012 (see there for the before numbers).

### ADR-004 `_source_row` is the physical row
- **Context:** citations must point to the row a human sees in Excel / an editor.
- **Decision:** physical 1-based row (Excel row, CSV start line, JSON/Parquet ordinal, JSONL line); `_record_id` suffixes `#<column>`, `#sensor:<measure>`, `#<table>`. Documented in canonical_schema.yaml and ARCHITECTURE.md §3.
- **Evidence:** lineage tests in `test_ingest_pipeline.py`; ground-truth evidence rows (`physical_row`) match.

### ADR-005 Naive timestamp policy
- **Decision:** header-declared tz > per-source override > build parameter > `settings.naive_timezone` (`NEXUS_NAIVE_TIMEZONE`) > the single site time zone in master data > UTC. Several different site time zones → UTC plus a warning (per-row site tz not implemented).
- **Evidence:** both datasets' local-month KPIs match (96 + 64 kpi_month facts).

### ADR-006 Entity resolution needs evidence; ambiguous stays pending
- **Decision:** auto only at score ≥ 0.85 with margin ≥ 0.08; ids, master aliases, names (with a small AZ/RU→EN equipment vocabulary), codes; row context (line/site) can resolve an ambiguous alias for that row only; cross-scheme code equivalence is only proposed. Ambiguous master aliases are recorded `pending`.
- **Evidence:** demo 63/63 seen aliases correct, 0 wrong merges; heldout 61/63 seen correct, 2 pending (safe misses), 0 wrong merges.

### ADR-007 Data-quality score is a transparent weighted formula
- **Decision:** `100 × (0.35 completeness + 0.30 validity + 0.20 uniqueness + 0.15 consistency)`; weights are a design choice, not calibrated.

### ADR-008 SQL safety: AST guard + sandboxed connection
- **Decision:** SQLGlot AST validation (single SELECT, catalog-checked tables/columns, function deny-list, join/depth/CTE limits, literal LIMIT) **and** read-only DuckDB connections with `enable_external_access=false, lock_configuration=true`. The connection config is the hard guarantee; the deny-list is defence in depth. `meta.document_chunks` is not exposed to generated SQL (untrusted text).
- **Alternatives:** function allow-list (too restrictive for analytics), regex filtering (unsafe).
- **Evidence:** 56 attack cases rejected, 16 legitimate queries accepted (`test_sql_guard.py`); the e2e checker runs ~200 analytic queries through the guard without a rejection.

### ADR-009 KPI engine: ratio of sums, prorated intervals, explicit assumptions
- **Decision:** components are aggregated as sums before division; interval facts are prorated by overlap with buckets; local-time buckets; every result carries formula, assumptions, coverage, missing inputs and record lineage. Financial inputs are never invented (missing ⇒ `insufficient`).
- **Evidence:** all KPI-path facts match on demo (366/366 overall) and heldout (280/281 overall).

### ADR-010 Documents: hybrid retrieval (BM25 + dense + RRF), reranker off by default
- **Decision:** heading-aware page-anchored chunks, verbatim text; BM25 with AZ stemming + multilingual MiniLM (local) or OpenAI embeddings; RRF fusion; corrective retrieval loop; injection detection labels chunks (`suspicious`), fenced as untrusted data in prompts. Reranker (bge-m3 int8) off: +MRR but −hit@5 and ~10 s/query on CPU.
- **Evidence:** documents team eval (16-doc corpus, small and self-written; hybrid hit@5 0.853 schema-glossary-only). Thresholds fitted on that set — not validated on held-out.

### ADR-011 Knowledge graph: ontology-driven NetworkX MultiDiGraph, pickled per version
- **Decision:** classes/relations declared in `ontology.yaml` (ISA-95 annotated), built only from canonical tables + unambiguous document mentions; derived DURING edges; provenance + locators on every edge; persistence by pickle in the platform's own version dir.
- **Evidence:** demo graph 17.4k nodes / 39k edges, 27 relation types (all declared except BACKUP_FOR, which the data does not contain); build ≈3 s.

### ADR-012 LLM provider: Responses API behind an internal interface (research)
- **Decision:** internal Message/ToolSpec/ToolCall/LLMResponse types; OpenAI via Responses API (`store=false`, encrypted reasoning replay); Chat Completions adapter for local servers. Config defaults moved to `gpt-6.1-terra` / `gpt-6.2-sol` / `gpt-6-luna` with per-role reasoning effort (gpt-5 family retires 2026-12-11).
- **Evidence:** RESEARCH.md (quotes confirmed from developer docs by the research agent; not re-verified at integration, no API key yet).

### ADR-013 Design tokens: single JSON source, contrast-gated
- **Decision:** `frontend/design/tokens.json` → generated CSS vars + Tailwind v4 theme; `build-tokens.mjs --check` gates 212 contrast pairs. Severity/evidence hues never appear inside categorical plots.

---

## Integration decisions (this session)

### ADR-014 Contract fixes and additive extensions
- **Context:** seven parallel modules raised overlapping contract requests.
- **Decision (accepted):**
  - canonical_schema.yaml: YAML `key:{` typo fixed; `derive_from` (failure ← corrective WO, product_batch ← MES run / LIMS, defect ← LIMS) and `fill_from` documented in the file header; `financial_parameter.scope` is polymorphic (`references_any`); `maintenance_work_order.status` gets an allowed vocabulary (open / in_progress / completed / cancelled, synonyms EN/AZ/RU); `sales_order.currency` added; notes that utility areas are lines with null nominal rate (option 2 of the data team) and that sensor limits are converted like readings.
  - ARCHITECTURE.md §3/§4/§5 updated (physical rows, extra meta tables/columns, extra relations + edge attrs, Responses API wording, evidence additions).
  - core/evidence.py (additive): `EvidenceRef.flags`, `conflicts_with`; `Finding.id`; `ChartSpec.annotations`, `point_evidence`; typed `TimelineEvent`, `ImpactStep`; `Answer.entities`, `time_window`. Document hits set `flags=["untrusted_instructions"]` when suspicious.
  - core/config.py: `models_dir` (shared model cache; tests use the repo cache instead of re-downloading 240 MB), `naive_timezone`, LLM model/effort settings, `embedding_dimensions`.
  - AppContext gains `sql_executor`.
- **Decision (declined / deferred):** renaming meta columns `column/row/distinct` (breaks consumers; quoting documented); `quality_inspection.line_id/product_id` (line/product come from batch genealogy and all LIMS facts match; LIMS line names therefore stay raw-only, 4 alias-truth entries unseen); generic `aliases` column on every entity (alias columns are already consumed as resolution evidence and stored in `meta.entity_aliases` with method `master_alias`); `sales_order.shipped_qty`, batch→order allocation, physical_asset (no data carries them); reranker settings (feature is off).
- **Evidence:** full backend suite passes (see DEVELOPMENT_STATUS.md for the run).

### ADR-015 Polymorphic references resolve after all candidate masters; containers beat contents
- **Context:** finance `scope` values ("BAK-LN01", "Baku") were left pending: (a) the table was resolved before line aliases were loaded; (b) "Baku" matched both the site and lines named "Baku …".
- **Decision:** dependency rank also follows `references_any`; when a value matches an entity and (no better) entities contained in it, the container wins ("Baku" → the site).
- **Alternatives:** hard-coding scope types per parameter (dataset-specific).
- **Evidence:** demo financial_param facts 5/6 → 6/6, downtime_cost and penalty facts match.

### ADR-016 Held-out generalization: multilingual vocabulary instead of per-dataset rules
- **Context:** first held-out build (no held-out-specific code): **tables 7/17, columns 50/119, aliases 1 correct / 25 wrong (passthrough ids) / 42 unseen, facts 40/281**. Root causes: Cyrillic text normalized to empty keys; no Russian vocabulary for headers, categories, units, evidence-column words, equipment names, financial parameter names; "№1" tokenized as "no 1"; footer row "Итого позиций:" loaded as an equipment row.
- **Decision (generic fixes):** Cyrillic transliteration in `ingest/text.transliterate` (all keys, slugs, codes); RU (and a few missing EN) synonyms in canonical_schema.yaml; RU category / unit / measure vocabularies; RU words for alias/name/location evidence columns (plus "text", the SAP name for equipment descriptions); RU→EN equipment vocabulary; number markers dropped from name tokens; footer detection for phrases starting with a summary word (never codes such as `SUM-LN01`); financial parameter vocabulary in the semantic layer (`financial_parameters`, used by the KPI engine and lookups); token equivalence `tip` = type.
- **Honesty note:** the RU vocabulary was written after seeing held-out failures, so the language axis of the held-out set is no longer blind. Ids, file names, sites and values are not referenced anywhere in `backend/nexus`. A blind language test needs a third variant (e.g. Turkish/Kazakh headers) or LLM/embedding mapping.
- **Evidence (after):** heldout tables 17/17, columns 120/120, aliases 61/63 seen correct, 0 wrong merges, 5 unseen; facts 280/281 (the miss: scope "Петропавловск" ≠ city "Petropavl" stays pending → PTR penalty parameter unavailable, the safe outcome). Demo unchanged at 366/366 after every change.

### ADR-017 Document mentions via documents.linking + document context
- **Decision:** `extract_mentions` uses `documents.linking` (separator/diacritic-tolerant) over ids, master aliases and names; terms are prefiltered by a substring test on the corpus (build stage went from 33 s to 0.6 s on demo); an ambiguous term is linked only if the same document mentions exactly one site/line of exactly one candidate (`alias_doc_context`), else skipped. Mentions feed MENTIONS edges and are attached to chunks so `SearchFilters(entity=...)` works.
- **Evidence:** generator-listed document mentions recovered: demo 12/18, heldout 10/15. Misses are manuals referring to equipment by model ("RSC-90") or by generic line words — no unique surface form.

### ADR-018 End-to-end tests against generated ground truth
- **Decision:** `tests/test_e2e_demo.py` (strict: 0 fact mismatches, 100 % tables, ≥98 % columns, 0 wrong merges) and `tests/test_e2e_heldout.py` (regression guards just below measured values). Facts are recomputed only through the KPI engine, the guarded SQL executor and document tables (`tests/e2e_facts.py`); mapping/alias accuracy in `tests/e2e_mapping.py`.
- **Evidence:** see DEVELOPMENT_STATUS.md.

---

## Review-fix decisions (generalization / lineage and security / reliability reviews)

### ADR-019 Event rows without a business key become graph nodes keyed by their lineage id
- **Context:** `build_nodes` skipped every row whose id column was NULL. Downtime logs often have no event-id column: the held-out graph had 0 DowntimeEvent nodes (1581 rows), the demo lost all 711 rows of one plant sheet; HAD_DOWNTIME / CAUSED_DOWNTIME / DURING were blind to those stoppages.
- **Decision:** ontology node mappings may declare `id_fallback` (here `_record_id`) for event/fact classes (ProductionRun, DowntimeEvent, Failure, MaintenanceWorkOrder, QualityInspection, Defect, SalesOrder). Such nodes carry `id_basis="_record_id"`; edge mappings from the SAME table whose endpoint is `{class, column: <id>}` use the same fallback. Master entities never fall back (NULL master ids stay in `coverage.null_ids`); fallback use is counted in `coverage.fallback_ids`. Node ids keep the `<Class>:<id>` contract.
- **Alternatives:** synthetic ids from source+row templates (same information, less traceable); dropping rows (status quo, silently blind).
- **Evidence:** e2e graph assertion "nodes == distinct non-duplicate rows (id, else record id)" for six event classes: demo DowntimeEvent 2405/2405, held-out 1581/1581 (was 0).

### ADR-020 MTTR: one stoppage counts once; explicit calculation basis
- **Context:** the downtime log is line-level; a utility failure that stops N lines has N rows with the same interval and MTTR summed them (demo SMQ-UT-CMP01 308 min vs 154 real; site MTTR +15.7 %). The fact checker hid this by recomputing MTTR in SQL.
- **Decision:** per failure, repair rows are merged as a union of half-open intervals (rows without a start time contribute at most their maximum, never a sum); coverage reports `failures_with_several_repair_rows` and `overlap_minutes_not_double_counted`. `KpiParams.basis` selects `time_to_restore` (default) | `wo_created_to_completed` | `wo_started_to_completed`. The e2e checker now validates the engine on the generator's basis (`wo_created_to_completed`), SQL kept as a cross-check.
- **Evidence:** demo SMQ-UT-CMP01 154 min, overall 145.0 min (was 167.7); mttr_hours facts via the engine: demo 19/19, held-out 16/16.

### ADR-021 MTBF without operating time is undefined, never 0
- **Decision:** a breakdown group (or scalar scope) whose lines have no production runs gets `value=None` with `undefined_reason`; at site level, failures on non-producing lines (utility areas) are counted against producing lines' operating time and an assumption says so. Calendar-time MTBF as an explicit basis is deferred (see known gaps).

### ADR-022 KPI reporting time zone follows the scope
- **Decision:** without an explicit time zone the engine uses the single site time zone of the scope (site / line / equipment filters pin the sites). If the scope spans several time zones it falls back to UTC with a warning and an assumption (previously silent). Per-row local bucketing across sites is deferred.

### ADR-023 SQL guard resolves CTE names by scope; executor bounds time and size end to end
- **Context:** a CTE defined in one subquery hid an unqualified system-view reference elsewhere (sqlite_master, duckdb_columns, pg_settings …) and skipped the FILE_ACCESS check; lineage gave each branch a full timeout (≈5×) and labelled failed lineage a "superset"; result cells/previews were unbounded (a 100 MB EvidenceRef).
- **Decision:** guard: an unqualified table is a CTE only if a WITH visible at that position defines it (owning query or ancestors; inside a CTE body only earlier CTEs, plus itself when RECURSIVE); otherwise it is checked as `main.<name>`. FILE_ACCESS runs before the CTE check; CTE names that shadow system objects or contain path characters are rejected. Executor: one deadline for query + all lineage branches (lineage skipped below `min_lineage_budget_s`); `LineageResult.status` ∈ complete | incomplete | failed | skipped | unsupported, surfaced as a warning ("NOT a complete list") instead of "superset"; strings clipped to 4000 chars (previews 500) with a marker; fetching stops at ~8 MB of delivered payload or 64 MB of raw fetched bytes; summary reports total time incl. lineage.
- **Deferred (contract):** DuckDB `memory_limit` / `threads` / `max_temp_directory_size` on read-only connections need a change to ARCHITECTURE §3 (`READONLY_CONFIG` may not gain keys) — filed as a contract change request.

### ADR-024 Smaller generic fixes from the reviews
- Entity resolution: a value with an extra identity token ("Mixer 4" vs the line's only "Mixer") scores `name_subset_extra_token` and is never lifted to auto by row context (pending at most).
- Document linking: alias separators never span line breaks or sentence periods (a dot is a separator only when glued to the next token or after an ≤3-letter abbreviation such as "No."); a number does not match the integer part of a decimal ("line 2.5 bar"); document context is anchored only by exact ids or site/line names, never by another name-only asset match.
- Polymorphic references (`financial_parameter.scope`): pending/unresolved values are NULL in the canonical column (original in `scope_raw`) and queued for review, like ordinary references.
- Readers: CSV field size limit raised (one 200 000-char cell no longer drops the file); nested JSON child tables carry `_child_index` next to `_parent_row` (row N = element N of `<sheet>[*]`).
- Prompt-injection signals: Russian patterns on a Cyrillic view (Latin look-alikes mapped back), DE/TR "ignore previous instructions", "note to the AI assistant", "earlier guidance no longer applies", de-punctuated view ("i-g-n-o-r-e", "ign.ore"), instructions inside HTML comments / hidden styles. Still a signal only; fencing + read-only tools remain the boundary.
- Uploads: the extension is split off before the stem is sanitised; Cyrillic stems are transliterated, stems without ASCII become `upload` ("файл.csv" → "fayl.csv", "名前.csv" → "upload.csv").

## ADR-031 — Dynamic measures instead of a growing KPI list (2026-12-02)
Governed KPIs stay for formulas with domain logic (OEE, MTBF, MTTR, ...). Every other quantitative question is answered from a measure catalog derived from the canonical schema's column types and units, executed only through the SQL guard with lineage. Unit algebra decides what may be summed, averaged or multiplied; temporal roles decide the basis (created vs completed, snapshot). Business distinctions (ordered value / shipped value / invoiced revenue / margin) are explicit and never interchanged; absent data (invoices) is a knowledge gap. Comparisons pick the previous period of the same kind with like-for-like coverage. Alternative rejected: adding predefined sales/finance KPIs — does not generalise to new datasets.
