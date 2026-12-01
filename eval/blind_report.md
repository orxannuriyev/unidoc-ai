# Blind generalization test: report (2026-12-01)

> **Keep this set blind.** Do not copy words from `data/blind/` (headers, values, file names,
> ids, document text) into synonym lists, `_AZ_EN_WORDS`, `semantic_layer.yaml`, tests or code.
> This report describes failures by **category** on purpose and lists no verbatim headers.
> Fix the mechanisms below, then re-measure with
> `cd backend && ../.venv/bin/python ../data/blind/measure_blind.py --out ../data/blind/measurement/<date>.json`.
> If a fix needs a word list, take it from general language resources, never from this dataset.

## 1. What was tested

The held-out set no longer works as a blind test: its headers and vocabulary leaked into the synonym lists (see DEVELOPMENT_STATUS.md). So we built a third variant, `blind`, in `data/generator/variants/blind.py` and `blind_docs.py`. Nobody tuned the backend against it. The variant was generated and then measured. No backend code was changed for it.

| Axis | demo | held-out | **blind** |
|---|---|---|---|
| Industry | packaging / food | dairy | automotive body parts (stamping presses, robotic spot welding) |
| Header languages | EN / AZ | RU / EN | **German** (including SAP technical field codes), **Turkish**, English camelCase |
| Id formats | `BKU-L1-CMP01` | 6-digit numeric | dotted functional locations, 8-digit SAP equipment numbers as an extra column, dashed material numbers |
| Layouts | title row, parquet, JSON | footer row, JSONL | **2-row XLSX header** (group band over ambiguous sub-headers), **CSV with a unit row under the header and a footer**, **one combined downtime + work-order CSV** (record-type column), **JSON records 3 levels deep with fields nested up to 4 levels** |
| Units / time | °F, epoch ms, UTC+4 | psi, UTC+5 | **MPa**, `GMT+03:00` in headers, Excel local times `(UTC+3)`, ISO `Z` |
| Documents | EN / AZ | EN / RU | **DE / TR / EN** (8D report, Turkish incident report and shift log, German manual and SOP, Turkish bulletin with a TR+DE prompt injection) |

The ground truth uses the same formats as demo. It has 241 facts, 52 alias truths, 42 data issues and 8 scenarios: a utility outage, a hydraulic seal failure contradicted by the 8D report, a recurring failure, a coil-lot defect spike, a bottleneck, missing data and an ambiguous alias at two plants. `verify_ground_truth.py` recomputes it from the raw files: **239 ok, 0 mismatch, 2 not scriptable**. The generator hooks this needed are generic and opt-in. `demo` and `heldout` regenerate byte-identically: all 56 files were compared by SHA-256.

**Method.** We used the real pipeline (`tests/e2e_support.build_dataset`, default hooks: graph and doc index) in a temporary data dir, and the generic helpers `tests/e2e_mapping` and `tests/e2e_facts.FactChecker`. There are three conditions:

1. **automatic**: the product as shipped, with no human input.
2. **reviewed mapping**: a simulated reviewer confirms every table and column mapping of the ground truth through the product's own decision store (`overrides.json`, the review-queue mechanism). A stacked CSV can only be confirmed as ONE table. Aliases, units, time zones and value vocabularies are still under test.
3. **reviewed mapping + alias queue**: the reviewer also confirms every alias that the system itself put into the pending queue, when the truth has a single answer. Ambiguous aliases stay pending.

Conditions 2 and 3 are upper bounds that need human work: 16 table and 106 column confirmations, then 34 alias confirmations. Their job is to separate vocabulary failures from downstream failures.

## 2. Results

| Metric | automatic | reviewed mapping | + reviewed alias queue |
|---|---|---|---|
| Table mapping | **1 / 17** (5.9 %) | 16 / 17 | 16 / 17 |
| Column mapping | **4 / 120** (3.3 %) | 106 / 120 | 106 / 120 |
| … header is an exact name/synonym of its target | 0 / 1 | 0 / 1 | 0 / 1 |
| … header is not a synonym | 4 / 119 | 106 / 119 | 106 / 119 |
| Aliases: correct / pending-but-resolvable / not seen / **wrong** | 1 / 0 / 51 / **0** | 8 / 34 / 10 / **0** | 42 / 0 / 10 / **0** |
| `meta.entity_aliases` auto / pending / confirmed | none | 9 / 39 / 0 | 9 / 2 / 34 |
| Ground-truth facts matched | **4 / 241** (3 of them only match because data is missing, see note) | 55 / 241 | **151 / 241** |
| Document mentions recovered | 0 / 13 | 8 / 13 | 8 / 13 |
| Prompt-injection doc flagged (TR + DE text) | yes, 0 false flags | yes | yes |
| Contradicting document value found | yes | yes | yes |
| Exact duplicates flagged in canonical tables | 0 / 4 (tables not mapped; 4 raw `duplicate_row` issues) | 4 / 4 | 4 / 4 |
| Build time (graph + doc index) | 22.5 s | rebuild 10.3 s | rebuild 12.2 s |

