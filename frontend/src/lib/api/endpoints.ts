/**
 * One typed function per backend endpoint (backend/nexus/api/routers/*). Pages use the React Query
 * hooks in ./hooks.ts; call these directly only for imperative work (downloads, streaming, one-off mutations).
 */
import { api, apiDownload, buildUrl } from "./client";
import type {
  AnalyticsToolName,
  Answer,
  AskRequest,
  Conversation,
  ConversationSummary,
  DocumentPage,
  EntityReviewDecision,
  EvidenceRecordsResponse,
  GraphQueryResponse,
  GraphSearchResponse,
  HealthResponse,
  JobStatus,
  MappingOverride,
  OverviewResponse,
  ReportRequest,
  SourceFile,
  SqlRunRequest,
  SqlRunResponse,
  StatusResponse,
  TableRowsPage,
  ToolDescriptor,
  ToolResult,
} from "./types";

type Sig = { signal?: AbortSignal };
type Json = Record<string, unknown>;
const enc = encodeURIComponent;

/* ---------------------------------------------------------------- system */
export const getHealth = (o: Sig = {}) => api<HealthResponse>("/api/health", { ...o, timeoutMs: 5_000 });
export const getStatus = (o: Sig = {}) => api<StatusResponse>("/api/status", { ...o, timeoutMs: 20_000 });
export const listTools = (o: Sig = {}) =>
  api<{ tools: ToolDescriptor[]; analytics_runnable: string[]; unavailable: string[]; load_errors?: Json }>("/api/tools", o);
export const getAudit = (limit = 100, o: Sig = {}) =>
  api<{ entries: Json[]; chain_ok: boolean; chain_message: string }>("/api/audit", { query: { limit }, ...o });

/* ---------------------------------------------------------------- data hub */
export const listSources = (o: Sig = {}) => api<{ sources: SourceFile[]; warehouse_version: string | null; [k: string]: unknown }>("/api/sources", o);
export const uploadSources = (files: File[], o: Sig = {}) => {
  const fd = new FormData();
  for (const f of files) fd.append("files", f, f.name);
  return api<{ results: Json[]; accepted: number; rejected: number; [k: string]: unknown }>("/api/sources/upload", {
    method: "POST",
    body: fd,
    timeoutMs: 300_000,
    ...o,
  });
};
export const deleteSource = (id: string, o: Sig = {}) =>
  api<{ deleted: boolean; source_id: string; file_deleted: boolean; rebuild_required: boolean }>(`/api/sources/${enc(id)}`, { method: "DELETE", ...o });
/** Registers the bundled synthetic demo sources; `build: true` also starts a build job. */
export const loadDemoSources = (body: { build?: boolean } = {}, o: Sig = {}) =>
  api<Json>("/api/sources/demo", { method: "POST", body, timeoutMs: 120_000, ...o });
/** Starts a build (202 → Job). 409 build_in_progress carries detail.job_id of the running build. */
export const startBuild = (body: { as_of?: string; naive_timezone?: string } = {}, o: Sig = {}) =>
  api<JobStatus>("/api/build", { method: "POST", body, ...o });
export const listJobs = (limit = 20, o: Sig = {}) => api<{ jobs: JobStatus[] }>("/api/jobs", { query: { limit }, ...o });
export const getJob = (id: string, o: Sig = {}) => api<JobStatus>(`/api/jobs/${enc(id)}`, o);
export const getSourceProfile = (id: string, o: Sig = {}) => api<Json>(`/api/sources/${enc(id)}/profile`, o);
export const getMappings = (q: { source_id?: string; status?: "auto" | "confirmed" | "rejected" | "unmapped" | "pending" } = {}, o: Sig = {}) =>
  api<{ warehouse_version: string | null; tables: Json[]; columns: Json[]; [k: string]: unknown }>("/api/mappings", { query: q, ...o });
export const overrideMapping = (body: MappingOverride, o: Sig = {}) => api<Json>("/api/mappings/override", { method: "POST", body, ...o });
export const getQuality = (
  q: { source_id?: string; severity?: "low" | "medium" | "high" | "critical"; issue_type?: string; limit?: number; offset?: number } = {},
  o: Sig = {},
) => api<{ warehouse_version: string; total: number; offset: number; limit: number; issues: Json[]; [k: string]: unknown }>("/api/quality", { query: q, ...o });
export const getEntityReview = (q: { entity_type?: string; include_decided?: boolean } = {}, o: Sig = {}) =>
  api<{ warehouse_version: string; items: Json[]; count: number; [k: string]: unknown }>("/api/entities/review", { query: q, ...o });
export const decideEntityReview = (reviewId: string, body: EntityReviewDecision, o: Sig = {}) =>
  api<Json>(`/api/entities/review/${enc(reviewId)}`, { method: "POST", body, ...o });
export const getRelationships = (o: Sig = {}) => api<{ warehouse_version: string; relationships: Json[]; graph: unknown }>("/api/relationships", o);
export const listTables = (schema: "main" | "raw" = "main", o: Sig = {}) =>
  api<{ warehouse_version: string; schema: string; tables: Json[] }>("/api/tables", { query: { schema }, ...o });
