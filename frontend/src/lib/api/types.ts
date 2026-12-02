/**
 * Types mirroring the backend pydantic contracts.
 *
 * Source of truth: backend/nexus/core/evidence.py (Answer, EvidenceRef, Finding, ToolResult,
 * ChartSpec, TimelineEvent, ImpactStep, TraceStep). Keep these in lock-step with that file.
 *
 * Endpoint payloads whose backend models were not yet published when this was written
 * (status, overview, sources, jobs, graph, ...) are typed with the fields the UI relies on
 * and an index signature, so extra backend fields never break the build. Tighten them once
 * the routers land (see README "Aligning with the backend").
 */

/* ------------------------------------------------------------------ evidence.py */

export type EvidenceKind = "record" | "sql" | "graph" | "document" | "computation";

export interface SourceLocator {
  source_id?: string | null;
  source_file?: string | null;
  sheet?: string | null;
  /** 1-based row in the original file/sheet */
  row?: number | null;
  /** 1-based PDF page */
  page?: number | null;
  section?: string | null;
  /** canonical _record_id */
  record_id?: string | null;
}

export interface GraphEdgeRef {
  src: string;
  rel: string;
  dst: string;
  valid_from?: string | null;
  valid_to?: string | null;
  provenance?: unknown;
  source?: string | null;
  [k: string]: unknown;
}

export interface EvidenceRef {
  /** investigation-scoped id, e.g. "E3" */
  id: string;
  kind: EvidenceKind;
  title: string;
  table?: string | null;
  record_ids: string[];
  locators: SourceLocator[];
  sql?: string | null;
  row_count?: number | null;
  preview: Record<string, unknown>[];
  graph_edges: GraphEdgeRef[];
  excerpt?: string | null;
  formula?: string | null;
  inputs: Record<string, unknown>;
  output?: unknown;
  warehouse_version?: string | null;
  tool?: string | null;
  /** machine-readable caveats, e.g. "untrusted_instructions", "derived", "truncated" */
  flags: string[];
  /** ids of evidence items that contradict this one */
  conflicts_with: string[];
}

export type FindingStatus = "verified" | "inferred" | "insufficient_evidence";
export type CauseBasis = "documented" | "statistical" | "temporal" | "hypothesis";
export type Severity = "critical" | "high" | "medium" | "low";

export interface Finding {
  id?: string | null;
  claim: string;
  status: FindingStatus;
  evidence_ids: string[];
  basis?: CauseBasis | null;
  notes?: string | null;
}

export type ToolStatus = "ok" | "error" | "insufficient" | "rejected";

export interface ToolResult<D = unknown> {
  tool: string;
  status: ToolStatus;
  summary: string;
  data: D;
  evidence: EvidenceRef[];
  findings: Finding[];
  warnings: string[];
  coverage: Record<string, unknown>;
  charts: ChartSpec[];
  elapsed_ms?: number | null;
}

export type ChartType = "line" | "bar" | "stacked_bar" | "scatter" | "area" | "waterfall" | "gantt" | "table";

export interface ChartAnnotation {
  kind: "threshold" | "band" | "anomaly" | "cursor" | "forecast" | string;
  [k: string]: unknown;
}

export interface ChartSpec {
  type: ChartType;
  title: string;
  x?: string | null;
  y: string[];
  data: Record<string, unknown>[];
  unit?: string | null;
  evidence_ids: string[];
  annotations: ChartAnnotation[];
  /** row index (as string) -> evidence ids */
  point_evidence: Record<string, string[]>;
}

export interface TimelineEvent {
  id: string;
  ts: string;
  end_ts?: string | null;
  kind: string;
  entity_id?: string | null;
  label: string;
  severity?: Severity | null;
  status: FindingStatus;
  evidence_ids: string[];
}

export interface ImpactStep {
  id: string;
  stage: string;
  entity_id?: string | null;
  quantity?: number | null;
  unit?: string | null;
  realized: boolean;
  status: FindingStatus;
  basis?: string | null;
  depends_on: string[];
  missing_inputs: string[];
  evidence_ids: string[];
}

export type TraceKind = "plan" | "tool_call" | "tool_result" | "verify" | "correct" | "synthesize" | "abstain" | "error";

export interface TraceStep {
  step: number;
  kind: TraceKind;
  name: string;
  input?: unknown;
  output_summary?: string | null;
  status?: string | null;
  elapsed_ms?: number | null;
  /** ms since the investigation started (real execution timing) */
  at_ms?: number | null;
  /** evidence this step added */
  evidence_ids?: string[];
}

