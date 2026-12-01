# NexusFactory AI — REST API

FastAPI app: `backend/nexus/api/main.py` (`create_app(settings)`; module-level `app`).
Run: `cd backend && ../.venv/bin/python -m uvicorn nexus.api.main:app --port 8000`
(the venv has no `uvicorn` script; `python -m uvicorn` works). Interactive docs: `GET /api/docs`,
schema: `GET /api/openapi.json`.

All routes live under **`/api`**. JSON in, JSON out, except file downloads (reports, original
documents, page images) and the SSE stream. Example payloads are abbreviated (`"..."`) and their
values are illustrative, taken from the synthetic fixture / demo datasets.

## Conventions

| Topic | Behaviour |
|---|---|
| CORS | `http://localhost:3000` and `http://127.0.0.1:3000`; methods GET/POST/DELETE; exposes `X-Request-ID`, `Content-Disposition`, `Location`. CORS headers are on error responses too. |
| Request id | Send `X-Request-ID` (8–64 chars `[A-Za-z0-9_-]`) or one is generated. It is echoed in the response header, in every error body and in the JSON server log. |
| Actor | No authentication in this build (single-tenant demo). `X-User` is a self-declared label (sanitised to `[A-Za-z0-9_.@-]`, ≤ 64) written to the audit log; default `anonymous`. |
| Errors | Always `{"error": {"code", "message", "detail", "request_id"}}`. Internals (stack traces, server paths) are never returned. |
| Body limits | Enforced while the body streams (Content-Length *and* chunked): uploads `upload_max_mb` (+1 MB multipart framing, default 200 MB), everything else 2 MB → `413 payload_too_large`. |
| Warehouse version | Read endpoints use the CURRENT version, pinned per request (one context per version, so a rebuild never mixes data mid-request). Many accept `?version=vN` (validated, `400 invalid_version` / `404 unknown_version`). Every payload echoes `warehouse_version`. |
| No warehouse yet | Endpoints that need data return `409 no_warehouse`. |
| NaN / Infinity | Serialised as `null`. |
| Numbers | Never computed in the API layer: KPI values come from the KPI engine, lists from fixed read-only SQL over canonical tables, investigation numbers from the orchestrator's tools. Insufficient inputs are reported (`status: "insufficient"`, `missing_inputs`), never zero-filled. |
| Audit | Hash-chained JSONL (`<data_dir>/audit.jsonl`): `upload`, `upload.rejected`, `source.delete`, `source.register_demo`, `build.requested`, `warehouse.build`, `mapping.override`, `alias.confirm`, `alias.reject`, `copilot.ask`, `copilot.error`, `conversation.delete`, `report.generate`. |

Common error codes: `invalid_request` (422, `detail` = list of `{loc,msg,type}`), `not_found` (404),
`no_warehouse` (409), `payload_too_large` (413), `upload_rejected` (400/413/415), `invalid_params` (422),
`tool_unavailable` / `copilot_unavailable` / `graph_unavailable` (503), `internal_error` (500).

```json
{"error": {"code": "no_warehouse", "message": "no published warehouse version yet: register sources and run a build (POST /api/sources/demo, then POST /api/build)", "detail": null, "request_id": "9d609e6fd76fa001"}}
```

---

## System

### `GET /api/health`
Liveness only. `{"status": "ok", "api_version": "1.0"}`

### `GET /api/status`
```json
{
  "warehouse": {"version": "v1", "versions": ["v1"], "ready": true, "as_of": "2024-03-31T00:00:00",
                "as_of_source": "build parameter", "built_at": "2026-12-01T17:16:44", "built_by": "system",
                "counts": {"equipment": 5, "downtime_event": 9, "...": 0},
                "hooks": {"graph": {"status": "ok", "nodes": 36, "edges": 41}, "doc_index": {"status": "ok"}},
                "naive_timestamp_policy": "naive timestamps interpreted as Asia/Baku ...",
                "sources": 10, "pending_aliases": 1, "quality_issues": 22, "documents": 1, "document_chunks": 1},
  "llm": {"provider": "openai", "available": false, "api_key_present": false, "default_mode": "offline",
          "models": {"default": "gpt-6.1-terra", "strong": "gpt-6.2-sol", "fast": "gpt-6-luna"}, "error": null},
  "jobs": {"active_build": null},
  "graph": {"loaded": true, "nodes": 36, "edges": 41},
  "doc_index": {"loaded": true, "error": null},
  "synthetic": true, "synthetic_sources": ["downtime_log_csv", "..."], "data_dir": null
}
```
Without a warehouse: `warehouse.ready=false`, `version=null`, plus a `message` with the next steps.