export interface TableRowsQuery {
  schema?: "main" | "raw";
  offset?: number;
  limit?: number;
  record_id?: string;
  column?: string;
  value?: string;
  order_by?: string;
  desc?: boolean;
  include_duplicates?: boolean;
  version?: string;
}
export const getTableRows = (name: string, q: TableRowsQuery = {}, o: Sig = {}) =>
  api<TableRowsPage>(`/api/tables/${enc(name)}/rows`, { query: { ...q }, ...o });

/* ---------------------------------------------------------------- command center */
export interface OverviewQuery {
  /** EN/AZ time expression understood by the backend, or "all" (default "last 30 days") */
  window?: string;
  /** explicit ISO bounds (take precedence over `window`) — the global time window passes these */
  start?: string;
  end?: string;
  site?: string[];
  line?: string[];
}
export const getOverview = (q: OverviewQuery = {}, o: Sig = {}) =>
  api<OverviewResponse>("/api/overview", { query: { ...q }, timeoutMs: 60_000, ...o });

/* ---------------------------------------------------------------- copilot */
export type StoredAnswer = Answer & { answer_id: string; conversation_id: string | null };
export const askCopilot = (body: AskRequest, o: Sig = {}) =>
  api<StoredAnswer>("/api/copilot/ask", { method: "POST", body, timeoutMs: 600_000, ...o });
export interface AnswerSummary {
  answer_id: string;
  conversation_id?: string | null;
  question?: string | null;
  intent?: string | null;
  mode?: string | null;
  abstained?: boolean | null;
  warehouse_version?: string | null;
  evidence_count?: number;
  findings_count?: number;
  claims_supported?: number | null;
  claims_total?: number | null;
  saved_at?: string | null;
  freshness?: { status: FreshnessStatus; changed: number; added: number; current_version?: string | null };
}
export type FreshnessStatus = "current" | "unaffected" | "affected" | "check" | "unknown";
export interface Freshness {
  answer_version?: string | null;
  current_version?: string | null;
  status: FreshnessStatus;
  changed: { source_id: string; file: string; change: "modified" | "removed" }[];
  added: { source_id: string; file: string; tables: string[] }[];
  note?: string;
}
export interface AnswerComparison {
  headline_before: string;
  headline_after: string;
  same_headline: boolean;
  changed: { before: string; after: string }[];
  removed: string[];
  added: string[];
  unchanged: number;
  verified_before: (number | null)[];
  verified_after: (number | null)[];
  version_before?: string | null;
  version_after?: string | null;
}
export const getFreshness = (answerId: string, o: Sig = {}) => api<Freshness>(`/api/answers/${enc(answerId)}/freshness`, o);
export const revalidateAnswer = (answerId: string, o: Sig = {}) =>
  api<{ answer_id: string; new_answer_id: string; freshness: Freshness; comparison: AnswerComparison }>(`/api/answers/${enc(answerId)}/revalidate`, { method: "POST", query: { mode: "offline" }, timeoutMs: 600_000, ...o });
export const listAnswers = (limit = 100, o: Sig = {}) => api<{ answers: AnswerSummary[] }>("/api/answers", { query: { limit }, ...o });
export const getAnswer = (answerId: string, o: Sig = {}) => api<StoredAnswer>(`/api/answers/${enc(answerId)}`, o);
export const listConversations = (o: Sig = {}) => api<{ conversations: ConversationSummary[] }>("/api/conversations", o);
export const getConversation = (id: string, o: Sig = {}) => api<Conversation>(`/api/conversations/${enc(id)}`, o);
export const deleteConversation = (id: string, o: Sig = {}) =>
  api<{ deleted: boolean; conversation_id: string }>(`/api/conversations/${enc(id)}`, { method: "DELETE", ...o });

/* ---------------------------------------------------------------- graph */
export interface TimeRange {
  from?: string;
  to?: string;
}
export const searchGraph = (q: string, opts: { cls?: string; limit?: number } = {}, o: Sig = {}) =>
  api<GraphSearchResponse>("/api/graph/search", { query: { q, ...opts }, ...o });
export const getGraphNode = (id: string, o: Sig = {}) => api<Json>(`/api/graph/node/${enc(id)}`, o);
export const getNeighborhood = (p: { node: string; depth?: number; rels?: string[] } & TimeRange, o: Sig = {}) =>
  api<GraphQueryResponse>("/api/graph/neighborhood", {
    query: { node: p.node, depth: p.depth, rels: p.rels?.join(","), from: p.from, to: p.to },
    ...o,
  });
export const getGraphPath = (a: string, b: string, maxHops?: number, o: Sig = {}) =>
  api<GraphQueryResponse>("/api/graph/path", { query: { a, b, max_hops: maxHops }, ...o });
export const getDependencies = (node: string, direction: "upstream" | "downstream" | "both" = "both", o: Sig = {}) =>
  api<GraphQueryResponse>("/api/graph/dependencies", { query: { node, direction }, ...o });