export type AnswerMode = "llm" | "offline";

/** Adaptive presentation chosen by the backend (nexus/agent/visuals.py); data references the answer itself. */
export interface Visual {
  id: string;
  kind: "timeline" | "impact_chain" | "line" | "bar" | "waterfall" | "gantt" | "graph" | "table";
  role: "primary" | "secondary";
  title: string;
  reason: string;
  score: number;
  chart_index?: number | null;
  data: Record<string, unknown>;
  evidence_ids: string[];
}

export interface ConflictSide { label: string; value: string; evidence_id?: string | null; kind?: string | null; quote?: string | null }
/** Two sources disagree; both sides shown (nexus/agent/integrity.py). */
export interface Conflict { id: string; topic: string; entity?: string | null; kind: "value_mismatch" | "duplicate_record" | "definition_mismatch"; sides: ConflictSide[]; status: string; note?: string | null }
/** What the answer could not establish, what is needed and what it unlocks. */
export interface KnowledgeGap {
  id: string;
  kind: "not_loaded" | "missing_field" | "data_gap" | "no_match" | "unresolved_reference";
  title: string;
  detail?: string | null;
  required: string[];
  sources: string[];
  unlocks: string[];
  evidence_ids: string[];
}

export interface Answer {
  question: string;
  /** cites evidence as [E1], [E2] ... */
  answer_markdown: string;
  findings: Finding[];
  evidence: EvidenceRef[];
  charts: ChartSpec[];
  timeline: TimelineEvent[];
  impact_chain: ImpactStep[];
  visuals?: Visual[];
  conflicts?: Conflict[];
  gaps?: KnowledgeGap[];
  methodology?: Methodology[];
  filters?: AnswerFilter[];
  overrides?: FilterOverrides | null;
  entities: string[];
  time_window?: { start?: string; end?: string } | null;
  recommendations: Record<string, unknown>[];
  uncertainty: string[];
  abstained: boolean;
  mode: AnswerMode;
  intent?: string | null;
  trace: TraceStep[];
  verification: Record<string, unknown>;
  usage: Record<string, unknown>;
  warehouse_version?: string | null;
  /** present when the API persists the answer (conversation / report reference) */
  answer_id?: string | null;
  conversation_id?: string | null;
}

/* ------------------------------------------------------------------ errors */

/** Backend error envelope: {error: {code, message, detail}} */
export interface ApiErrorBody {
  error: { code: string; message: string; detail?: unknown; request_id?: string | null };
}

/* ------------------------------------------------------------------ system */

export interface HealthResponse {
  status?: string;
  ok?: boolean;
  [k: string]: unknown;
}

/** GET /api/status → llm (backend/nexus/api/deps.py AppState.llm_status) */
export interface LlmStatus {
  provider?: string | null;
  available?: boolean;
  api_key_present?: boolean;
  /** "llm" when a client is configured, else "offline" */
  default_mode?: AnswerMode;
  models?: { default?: string | null; strong?: string | null; fast?: string | null };
  error?: string | null;
  [k: string]: unknown;
}

/** GET /api/status → warehouse (backend/nexus/api/routers/system.py) */
export interface WarehouseStatus {
  version: string | null;
  versions?: string[];
  ready: boolean;
  as_of?: string | null;
  as_of_source?: string | null;
  built_at?: string | null;
  built_by?: string | null;
  counts?: Record<string, number>;
  hooks?: Record<string, unknown>;
  naive_timestamp_policy?: unknown;
  sources?: number;
  pending_aliases?: number;
  quality_issues?: number;
  documents?: number;
  document_chunks?: number;
}

export interface StatusResponse {
  warehouse: WarehouseStatus;
  llm: LlmStatus;
  jobs?: { active_build?: string | null };
  graph?: { loaded: boolean; nodes?: number; edges?: number; error?: unknown };
  doc_index?: { loaded: boolean; error?: unknown };
  synthetic: boolean;
  synthetic_sources?: string[];
  /** present when no warehouse is published yet */
  message?: string;
  [k: string]: unknown;
}

/* ------------------------------------------------------------------ data hub */

export interface SourceFile {
  id: string;
  filename?: string;
  name?: string;
  kind?: string;
  sheets?: string[] | number | null;
  rows?: number | null;
  sha256?: string | null;
  synthetic?: boolean;
  ingested_at?: string | null;
  size_bytes?: number | null;
  [k: string]: unknown;
}

/** POST /api/build returns the Job itself (202). */
export type JobRef = JobStatus;