Notes:
* Only one header in 120 normalizes to an existing synonym, and it is one of the leaked held-out synonyms. **119 / 120 blind headers are outside the vocabulary**, so the automatic numbers measure generalization beyond the vocabulary. They are not regression numbers.
* Automatic facts: 3 of the 4 matches only pass because the data is absent. Two financial facts expect "unavailable", and one fact expects "snapshot missing" when the whole inventory table is missing. **Only 1 / 241 is a real match**: a value stated in a document.
* **0 wrong alias merges in every condition**: the safety property holds. The ambiguous plant-floor alias stayed pending in all conditions.
* The build reports every source as `ok` with **no build warning**, even though 16 of 17 tables went to raw-only. The only signal is `mapping_status = unmapped` in `meta.source_tables`.

What worked once mapping was given: header detection under 1-2 title rows and under the group band (the correct sub-header row was chosen); `GMT+03:00` and `(UTC+3)` header offsets; ISO `Z`; site time zone for plain dates; decimal comma with `;`; **MPa → bar (4 296 readings)**; sentinel removal; duplicates; deep JSON flattening (records found at depth 3); the footer row of the Turkish CSV; Turkish/German injection detection. After the alias review, every KPI, OEE, scrap, defect, inventory, order, penalty, sensor, lost-output and margin fact matched.

## 3. Failure causes (categorized) and generic improvement proposals

The facts still failing after full review are attributed below: 54 + 29 + 7 = 90 of 90. The categories before that point explain the gap from 4 to 55 to 151.