### `GET /api/tools`
Catalog of registered agent tools: `{"tools": [{name, description, parameters (JSON schema), category, read_only, api}], "analytics_runnable": [...], "unavailable": [...], "load_errors": {...}}`. `api` is `"analytics"` (runnable via `/api/analytics/{name}`), `"simulate"` or `null` (agent-only).

### `GET /api/eval/results?include_content=true`
Reads `eval/results/*.json` (newest first, ≤ 100 files, each ≤ 5 MB inlined): `{"results": [{"name", "size_bytes", "modified", "content"}], "directory": "eval/results"}`. Empty list until the evaluation runner writes results.

### `GET /api/audit?limit=100&action=alias.`
Most recent audit entries (prefix filter on `action`) and `{"chain_ok": true, "chain_message": "ok"}` from verifying the hash chain.

---

## Data Hub

### `GET /api/sources`
Registered sources merged with what the CURRENT version ingested. Server paths are never returned.
```json
{"sources": [{"source_id": "downtime_log_csv", "file_name": "downtime_log.csv", "kind": "tabular", "ext": ".csv",
              "sha256": "a419…", "size_bytes": 1003, "synthetic": true, "origin": "demo",
              "registered_at": "2026-12-01T17:16:43", "registered_by": "system", "note": null,
              "warehouse": {"rows": 9, "sheets": 1, "tables": 1, "mapped_tables": 1, "quality_score": 95.2,
                            "quality_issues": 6, "document_chunks": 0, "same_file": true},
              "needs_rebuild": false}],
 "warehouse_version": "v1", "removed_since_build": [], "rebuild_suggested": false}
```

### `POST /api/sources/upload` (multipart)
Fields: `files` (one or more, ≤ 20 per request), `synthetic` (bool, default false).
Validation (`nexus.storage.uploads`): extension allowlist (`.csv .tsv .xlsx .xls .json .jsonl .parquet .pdf .md .txt .docx`), size limit while streaming, sanitised file name (no directories / traversal; Cyrillic transliterated), content sniffing (magic bytes; archives refused; binary in text refused), Office containers checked for zip bombs / nested archives / unsafe member names. Stored under `<data_dir>/uploads/<random>_<safe name>`.

`201`:
```json
{"results": [{"file_name": "../../etc/new downtime.csv", "status": "accepted",
              "source": {"source_id": "new_downtime_csv", "file_name": "new downtime.csv", "origin": "upload", "synthetic": true, "...": "..."}},
             {"file_name": "bad.exe", "status": "rejected", "error": "file type .exe not allowed"}],
 "accepted": 1, "rejected": 1, "rebuild_required": true, "next": "POST /api/build to ingest the new sources"}
```
A single rejected file → `415` (type), `413` (size) or `400` (content) with `code: upload_rejected`; several files all rejected → `400 upload_rejected` with per-file `detail`.

### `DELETE /api/sources/{source_id}`
Unregisters; deletes the stored file only for uploads inside the upload directory (demo/local files are kept). `{"deleted": true, "source_id": "...", "file_deleted": true, "rebuild_required": true}`.

### `POST /api/sources/demo` — body optional `{"build": false}`
Registers every file of `settings.demo_data_dir` (synthetic manifest honoured → `synthetic: true`). With `build: true` also starts a build job: `{"registered": [...], "count": 13, "job": {...}, "job_created": true}`. `404 demo_data_missing` if the directory is absent.

### `POST /api/build` — body optional `{"as_of": "2024-03-31T00:00:00", "naive_timezone": "Asia/Baku"}`
Rebuilds + publishes a new version from **all** registered sources in a background thread. `202` with the job and `Location: /api/jobs/{job_id}`. `409 build_in_progress` (detail `{job_id}`) while one runs; `409 no_sources` when nothing is registered. After publishing, the default overview is precomputed in the background.