export const getPropagation = (p: { node: string } & TimeRange, o: Sig = {}) =>
  api<GraphQueryResponse>("/api/graph/propagation", { query: { ...p }, ...o });
export const getGraphTimeline = (p: { node: string } & TimeRange, o: Sig = {}) =>
  api<GraphQueryResponse>("/api/graph/timeline", { query: { ...p }, ...o });
export const getGenealogy = (node: string, o: Sig = {}) => api<GraphQueryResponse>("/api/graph/genealogy", { query: { node }, ...o });
export const getGraphOverview = (scope?: string, o: Sig = {}) => api<Json>("/api/graph/overview", { query: { scope }, ...o });

/* ---------------------------------------------------------------- evidence */
export const getEvidenceRecords = (ids: string[], version?: string, o: Sig = {}) =>
  api<EvidenceRecordsResponse>("/api/evidence/records", { query: { ids, version }, ...o });
export const getDocumentPage = (docId: string, page: number, q: { chunk?: string; scale?: number; image?: boolean } = {}, o: Sig = {}) =>
  api<DocumentPage>(`/api/evidence/document/${enc(docId)}/page/${page}`, { query: { ...q }, timeoutMs: 45_000, ...o });
/** URL of the original document file (for "Open original" links). */
export const documentFileUrl = (docId: string) => buildUrl(`/api/evidence/document/${enc(docId)}/file`);
/** Re-runs the SQL stored in an answer's evidence item, read-only through the SQL guard. */
export const rerunEvidenceSql = (body: SqlRunRequest, o: Sig = {}) =>
  api<SqlRunResponse>("/api/evidence/sql", { method: "POST", body, timeoutMs: 60_000, ...o });

/* ---------------------------------------------------------------- analytics / simulator */
export type AnalyticsResult<D = unknown> = ToolResult<D> & { warehouse_version?: string };
export const runAnalytics = <D = unknown>(tool: AnalyticsToolName, params: Json, o: Sig = {}) =>
  api<AnalyticsResult<D>>(`/api/analytics/${tool}`, { method: "POST", body: params, timeoutMs: 120_000, ...o });

/* ---------------------------------------------------------------- reports */
/** Returns the generated file; save it with saveBlob(blob, filename ?? fallback). */
export const createReport = (body: ReportRequest, o: Sig = {}) => apiDownload("/api/reports", { method: "POST", body, ...o });

/** Accept either a bare array or an {key: array} envelope. */
export function unwrapList<T>(v: T[] | Record<string, unknown> | undefined | null, key?: string): T[] {
  if (!v) return [];
  if (Array.isArray(v)) return v;
  if (key && Array.isArray(v[key])) return v[key] as T[];
  const firstArray = Object.values(v).find(Array.isArray);
  return (firstArray as T[] | undefined) ?? [];
}

/* ---------------------------------------------------------------- learning semantic memory */
export interface TaughtTerm { id: string; term: string; lang: string; metric: string; status: "approved" | "revoked"; source: "human" | "ai"; note?: string | null; by: string; at: string; revoked_by?: string | null; revoked_at?: string | null }
export interface MemoryState {
  terms: TaughtTerm[];
  column_mappings: Record<string, unknown>[];
  table_mappings: Record<string, unknown>[];
  entity_aliases: { entity_type: string; alias: string; canonical_id: string; status: string; by: string; at: string; note?: string | null }[];
  metrics: { metric: string; label: Record<string, string>; formula: string; unit?: string; direction?: string }[];
}
export interface TermSuggestion { metric: string; label: string; why?: string | null; confidence?: string | null; source: "ai" | "similarity" }
export const getMemory = (o: Sig = {}) => api<MemoryState>("/api/memory", o);
export const teachTerm = (body: { term: string; metric: string; lang: string; source: "human" | "ai" }, o: Sig = {}) =>
  api<TaughtTerm>("/api/memory/terms", { method: "POST", body, ...o });
export const changeTerm = (id: string, action: "revoke" | "restore", o: Sig = {}) => api<TaughtTerm>(`/api/memory/terms/${enc(id)}/${action}`, { method: "POST", ...o });
export const suggestTerm = (body: { term: string; lang: string; use_ai: boolean }, o: Sig = {}) =>
  api<{ term: string; ai_available: boolean; suggestions: TermSuggestion[] }>("/api/memory/suggest", { method: "POST", body, timeoutMs: 60_000, ...o });

// ------------------------------------------------------------------------------------------ business rules
export type KpiTarget = { target: number | null; direction?: string; note?: string };
export type BusinessRules = {
  kpi_targets: Record<string, KpiTarget>;
  freshness: { warn_after_days: number };
  privacy: { sensitive_columns: string[]; mask_emails: boolean; mask_phones: boolean };
};
export const getRules = (o?: { signal?: AbortSignal }) => api<BusinessRules>("/api/rules", { signal: o?.signal });
export const putRules = (body: Partial<BusinessRules>) => api<BusinessRules>("/api/rules", { method: "PUT", body });