### C1. Header vocabulary: unknown language, SAP field codes, camelCase abbreviations (the main cause)
* **Evidence:** 16 / 17 tables fell below the table threshold, with scores 0.04 – 0.39. The one table that mapped is an English camelCase CRM table. Two other English camelCase tables did not map: the historian, with domain abbreviations, and the deeply nested JSON with German camelCase keys. German words, German SAP technical field codes and Turkish words scored near zero. Table scoring needs header evidence. Value profiles alone (timestamps, id-like columns, numeric measures) never got a table above the threshold, even for a long-format historian table.
* **Proposals (generic):**
  1. Wire the hooks that already exist. `embed_fn` can use the multilingual MiniLM model already cached in `var/models` (offline) to score header text against canonical column descriptions and synonyms. `llm_mapper` (when a key exists) can map header + sample values + canonical descriptions to strict JSON. Treat both as evidence, never as auto-accept on their own.
  2. Give **content evidence** a real weight in table scoring: id overlap between columns of different sheets and files (a column whose values are the targets of another column's references is a master key), timestamp and duration pairs, long-format "id + timestamp + value + unit" shapes, enum cardinality. Let content-only evidence produce `needs_review` candidates instead of "raw only".
  3. Split dotted JSON paths and camelCase into tokens, and score the last segment together with its parent segments as separate evidence. Do not score the whole path as one string.
  4. If any word lists are extended, use language-general resources (EN/DE/TR/RU/AZ dictionaries of business terms, general ERP field glossaries) and **never** this dataset.

### C2. No review path for tables below the threshold (product gap)
* **Evidence:** unmapped tables get no candidates, no queue item and no build warning. A reviewer sees nothing to confirm. In this test the oracle had to know the answers.
* **Proposal:** always store the top 3 table candidates with scores and reasons in `meta.source_tables`. Put them in the review queue. Add a build warning such as "N of M tables kept raw-only".

### C3. Stacked record types in one file (54 residual facts)
* **Evidence:** the combined downtime + work-order export can only become one canonical table. All work-order rows became downtime rows with an empty line and duration. The work-order table and the derived failure table stayed empty: failure count, MTBF, MTTR, recurring failures and missing completion times all failed (54 facts). This also left 14 columns and 1 table wrong in the reviewed conditions, and the review mechanism cannot express a split.
* **Proposal:** detect a low-cardinality discriminator column whose values split the rows into groups with (nearly) disjoint non-null column sets. Split those groups into virtual sub-tables (`<sheet>#<value>`) before mapping. Add a `table_splits` override kind so a reviewer can declare or confirm the split.

### C4. Category and code values in other languages (29 residual facts + quality noise)
* **Evidence:** planned/unplanned flags, sensor measure names, inspection verdicts, dependency types and order-type and status codes were kept as written (674 `unrecognized_category` issues). Every planned/unplanned filter then returns 0: monthly and daily downtime by category, and top downtime asset (29 facts). The review mechanism has **no way to map values**: the `Overrides` model has no value-mapping kind, so even a willing reviewer cannot fix this without code.
* **Proposal:** add a `value_mappings` override kind (source column, raw value → canonical enum) and show unrecognized categories in the review queue grouped by column. Suggest values through multilingual embeddings or the LLM, and through statistics. Examples: a two-valued flag where one value co-occurs with preventive work orders or scheduled PM windows; verdict values whose share matches the pass/fail rates of the defect quantities.

### C5. Financial parameter labels (7 residual facts)
* **Evidence:** the labels for downtime cost per hour and contract penalty in another language did not match the semantic layer's `financial_parameters` vocabulary. Downtime cost and penalty were reported unavailable, which is the safe answer but a miss.
* **Proposal:** use the same `value_mappings` review path. Use the parameter's unit as evidence: currency/h means cost per hour, %/day means penalty. Add embedding or LLM suggestions.

### C6. Alias evidence in columns that have no canonical home (main cause of 55 → 151)
* **Evidence:**
  * The line master's "other codes" column has no canonical column (`line` has no `aliases`). Alias-evidence columns are only recognized by header words, so a confirmed table mapping cannot mark the column. The MES line codes therefore stayed unresolved, and every production run had `line_id = NULL`.
  * The equipment master carries the CMMS equipment number as an extra id column. It has no canonical home and no content-based use, so all 24 equipment numbers used by the PM export were left pending.
  * The staff site names were left pending too.
  * The system queued all of these safely (0 wrong), but it needed 34 manual confirmations.
* **Proposals:**
  1. Let a reviewer mark any master column as an *alias list* or an *alternate key*, through an override that targets `__aliases` or a new `alternate_keys` kind.
  2. Detect both from content. A unique, id-like extra column in a master table whose values occur as references in other sources is an alternate key: auto when the match is 1:1 and unique, else pending. A column of separator-delimited lists whose tokens occur as references elsewhere is an alias list.
  3. Batch confirmation in the queue: one confirmation per column pattern instead of one per alias.

### C7. Header layout: unit row, unknown footer word, group band
* **Evidence:**
  * The unit row under the CSV header was loaded as a record: one empty inspection row and 2 `unparseable_value` issues.
  * The German footer row of the equipment sheet was loaded as an **equipment record**: 25 rows instead of 24.
  * The two-row XLSX header was located correctly, but the group band was dropped. The sub-headers are ambiguous without it (duration vs quantity "plan / actual"), which costs mapping evidence.
* **Proposals:**
  1. Unit-row detection: treat a row right under the header as units, not as a record, when its cells are unit tokens or format masks, its key column is empty, and the data rows below are dense. Feed it to `unit_from_header`.
  2. Footer detection by structure instead of summary words: a trailing row whose key cell breaks the column's value pattern, that is mostly empty, and that holds a count equal to the number of data rows (or only numbers) is a summary row.
  3. Multi-row headers: join the group label with the sub-header ("<group> <sub>") for matching, and keep the sub-header as the display name.

### C8. Bug: summary rows still register entity ids, which gives false document links
* **Evidence:** the Turkish CSV's footer row is correctly excluded from canonical data (`summary_row`). Its first cell is still registered as a known id for `quality_inspection`, and the linker then linked an ordinary word in a Turkish document to that "entity" (a false MENTIONS edge). The cause is the known-id pass in `ingest/pipeline.py`, which iterates every source row with `resolver.add_entity(...)` and does not skip `SourceTable.summary_rows`.
* **Proposal:** skip summary rows (and rows rejected later) in the known-id pass. Add a regression test with a footer word that also occurs in a document.

### C9. Documents
* **Evidence:** 8 / 13 expected mentions were recovered once master data was mapped, and 0 / 13 in automatic mode, because there are no entities without mapped masters. The misses:
  * 4 in manuals that name assets only by model series (known gap);
  * 1 shift-log mention of the ambiguous alias. Its only context anchors are a line code (a line alias) and the plant code in the file name, and the context rule accepts ids or site/line anchors but not line aliases.
* **Proposals:** link manuals to equipment through the registry's model column (as candidates, `verified=False`). Accept line and site aliases, and plant codes in the document title or file name, as context anchors.

### C10. Evaluation tooling
* `tests/e2e_mapping.mapping_accuracy` matches the conventions path (`<subdir>/<file>`) against `meta.sources.file_name`, which is the bare file name. Files in subfolders are **silently left out** of table and column accuracy (the nested JSON here). `measure_blind.py` works around this. The helper should normalize the name.
* In the product, two uploads with the same base name in different folders cannot be told apart by `meta.sources.file_name` alone.

## 4. Honesty notes

* The dataset was designed for realism, not to hit or avoid specific code paths. Its author (same session) did read parts of the reader and mapping code while preparing the measurement. Two footer phrases had already been chosen before the reader's summary-word list was seen. One of them happens to be in the list and was detected; the other is not in the list and was not detected. The one exact-synonym header is a natural abbreviation that coincides with a leaked held-out synonym.
* Conditions 2 and 3 use ground truth as the "reviewer". They show what the downstream pipeline can do. They are **not** product numbers.
* Facts are recomputed only through the KPI engine, the guarded SQL executor and the document tables (`tests/e2e_facts`). No fact was tuned. The full per-fact, per-column and per-document output is in `data/blind/measurement/blind_2026-12-01.json`. It contains blind vocabulary, so do not use it as a word source.