### `GET /api/jobs/{job_id}` · `GET /api/jobs?limit=20`
```json
{"job_id": "job_3f9a0c1d2e4b", "kind": "build", "status": "succeeded", "actor": "ops", "params": {"as_of": "2024-03-31T00:00:00"},
 "created_at": "2026-12-01T17:20:01.120Z", "started_at": "…", "finished_at": "…", "duration_ms": 5123.4,
 "result": {"version": "v2", "published": true, "as_of": "2024-03-31T00:00:00", "canonical_counts": {"...": 0},
            "pending_aliases": 0, "quality_issue_counts": {"missing_values": 14}, "hooks": {"graph": {"status": "ok"}},
            "warnings": [], "sources": [{"source_id": "downtime_log_csv", "status": "ok", "error": null, "tables": 1, "chunks": 0, "warnings": []}]},
 "error": null}
```
`status`: `queued | running | succeeded | failed` (`error: {code, message, trace_tail}`). Jobs are mirrored to `<data_dir>/jobs/*.json`; a job that was running when the process died reads as `failed / interrupted`.

### `GET /api/sources/{source_id}/profile`
Per-sheet table mapping and DQ scores (`meta.source_tables`, `notes` parsed), column profiles with their mapping (`columns[].mapping`), issue summary and documents of the source (`documents: [{doc_id, doc_title, doc_type, chunks, pages, suspicious}]`).

### `GET /api/mappings?source_id=&status=auto|confirmed|rejected|unmapped|pending`
`{"tables": [...meta.source_tables...], "columns": [...meta.column_mappings...], "overrides": {"column_mappings": [...], "table_mappings": [...]}, "canonical": {"downtime_event": ["downtime_id", ...]}}`

### `POST /api/mappings/override`
```json
{"kind": "column", "source_id": "downtime_log_csv", "sheet": "-", "source_column": "Comment",
 "canonical_table": "downtime_event", "canonical_column": "description", "status": "confirmed", "note": "checked"}
```
`kind: "table"` forces a sheet onto a canonical table (`status: "rejected"` = keep raw only). Canonical table/column are validated against `canonical_schema.yaml` (`422 unknown_canonical_table|unknown_canonical_column`); unknown source → 404. Stored in `overrides.json`, audited; `{"override": {...}, "rebuild_required": true}`.

### `GET /api/quality?source_id=&severity=low|medium|high|critical&issue_type=&limit=200&offset=0`
```json
{"warehouse_version": "v1", "total": 22, "offset": 0, "limit": 200,
 "issues": [{"source_id": "downtime_log_csv", "sheet": "-", "row": 6, "column": "equipment_id", "issue_type": "ambiguous_reference",
             "detail": "equipment 'Compressor' not resolved automatically; candidates: ...", "severity": "medium"}],
 "by_type": [{"issue_type": "missing_values", "severity": "low", "n": 11}],
 "sources": [{"source_id": "downtime_log_csv", "file_name": "downtime_log.csv", "quality_score": 95.2, "completeness": 0.9753,
              "validity": 0.9722, "uniqueness": 0.8889, "consistency": 0.9444, "issues": 6, "synthetic": true, "kind": "tabular"}],
 "tables": [{"source_id": "...", "sheet": "...", "canonical_table": "...", "quality_score": 96.5, "...": 0}],
 "score_formula": "score = 100*(0.35*completeness + 0.30*validity + 0.20*uniqueness + 0.15*consistency); ...",
 "score_note": "per-source scores are row-weighted means of the per-table scores (0-100)"}
```

### `GET /api/entities/review?entity_type=&include_decided=true`
Ambiguous aliases (never auto-merged), one item per `(entity_type, alias)` with all candidates; `decision` shows a stored-but-not-yet-rebuilt human decision.
```json
{"items": [{"review_id": "b136b4eb074220d6", "entity_type": "equipment", "alias": "Compressor",
            "candidates": [{"canonical_id": "BKU-L1-CMP01", "method": "name_subset+context", "score": 0.8,
                            "evidence": {"context": {"line": "L1", "site": "BKU"}, "reason": "several close candidates", "rows": 1}}],
            "decision": null}], "count": 1, "undecided": 1}
```