export interface JobStatus {
  job_id: string;
  kind: string;
  status: "queued" | "running" | "succeeded" | "failed";
  actor?: string;
  params?: Record<string, unknown>;
  created_at?: string;
  started_at?: string | null;
  finished_at?: string | null;
  duration_ms?: number | null;
  result?: Record<string, unknown> | null;
  error?: { code?: string; message?: string; [k: string]: unknown } | null;
}

/** POST /api/mappings/override (backend schemas.MappingOverrideRequest) */
export interface MappingOverride {
  kind?: "column" | "table";
  source_id: string;
  sheet?: string;
  source_column?: string | null;
  canonical_table?: string | null;
  canonical_column?: string | null;
  status?: "confirmed" | "rejected";
  note?: string | null;
}

/** POST /api/entities/review/{review_id} (backend schemas.AliasDecisionRequest) */
export interface EntityReviewDecision {
  action: "confirm" | "reject";
  canonical_id: string;
  note?: string | null;
}

export interface TableRowsPage {
  table?: string;
  columns?: string[];
  rows: Record<string, unknown>[];
  total?: number | null;
  offset?: number;
  limit?: number;
  [k: string]: unknown;
}

/* ------------------------------------------------------------------ graph */

export interface GraphNode {
  id: string;
  label?: string | null;
  cls?: string | null;
  class?: string | null;
  type?: string | null;
  props?: Record<string, unknown>;
  record_id?: string | null;
  [k: string]: unknown;
}

export interface GraphEdge {
  id?: string;
  src: string;
  dst: string;
  rel: string;
  source?: string | null;
  valid_from?: string | null;
  valid_to?: string | null;
  record_ids?: string[];
  [k: string]: unknown;
}

export interface Subgraph {
  nodes: GraphNode[];
  edges: GraphEdge[];
  [k: string]: unknown;
}

/* ------------------------------------------------------------------ evidence explorer */

/** One item of GET /api/evidence/records (backend services.lookup_records). */
export interface EvidenceRecord {
  record_id: string;
  kind: "record" | "document_chunk";
  /** canonical table (main.<table>) or "meta.document_chunks" */
  table: string;
  /** canonical row (lineage columns removed); for chunks: {doc_id, doc_title, section, text} */
  canonical: Record<string, unknown>;
  is_duplicate?: boolean;
  locator: SourceLocator;
  /** verbatim original row from raw.<slug> */
  raw: { table: string; row: Record<string, unknown> } | null;
  source?: { source_id?: string | null; file_name?: string | null; kind?: string | null; synthetic?: boolean | null; sha256?: string | null; origin?: string | null };
  flags?: string[];
}

export interface EvidenceRecordsResponse {
  warehouse_version?: string;
  records: EvidenceRecord[];
  missing: string[];
  tool_result?: ToolResult | null;
}

/** GET /api/evidence/document/{doc_id}/page/{n} */
export interface DocumentPage {
  warehouse_version?: string;
  doc_id: string;
  page: number;
  page_count?: number | null;
  title?: string | null;
  doc_type?: string | null;
  source_id?: string | null;
  source_file?: string | null;
  text?: string | null;
  /** [width, height] in PDF points — the coordinate space of highlight boxes */
  page_size?: [number, number] | null;
  chunks: {
    chunk_id: string;
    section?: string | null;
    ordinal?: number | null;
    text?: string | null;
    lang?: string | null;
    flags: string[];
    injection_score?: number | null;
    /** [x0, y0, x1, y1] boxes in PDF points */
    highlights: number[][];
  }[];
  flags: string[];
  untrusted_note?: string | null;
  /** data:image/png;base64,… (PDF only) */
  image?: string | null;
  image_url?: string | null;
  file_url?: string | null;
  warnings: string[];
}

/** POST /api/evidence/sql — re-runs the SQL stored in an answer's evidence item (never free SQL). */
export interface SqlRunRequest {
  answer_id: string;
  evidence_id: string;
  use_current_version?: boolean;
}

export interface SqlRunResponse {
  answer_id: string;
  evidence_id: string;
  warehouse_version: string;
  answer_warehouse_version?: string | null;
  statements: number;
  runs: ToolResult[];
  original: { row_count?: number | null; output?: unknown; preview?: Record<string, unknown>[] | null };
  warnings: string[];
}

/* ------------------------------------------------------------------ copilot */

export type CopilotMode = "auto" | "llm" | "offline";