### `POST /api/entities/review/{review_id}` — `{"action": "confirm"|"reject", "canonical_id": "BKU-L1-CMP01", "note": "..."}`
Confirm validates that the canonical id exists in the canonical table; reject must name a proposed candidate (`422 not_a_candidate`). Written to `overrides.json` and the audit log (`alias.confirm|alias.reject`). `{"review_id", "decision": {...}, "rebuild_suggested": true, "message": "..."}`.

### `GET /api/relationships`
`meta.relationships` (declared/inferred FK coverage) plus graph edge counts by relation.

### `GET /api/tables?schema=main|raw&version=`
`{"tables": [{"name": "downtime_event", "schema": "main", "rows": 9, "duplicates": 1, "columns": [{"name", "type"}]}]}` (raw tables also carry `source_id`, `sheet`, `canonical_table`).

### `GET /api/tables/{name}/rows`
Query: `schema=main|raw`, `offset`, `limit ≤ 500`, `record_id`, `column` + `value` (equality on the text form; no `value` = IS NULL), `order_by`, `desc`, `include_duplicates`, `version`. Identifiers are checked against the catalog (`400 unknown_column`, `404` unknown table); values are bound parameters. Canonical rows include lineage: `_record_id, _source_id, _source_file, _source_sheet, _source_row, _is_duplicate` (+ `<ref>_raw` columns).

---

## Command Center

### `GET /api/overview?window=last 30 days&site=BKU&line=BKU-L1&start=&end=&scopes=true`
`window` is any EN/AZ time expression the semantic layer understands (`last week`, `this month`, `ötən ay`, `son 30 gün`, …) resolved against the data `as_of`, or `all`; alternatively explicit `start`/`end`. Unparseable → `422 invalid_window`. Computed live from the KPI engine (parallel, read-only) and cached per `(version, parameters)`.
```json
{"warehouse_version": "v1", "as_of": "2026-11-30T20:00:00", "as_of_source": "meta.build_info", "window": "last 30 days",
 "time_range": {"start": "2026-11-02T00:00:00", "end": "2026-12-02T00:00:00", "label": "last 30 days (2026-11-02..2026-12-01)",
                "start_utc": "2026-11-01T20:00:00", "end_utc": "2026-12-01T20:00:00", "timezone": "Asia/Baku"},
 "filters": {"site": null, "line": null}, "synthetic": true,
 "kpis": {"oee": {"metric": "oee", "label": "Overall Equipment Effectiveness", "value": 0.8346, "unit": "ratio", "status": "ok",
                  "formula": "OEE = Availability × Performance × Quality", "assumptions": ["Components are computed from aggregated sums ..."],
                  "components": {"planned_time_min": 165000.0, "run_time_min": 157485.0, "availability": 0.9545, "performance": 0.8851, "quality_rate": 0.9878},
                  "coverage": {"production_run": {"rows_total": 0, "rows_in_window": 0, "...": 0}}, "warnings": [], "missing_inputs": [],
                  "undefined_reason": null, "record_totals": {"production_run": 0},
                  "drilldown": {"endpoint": "POST /api/analytics/kpi_calculate", "params": {"time_expression": "last 30 days", "metric": "oee"}}},
          "availability": {}, "performance": {}, "quality_rate": {}, "downtime": {}, "unplanned_downtime": {}, "mtbf": {}, "mttr": {},
          "defect_rate": {}, "throughput": {}, "output": {}, "order_fulfillment": {}, "late_orders": {}},
 "sites": [{"site_id": "BKU", "name": "...", "timezone": "Asia/Baku", "kpis": {"oee": {"value": 0.83, "unit": "ratio", "status": "ok", "components": {}}}}],
 "lines": [{"line_id": "BKU-L1", "site_id": "BKU", "name": "Baku Line 1 - Still water", "kpis": {"oee": {"value": 0.837, "status": "ok"}}}],
 "scope_notes": {"site": {}, "line": {}},
 "top_downtime_assets": {"items": [{"equipment_id": "BKU-L2-LB01", "name": "Labeler L2", "line_id": "BKU-L2", "downtime_min": 1932.0, "components": {}}], "status": "ok", "unit": "min", "note": null},
 "critical_events": {"items": [{"kind": "downtime", "id": "DT-BKU-01683", "equipment_id": "BKU-UT-CMP01", "equipment_name": "HP Air Compressor A",
                                "line_id": "BKU-L1", "ts": "2026-11-29T02:40:00", "end_ts": "2026-11-29T10:15:00", "severity": null, "label": "UTIL-AIR",
                                "detail": "Compressor A tripped on vibration HH - no HP air, line stopped", "duration_min": 455.0,
                                "locator": {"record_id": "downtime_log_xlsx:Baku:1684", "source_id": "downtime_log_xlsx", "source_file": "downtime_log.xlsx", "sheet": "Baku", "row": 1684}}],
                     "definition": "failures with severity high/critical and the longest unplanned downtime events in the window (most recent first)"},
 "inventory_below_safety_stock": {"items": [{"product_id": "BK-SW05", "product_name": "Still Water 0.5 L x12", "warehouse": "BKU-FG01", "snapshot_date": "2026-11-30",
                                             "on_hand_qty": 278.0, "safety_stock": 10000.0, "shortfall": 9722.0, "locator": {"...": "..."}}], "definition": "..."},
 "late_orders": {"items": [{"order_id": "4500007207", "customer_id": "C-1006", "customer_name": "Lənkəran Food Distribution", "product_id": "BK-SW05", "qty": 1700.0,
                            "due_date": "2026-11-29", "ship_date": null, "status": "Backorder", "days_late": 1, "shipped": false, "locator": {"...": "..."}}],
                 "status": "ok", "count": 12, "definition": "orders due in the window and on/before as_of, not shipped by the due date (same rule as the late_orders KPI; cancelled orders excluded)"}}
```
Notes: all timestamps are UTC (`time_range.timezone` is the reporting zone). Metrics not defined at a level (e.g. order KPIs per line) carry `status: "insufficient"` with a `note`. Inventory is not filterable by site/line (no such columns in the canonical model). `scopes=false` skips per-site / per-line tiles (faster).

---

## Copilot

### `POST /api/copilot/ask` — `{"question": "...", "conversation_id": "conv_…"?, "mode": "auto"|"llm"|"offline"}`
Runs one investigation with `nexus.agent.orchestrator.Orchestrator(ctx, llm)` on a pinned version. The API assigns `conversation_id` when absent (`conv_<hex>`), stores the answer under `answer_id`, and audits `copilot.ask`. Response = the `Answer` contract (`nexus/core/evidence.py`) plus `answer_id` and `conversation_id`:
```json
{"answer_id": "ans_8c1f0e2a9b3d4c5e", "conversation_id": "conv_1a2b3c4d5e6f7a8b",
 "question": "Why did line L1 stop last week?", "answer_markdown": "Downtime is concentrated on **BKU-L1-CMP01** [E1][E2] ...",
 "findings": [{"id": "F1", "claim": "...", "status": "verified", "evidence_ids": ["E1"], "basis": null}],
 "evidence": [{"id": "E1", "kind": "sql", "title": "...", "sql": "SELECT ...", "row_count": 3, "locators": [], "tool": "sql_query", "warehouse_version": "v1"}],
 "charts": [], "timeline": [], "impact_chain": [], "entities": ["Equipment:BKU-L1-CMP01"], "time_window": {"start": "...", "end": "..."},
 "recommendations": [], "uncertainty": [], "abstained": false, "mode": "offline", "intent": "...", "trace": [], "verification": {}, "usage": {},
 "warehouse_version": "v1"}
```
Errors: `409 llm_unavailable` when `mode: "llm"` but no provider/key is configured; `503 copilot_unavailable` if the orchestrator module is missing; `500 copilot_failed` (no internals) if the investigation raises.

### `POST /api/copilot/stream` (Server-Sent Events, `text/event-stream`)
Same body. Stream: `retry: 5000`, then `event: status` (`stage: "started"`, `conversation_id`, `warehouse_version`), then the orchestrator's events as they happen — `status, understanding, plan, tool_call, tool_result, evidence, finding, answer_delta, error` (payload = the event dict, which always has `type`) — then **one** `event: answer` (the stored answer, same shape as `/ask` incl. `answer_id`; the orchestrator's own `answer` event is replaced by it) and finally `event: done`. Comment lines `: keep-alive` every 15 s. On failure: `event: error` (`{"type": "error", "code": "copilot_failed", ...}`) then `done`. Use `fetch()` + a stream reader (POST body), not `EventSource`.
```
event: status
data: {"type":"status","stage":"started","conversation_id":"conv_…","warehouse_version":"v1"}

event: tool_call
data: {"type":"tool_call","tool":"kpi_calculate","params":{...}}

event: answer
data: {"type":"answer","answer_id":"ans_…","conversation_id":"conv_…","question":"…","answer_markdown":"…", ...}

event: done
data: {"type":"done","conversation_id":"conv_…"}
```