export interface AskRequest {
  question: string;
  conversation_id?: string;
  mode?: CopilotMode;
  overrides?: FilterOverrides;
}
export interface FilterOverrides {
  period?: { start: string; end: string } | null;
  compare?: boolean | null;
  remove_terms?: string[];
  remove_entities?: string[];
}
export interface AnswerFilter {
  kind: "period" | "compare" | "entity" | "condition" | "quality";
  id: string;
  label: string;
  detail?: string | null;
  sql?: string[];
  start?: string;
  end?: string;
  editable?: boolean;
  removable?: boolean;
  can_compare?: boolean;
}

export interface GraphSearchItem {
  node_id: string;
  node?: GraphNode & { id?: string; label?: string; cls?: string };
  score?: number;
  [k: string]: unknown;
}

export interface GraphSearchResponse {
  warehouse_version?: string;
  query: string;
  fuzzy: boolean;
  items: GraphSearchItem[];
}

/** Shared shape of graph query endpoints (neighborhood, path, dependencies, propagation, timeline). */
export interface GraphQueryResponse {
  warehouse_version?: string;
  query?: unknown;
  status: string;
  summary?: string;
  data?: unknown;
  evidence: EvidenceRef[];
  truncated?: boolean;
  warnings?: string[];
  coverage?: Record<string, unknown>;
  /** UI-ready nodes/edges (nexus.graph.export.result_to_ui) when status is ok */
  ui?: Record<string, unknown>;
}

export interface ConversationSummary {
  id: string;
  title?: string | null;
  created_at?: string | null;
  updated_at?: string | null;
  turns?: number;
  [k: string]: unknown;
}

export interface Conversation extends ConversationSummary {
  answers?: Answer[];
  messages?: unknown[];
}

/** Events emitted by POST /api/copilot/stream. Every payload also carries `type` (= event name). */
export type CopilotStreamEvent =
  | { event: "done"; data: { conversation_id?: string } }
  | { event: "status"; data: { message?: string; stage?: string; [k: string]: unknown } }
  | { event: "understanding"; data: Record<string, unknown> }
  | { event: "plan"; data: Record<string, unknown> }
  | { event: "tool_call"; data: TraceStep | Record<string, unknown> }
  | { event: "tool_result"; data: TraceStep | Record<string, unknown> }
  | { event: "evidence"; data: EvidenceRef }
  | { event: "finding"; data: Finding }
  | { event: "answer_delta"; data: { text?: string; delta?: string } | string }
  | { event: "answer"; data: Answer & { answer_id: string; conversation_id: string } }
  | { event: "error"; data: { code?: string; message?: string; detail?: unknown } };

export type CopilotStreamEventName = CopilotStreamEvent["event"];

/* ------------------------------------------------------------------ analytics / simulator / reports */

export type AnalyticsToolName = "kpi_calculate" | "root_cause_analysis" | "business_impact";

export interface ToolDescriptor {
  name: string;
  description?: string;
  params_schema?: unknown;
  [k: string]: unknown;
}

export interface ReportRequest {
  kind: "investigation" | "kpi" | "data_quality";
  answer_id?: string;
  params?: Record<string, unknown>;
  format: "pdf" | "xlsx";
}

export interface OverviewResponse {
  warehouse_version?: string;
  as_of?: string | null;
  as_of_source?: string | null;
  window?: string | null;
  time_range?: Record<string, unknown> | null;
  filters?: { site?: string[] | null; line?: string[] | null };
  synthetic?: boolean;
  kpis?: Record<string, unknown>[];
  sites?: Record<string, unknown>[];
  lines?: Record<string, unknown>[];
  scope_notes?: unknown;
  top_downtime_assets?: { items: Record<string, unknown>[]; status?: string; unit?: string; note?: string | null };
  critical_events?: { items: Record<string, unknown>[]; definition?: string };
  inventory_below_safety_stock?: { items: Record<string, unknown>[]; definition?: string };
  late_orders?: { items: Record<string, unknown>[]; status?: string; count?: number | null; definition?: string };
  [k: string]: unknown
}

export interface MethodologyPeriod { label?: string | null; start?: string | null; end?: string | null; timezone?: string | null; aligned_days?: number | null }
export interface Methodology {
  kind: "derived" | "governed" | "query";
  metric: string;
  measure?: string | null;
  table?: string | null;
  formula?: string | null;
  aggregation?: string | null;
  unit?: string | null;
  basis?: string | null;
  period?: MethodologyPeriod | null;
  comparison?: MethodologyPeriod | null;
  filters?: string[];
  grouping?: string[];
  assumptions?: string[];
  coverage?: { rows?: number | null; rows_previous?: number | null; missing_inputs?: number | null; data_extent?: (string | null)[] | null; days_with_data?: number | null; tables?: string[] } | null;
  sql?: string[];
}