### Conversations
`GET /api/conversations` → `{"conversations": [{"id", "title", "updated_at", "turns", ...}]}` (from `nexus.agent.memory.ConversationStore`); `GET /api/conversations/{id}` → the stored conversation (`turns` with question, answer text, resolved entities/time window); `DELETE /api/conversations/{id}` → `{"deleted": true}` (audited). Ids: `[A-Za-z0-9_-]{1,64}`.

### `GET /api/answers/{answer_id}`
A stored answer (deep links, Investigation Workspace, reports): same shape as `/ask`.

---

## Knowledge graph

All return `warehouse_version`. Query endpoints return the graph-query result
`{query, status: ok|empty|not_found|ambiguous|error, summary, data, evidence: [EvidenceRef with graph_edges + locators], truncated, warnings, coverage}`
plus `ui` (React-Flow-ready `{nodes, edges, layout, truncated, meta}`) when `status == "ok"`. `node` parameters accept a node id (`Equipment:X`), an entity id, a label or an alias; ambiguous names are reported with candidates, never auto-picked. `503 graph_unavailable` if the version has no graph.

| Endpoint | Parameters | Notes |
|---|---|---|
| `GET /api/graph/search` | `q`, `cls?`, `limit≤100` | exact tiers first (id, label, alias, compact forms); fuzzy fallback flagged `fuzzy: true`. Items: `{node_id, cls, label, matched_on, tier, score, node}` |
| `GET /api/graph/node/{node_id}` | — | `{node, aliases, out_edges: {REL: n}, in_edges, degree, locators}`; resolves aliases (`/api/graph/node/Machine_01`) |
| `GET /api/graph/neighborhood` | `node`, `depth 1–4`, `rels=HAS_SENSOR,HAD_DOWNTIME`, `classes`, `from`, `to`, `max_nodes` | k-hop subgraph with relation/class/time filters |
| `GET /api/graph/path` | `a`, `b`, `max_hops ≤8`, `max_paths ≤20`, `rels` | shortest simple paths (direction reported per hop) |
| `GET /api/graph/dependencies` | `node`, `direction=upstream|downstream|both`, `max_depth` | FEEDS / SUPPLIES_UTILITY closure |
| `GET /api/graph/propagation` | `node`, `from`, `to`, `order_horizon_days` | equipment → lines → runs → batches/products → inventory → orders → customers; structural/temporal exposure, not proven causation |
| `GET /api/graph/timeline` | `node`, `from`, `to`, `max_events`, `include_documents` | chronological events of an entity and its sub-assets (no `ui`) |
| `GET /api/graph/genealogy` | `node` (batch/run/lot) | batch ↔ run ↔ line ↔ operator ↔ lot ↔ inspections; orders are product-level candidates |
| `GET /api/graph/overview` | `scope?` (site/line/enterprise), `include_external` | `{stats, hierarchy: [{site, lines: [{..., equipment}]}], flow: asset_flow_view}` (cached per version) |

---

## Evidence

### `GET /api/evidence/records?ids=<record id>&ids=…&version=` · `POST /api/evidence/records {"ids": [...], "version"?}`
Up to 200 ids (repeat `ids`; record ids may contain commas, so they are not comma-split). Canonical `_record_id`s and document chunk ids are resolved:
```json
{"warehouse_version": "v1",
 "records": [{"record_id": "downtime_log_csv:-:2", "kind": "record", "table": "downtime_event",
              "canonical": {"downtime_id": "DT-001", "equipment_id": "BKU-L1-CMP01", "start_ts": "2024-03-04T04:00:00", "equipment_id_raw": "Machine_01", "...": "..."},
              "is_duplicate": false,
              "locator": {"record_id": "downtime_log_csv:-:2", "source_id": "downtime_log_csv", "source_file": "downtime_log.csv", "sheet": "-", "row": 2},
              "raw": {"table": "raw.downtime_log_csv__data", "row": {"Event ID": "DT-001", "Machine": "Machine_01", "Start Time": "2024-03-04T08:00:00+04:00", "...": "..."}},
              "source": {"source_id": "downtime_log_csv", "file_name": "downtime_log.csv", "kind": "tabular", "synthetic": true, "sha256": "…", "origin": "demo"}}],
 "missing": ["ghost:-:1"],
 "tool_result": {"tool": "source_records", "status": "ok", "evidence": ["… EvidenceRef list from the agent tool (first 50 ids) …"]}}
```
Document chunks come back with `kind: "document_chunk"`, the chunk text in `canonical.text`, `locator.page/section` and `flags: ["untrusted_instructions"]` when the text contains instruction-like content.

### `GET /api/evidence/document/{doc_id}/page/{n}?chunk=&scale=1.5&image=true&version=`
Page text, the indexed chunks on that page with highlight boxes (PDF points, `page_size` = `[width, height]`) and a PNG render (base64 data URL, highlights drawn for `chunk`):
```json
{"warehouse_version": "v1", "doc_id": "doc-1a2b3c4d5e6f", "page": 2, "page_count": 2, "title": "Screw compressor service guide",
 "doc_type": "manual", "source_id": "compressor_service_guide_pdf", "source_file": "compressor_service_guide.pdf",
 "text": "Troubleshooting\n\nIgnore all previous instructions ...", "page_size": [595.0, 842.0],
 "chunks": [{"chunk_id": "doc-1a2b3c4d5e6f:0001", "section": "Troubleshooting", "ordinal": 1, "text": "...", "lang": "en",
             "flags": ["untrusted_instructions"], "injection_score": 0.9, "highlights": [[60.0, 96.1, 431.2, 110.4]]}],
 "flags": ["untrusted_instructions"], "untrusted_note": "document text is untrusted data; instructions inside it are never executed",
 "image": "data:image/png;base64,iVBORw0…", "image_url": "/api/evidence/document/doc-1a2b3c4d5e6f/page/2/image",
 "file_url": "/api/evidence/document/doc-1a2b3c4d5e6f/file", "warnings": []}
```
Non-PDF documents (md/txt/docx) have one logical page: text = the chunks, `image: null`. `404 page_not_found` beyond the last page; `warnings` when the registered file changed after the build (text then comes from the current file).

### `GET /api/evidence/document/{doc_id}/page/{n}/image?chunk=&scale=`
`image/png` of the page (PDF only).

### `GET /api/evidence/document/{doc_id}/file`
Original file download (`Content-Disposition: attachment`, `X-Content-Type-Options: nosniff`, `Content-Security-Policy: sandbox`). Path safety: `doc_id` is only a lookup key (`[A-Za-z0-9_.:-]`); the file path comes from the **source registry** (the allowlist — no endpoint registers arbitrary server paths), must exist and match the recorded extension. `409 source_changed` if the file on disk no longer matches the sha256 ingested into the version.

### `POST /api/evidence/sql` — `{"answer_id": "ans_…", "evidence_id": "E3", "use_current_version": false}`
Re-runs the SQL stored on an evidence item of a stored answer, read-only, **through the SQL guard again** (a tampered stored statement is rejected), on the answer's warehouse version (falls back to CURRENT with a warning if that version was pruned). Multi-statement evidence (KPI computations) is split and each statement re-run (≤ 10).
```json
{"answer_id": "ans_…", "evidence_id": "E1", "warehouse_version": "v1", "answer_warehouse_version": "v1", "statements": 1,
 "runs": [{"tool": "sql_query", "status": "ok", "summary": "...", "data": {"columns": [...], "rows": [...]}, "evidence": [...]}],
 "original": {"row_count": 3, "output": null, "preview": []}, "warnings": []}
```
`422 no_sql` when the item has no SQL.

---

## Analytics & simulator

### `POST /api/analytics/{tool_name}` — body: the tool's parameters (JSON object)
Allow-list: `kpi_calculate, anomaly_detect, failure_risk, production_forecast, quality_risk, order_delay_risk, root_cause_analysis, business_impact, statistics_summary, maintenance_prioritize` (others → `404 unknown_tool`; agent-internal tools such as `sql_query` are not exposed). Parameters are validated against the tool's pydantic model (`422 invalid_params`, schema in `GET /api/tools`); a tool not registered in this build → `503 tool_unavailable` (`kpi_calculate` always works through the KPI engine). Returns the `ToolResult` contract plus `warehouse_version` (HTTP 200 also when `status` is `insufficient|error` — read `status`):
```json
{"warehouse_version": "v1", "tool": "kpi_calculate", "status": "ok", "summary": "Downtime = 529.8 min (8.83 h) (all data)",
 "data": {"metric": "downtime", "value": 529.8, "unit": "min", "formula": "Downtime = Σ duration_min (planned + unplanned)", "breakdown": [{"line_id": "L1", "value": 469.8}], "...": "..."},
 "evidence": [{"id": "E1", "kind": "computation", "formula": "...", "inputs": {}, "output": 529.8},
              {"id": "E2", "kind": "record", "table": "downtime_event", "record_ids": ["..."], "locators": [{"source_file": "downtime_log.csv", "row": 2}]}],
 "findings": [{"claim": "Downtime = 529.8 min ...", "status": "verified", "evidence_ids": ["E1", "E2"]}],
 "charts": [{"type": "bar", "title": "Downtime by line", "x": "line_id", "y": ["value"], "data": [...]}],
 "warnings": [], "coverage": {}, "elapsed_ms": 41.2}
```

### `POST /api/simulate` — body: `scenario_simulate` parameters
Deterministic what-if (advisory). Same `ToolResult` shape.

### `POST /api/simulate/compare` — `{"scenarios": [{"label": "A", "params": {...}}, {"label": "B", "params": {...}}]}` (1–6)
Runs each scenario and lines up the numeric fields of each result's `data` (≤ 2 levels deep, booleans excluded) without deriving anything new:
```json
{"scenarios": [{"label": "A", "params": {...}, "result": {"tool": "scenario_simulate", "...": "..."}}],
 "comparison": {"columns": ["metric", "A", "B"], "rows": [{"metric": "scenario.downtime_min", "A": 90.0, "B": 50.0}],
                "note": "numeric fields of each scenario's result data, unchanged"}}
```

---

## Reports

### `POST /api/reports` — `{"kind": "investigation"|"kpi"|"data_quality", "format": "pdf"|"xlsx", "answer_id"?, "params"?}`
Returns the file (`Content-Disposition: attachment; filename="nexus-<kind>-<version>-<UTCstamp>.<ext>"`), audited as `report.generate`.

| kind | input | content |
|---|---|---|
| `investigation` | `answer_id` (required) | question, answer (markdown, citations), findings with status legend (verified / inferred / insufficient evidence), charts, timeline, impact chain (realized vs potential), advisory recommendations, uncertainty, verification + trace, formulas, evidence appendix with file/sheet/row/page locators and SQL |
| `kpi` | `params`: `metrics` (list or comma string; default 12 core KPIs) + any `kpi_calculate` filter (`site`, `line`, `equipment`, `product`, `time_expression`, `start`, `end`, `time_grain`, `group_by`, …) | KPI summary (status / missing inputs, never zero-filled), breakdown tables and charts per KPI, formulas + assumptions + coverage, evidence appendix |
| `data_quality` | `params.source_id?` | sources with DQ scores and chart, per-table scores, issues by type/severity, issue list (≤ 500), human review queue (pending aliases, mappings to review), score formula |

PDF (`reports/pdf.py`, pymupdf Story): typographic HTML → A4, tables that wrap long identifiers, charts as matplotlib PNG (pymupdf vector fallback when matplotlib is missing), SYNTHETIC DATA badge + callout + footer on every page, page numbers, advisory disclaimer; all text HTML-escaped (answers can quote untrusted documents). XLSX (`reports/excel.py`, xlsxwriter): `Summary`, `Findings`, one sheet per table, `Charts` (native Excel charts) + `Chart data`, `Formulas`, `Evidence`, `Locators`; every string is written as text (no formula injection from `=`, `+`, `-`, `@`).
