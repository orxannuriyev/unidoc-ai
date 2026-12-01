"use client";
/**
 * React Query hooks, one per endpoint. Query keys live in `qk` so modules can invalidate precisely
 * (e.g. after a build job finishes: queryClient.invalidateQueries({ queryKey: qk.status })).
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient, type UseQueryOptions } from "@tanstack/react-query";
import * as ep from "./endpoints";
import { ApiError } from "./client";
import { streamCopilot } from "./sse";
import type {
  AnalyticsToolName,
  AskRequest,
  EntityReviewDecision,
  EvidenceRef,
  Finding,
  MappingOverride,
  ReportRequest,
  SqlRunRequest,
  TraceStep,
} from "./types";

export const qk = {
  health: ["health"] as const,
  status: ["status"] as const,
  sources: ["sources"] as const,
  job: (id: string) => ["job", id] as const,
  profile: (id: string) => ["profile", id] as const,
  mappings: ["mappings"] as const,
  quality: ["quality"] as const,
  entityReview: ["entityReview"] as const,
  relationships: ["relationships"] as const,
  tables: ["tables"] as const,
  tableRows: (name: string, q: object) => ["tableRows", name, q] as const,
  overview: (q: object) => ["overview", q] as const,
  answer: (id: string) => ["answer", id] as const,
  conversations: ["conversations"] as const,
  conversation: (id: string) => ["conversation", id] as const,
  graphSearch: (q: string) => ["graph", "search", q] as const,
  graphNode: (id: string) => ["graph", "node", id] as const,
  neighborhood: (p: object) => ["graph", "neighborhood", p] as const,
  graphPath: (a: string, b: string) => ["graph", "path", a, b] as const,
  dependencies: (n: string) => ["graph", "deps", n] as const,
  propagation: (p: object) => ["graph", "propagation", p] as const,
  graphTimeline: (p: object) => ["graph", "timeline", p] as const,
  graphOverview: ["graph", "overview"] as const,
  evidenceRecords: (ids: string[]) => ["evidence", "records", [...ids].sort().join(",")] as const,
  documentPage: (doc: string, page: number) => ["evidence", "doc", doc, page] as const,
  tools: ["tools"] as const,
  evalResults: ["eval"] as const,
};

type Opts<T> = Omit<UseQueryOptions<T, ApiError>, "queryKey" | "queryFn">;

/* ---------------------------------------------------------------- system */
export const useHealth = (o?: Opts<Awaited<ReturnType<typeof ep.getHealth>>>) =>
  useQuery({ queryKey: qk.health, queryFn: ({ signal }) => ep.getHealth({ signal }), ...o });

/** Polls /api/status every 15 s (30 s while the backend is down) — drives the provenance strip. */
export const useStatus = () =>
  useQuery<Awaited<ReturnType<typeof ep.getStatus>>, ApiError>({
    queryKey: qk.status,
    queryFn: ({ signal }) => ep.getStatus({ signal }),
    refetchInterval: (q) => (q.state.status === "error" ? 30_000 : 15_000),
    retry: 0,
    staleTime: 10_000,
  });

/* ---------------------------------------------------------------- data hub */
export const useSources = () => useQuery({ queryKey: qk.sources, queryFn: ({ signal }) => ep.listSources({ signal }) });
export const useSourceProfile = (id: string | null) =>
  useQuery({ queryKey: qk.profile(id ?? ""), queryFn: ({ signal }) => ep.getSourceProfile(id!, { signal }), enabled: !!id });
export const useMappings = (q: Parameters<typeof ep.getMappings>[0] = {}) =>
  useQuery({ queryKey: [...qk.mappings, q], queryFn: ({ signal }) => ep.getMappings(q, { signal }) });
export const useQuality = (q: Parameters<typeof ep.getQuality>[0] = {}) =>
  useQuery({ queryKey: [...qk.quality, q], queryFn: ({ signal }) => ep.getQuality(q, { signal }), placeholderData: (prev) => prev });
export const useEntityReview = (q: Parameters<typeof ep.getEntityReview>[0] = {}) =>
  useQuery({ queryKey: [...qk.entityReview, q], queryFn: ({ signal }) => ep.getEntityReview(q, { signal }) });
export const useRelationships = () => useQuery({ queryKey: qk.relationships, queryFn: ({ signal }) => ep.getRelationships({ signal }) });
export const useTables = (schema: "main" | "raw" = "main") =>
  useQuery({ queryKey: [...qk.tables, schema], queryFn: ({ signal }) => ep.listTables(schema, { signal }) });
export const useTableRows = (name: string | null, q: ep.TableRowsQuery = {}) =>
  useQuery({
    queryKey: qk.tableRows(name ?? "", q),
    queryFn: ({ signal }) => ep.getTableRows(name!, q, { signal }),
    enabled: !!name,
    placeholderData: (prev) => prev,
  });

/** Polls a job every 1.5 s until it reaches a terminal state (succeeded / failed). */
export const useJob = (id: string | null) =>
  useQuery({
    queryKey: qk.job(id ?? ""),
    queryFn: ({ signal }) => ep.getJob(id!, { signal }),
    enabled: !!id,
    refetchInterval: (q) => {
      const s = q.state.data?.status;
      return s === "succeeded" || s === "failed" ? false : 1_500;
    },
  });

export function useDataHubMutations() {
  const qc = useQueryClient();
  const refreshHub = () => {
    for (const key of [qk.sources, qk.mappings, qk.quality, qk.entityReview, qk.tables, qk.status]) qc.invalidateQueries({ queryKey: key });
  };
  return {
    upload: useMutation({ mutationFn: (files: File[]) => ep.uploadSources(files), onSuccess: refreshHub }),
    remove: useMutation({ mutationFn: (id: string) => ep.deleteSource(id), onSuccess: refreshHub }),
    loadDemo: useMutation({ mutationFn: (b: { build?: boolean } = {}) => ep.loadDemoSources(b), onSuccess: refreshHub }),
    build: useMutation({ mutationFn: (b: Parameters<typeof ep.startBuild>[0] = {}) => ep.startBuild(b) }),
    overrideMapping: useMutation({ mutationFn: (b: MappingOverride) => ep.overrideMapping(b), onSuccess: refreshHub }),
    decideEntity: useMutation({
      mutationFn: ({ reviewId, ...b }: EntityReviewDecision & { reviewId: string }) => ep.decideEntityReview(reviewId, b),
      onSuccess: refreshHub,
    }),
    /** call when a build job succeeds: everything versioned must refetch */
    refreshAll: () => qc.invalidateQueries(),
    refreshHub,
  };
}

/* ---------------------------------------------------------------- command center */
export const useOverview = (q: ep.OverviewQuery, opts: { enabled?: boolean } = {}) =>
  useQuery({ queryKey: qk.overview(q), queryFn: ({ signal }) => ep.getOverview(q, { signal }), enabled: opts.enabled ?? true });

/* ---------------------------------------------------------------- copilot */
export const useConversations = () =>
  useQuery({ queryKey: qk.conversations, queryFn: ({ signal }) => ep.listConversations({ signal }) });
export const useConversation = (id: string | null) =>
  useQuery({ queryKey: qk.conversation(id ?? ""), queryFn: ({ signal }) => ep.getConversation(id!, { signal }), enabled: !!id });
export const useAnswers = () => useQuery({ queryKey: ["answers"], queryFn: ({ signal }) => ep.listAnswers(100, { signal }) });
export const useAnswer = (answerId: string | null) =>
  useQuery({ queryKey: qk.answer(answerId ?? ""), queryFn: ({ signal }) => ep.getAnswer(answerId!, { signal }), enabled: !!answerId, staleTime: Infinity });
export function useAsk() {
  const qc = useQueryClient();
  return useMutation<ep.StoredAnswer, ApiError, AskRequest>({
    mutationFn: (b) => ep.askCopilot(b),
    onSuccess: () => { qc.invalidateQueries({ queryKey: qk.conversations }); qc.invalidateQueries({ queryKey: ["answers"] }); },
  });
}
export function useDeleteConversation() {
  const qc = useQueryClient();
  return useMutation({ mutationFn: (id: string) => ep.deleteConversation(id), onSuccess: () => qc.invalidateQueries({ queryKey: qk.conversations }) });
}

export interface CopilotStreamState {
  phase: "idle" | "streaming" | "done" | "error" | "cancelled";
  statusText: string | null;
  understanding: Record<string, unknown> | null;
  plan: Record<string, unknown> | null;
  /** tool_call / tool_result steps in arrival order */
  steps: (TraceStep | Record<string, unknown>)[];
  evidence: EvidenceRef[];
  findings: Finding[];
  /** concatenated answer_delta text */
  draft: string;
  answer: ep.StoredAnswer | null;
  /** warehouse version / conversation announced by the first status event */
  conversationId: string | null;
  error: ApiError | { code?: string; message?: string; detail?: unknown } | null;
}

const initialStream: CopilotStreamState = {
  phase: "idle",
  statusText: null,
  understanding: null,
  plan: null,
  steps: [],
  evidence: [],
  findings: [],
  draft: "",
  answer: null,
  conversationId: null,
  error: null,
};

/**
 * Streams POST /api/copilot/stream and accumulates the events.
 * `start()` aborts any previous run; `cancel()` aborts the current one. Unmount aborts too.
 */
export function useCopilotStream() {
  const [state, setState] = useState<CopilotStreamState>(initialStream);
  const ctrl = useRef<AbortController | null>(null);
  const qc = useQueryClient();

  useEffect(() => () => ctrl.current?.abort(), []);

  const cancel = useCallback(() => {
    ctrl.current?.abort();
    setState((s) => (s.phase === "streaming" ? { ...s, phase: "cancelled" } : s));
  }, []);

  const start = useCallback(
    async (req: AskRequest) => {
      ctrl.current?.abort();
      const c = new AbortController();
      ctrl.current = c;
      setState({ ...initialStream, phase: "streaming" });
      try {
        for await (const ev of streamCopilot(req, { signal: c.signal })) {
          if (c.signal.aborted) return;
          setState((s) => {
            switch (ev.event) {
              case "status":
                return {
                  ...s,
                  statusText: (ev.data.message as string | undefined) ?? (ev.data.stage as string | undefined) ?? s.statusText,
                  conversationId: (ev.data.conversation_id as string | undefined) ?? s.conversationId,
                };
              case "understanding":
                return { ...s, understanding: ev.data };
              case "plan":
                return { ...s, plan: ev.data };
              case "tool_call":
              case "tool_result":
                return { ...s, steps: [...s.steps, { ...ev.data, kind: (ev.data as TraceStep).kind ?? ev.event }] };
              case "evidence":
                return { ...s, evidence: [...s.evidence.filter((e) => e.id !== ev.data.id), ev.data] };
              case "finding":
                return { ...s, findings: [...s.findings, ev.data] };
              case "answer_delta": {
                const d = typeof ev.data === "string" ? ev.data : (ev.data.text ?? ev.data.delta ?? "");
                return { ...s, draft: s.draft + d };
              }
              case "answer":
                return { ...s, answer: ev.data, conversationId: ev.data.conversation_id ?? s.conversationId, phase: "done" };
              case "done":
                return s;
              case "error":
                return { ...s, error: ev.data, phase: "error" };
              default:
                return s;
            }
          });
        }
        setState((s) => (s.phase === "streaming" ? { ...s, phase: s.answer ? "done" : "error", error: s.answer ? null : { message: "The stream ended without an answer." } } : s));
        qc.invalidateQueries({ queryKey: qk.conversations });
        qc.invalidateQueries({ queryKey: ["answers"] });
      } catch (e) {
        if (c.signal.aborted) return;
        setState((s) => ({ ...s, phase: "error", error: e as ApiError }));
      }
    },
    [qc],
  );

  return { ...state, start, cancel };
}

/* ---------------------------------------------------------------- graph */
export const useGraphSearch = (q: string, opts: { cls?: string; limit?: number } = {}) =>
  useQuery({
    queryKey: [...qk.graphSearch(q), opts],
    queryFn: ({ signal }) => ep.searchGraph(q, opts, { signal }),
    enabled: q.trim().length >= 2,
    staleTime: 30_000,
  });
export const useGraphNode = (id: string | null) =>
  useQuery({ queryKey: qk.graphNode(id ?? ""), queryFn: ({ signal }) => ep.getGraphNode(id!, { signal }), enabled: !!id });
export const useNeighborhood = (p: Parameters<typeof ep.getNeighborhood>[0] | null) =>
  useQuery({ queryKey: qk.neighborhood(p ?? {}), queryFn: ({ signal }) => ep.getNeighborhood(p!, { signal }), enabled: !!p?.node });
export const useGraphPath = (a: string | null, b: string | null, maxHops?: number) =>
  useQuery({ queryKey: [...qk.graphPath(a ?? "", b ?? ""), maxHops], queryFn: ({ signal }) => ep.getGraphPath(a!, b!, maxHops, { signal }), enabled: !!a && !!b });
export const useDependencies = (node: string | null, direction: "upstream" | "downstream" | "both" = "both") =>
  useQuery({ queryKey: [...qk.dependencies(node ?? ""), direction], queryFn: ({ signal }) => ep.getDependencies(node!, direction, { signal }), enabled: !!node });
export const usePropagation = (p: Parameters<typeof ep.getPropagation>[0] | null) =>
  useQuery({ queryKey: qk.propagation(p ?? {}), queryFn: ({ signal }) => ep.getPropagation(p!, { signal }), enabled: !!p?.node });
export const useGraphTimeline = (p: Parameters<typeof ep.getGraphTimeline>[0] | null) =>
  useQuery({ queryKey: qk.graphTimeline(p ?? {}), queryFn: ({ signal }) => ep.getGraphTimeline(p!, { signal }), enabled: !!p?.node });
export const useGraphOverview = (scope?: string) =>
  useQuery({ queryKey: [...qk.graphOverview, scope ?? ""], queryFn: ({ signal }) => ep.getGraphOverview(scope, { signal }) });

/* ---------------------------------------------------------------- evidence */
export const useEvidenceRecords = (ids: string[], version?: string) =>
  useQuery({
    queryKey: [...qk.evidenceRecords(ids), version ?? ""],
    queryFn: ({ signal }) => ep.getEvidenceRecords(ids, version, { signal }),
    enabled: ids.length > 0,
  });
export const useDocumentPage = (docId: string | null, page: number | null, chunk?: string) =>
  useQuery({
    queryKey: [...qk.documentPage(docId ?? "", page ?? 0), chunk ?? ""],
    queryFn: ({ signal }) => ep.getDocumentPage(docId!, page!, { chunk }, { signal }),
    enabled: !!docId && !!page,
    staleTime: Infinity,
  });
export const useRerunSql = () => useMutation({ mutationFn: (b: SqlRunRequest) => ep.rerunEvidenceSql(b) });

/* ---------------------------------------------------------------- analytics / simulator / reports */
export const useTools = () => useQuery({ queryKey: qk.tools, queryFn: ({ signal }) => ep.listTools({ signal }), staleTime: Infinity });
export const useAnalytics = <D = unknown>(tool: AnalyticsToolName) =>
  useMutation({ mutationFn: (params: Record<string, unknown>) => ep.runAnalytics<D>(tool, params) });
export const useSimulate = () => useMutation({ mutationFn: (b: Record<string, unknown>) => ep.simulate(b) });
export const useSimulateCompare = () => useMutation({ mutationFn: (b: Parameters<typeof ep.simulateCompare>[0]) => ep.simulateCompare(b) });
export const useCreateReport = () => useMutation({ mutationFn: (b: ReportRequest) => ep.createReport(b) });
export const useEvalResults = () => useQuery({ queryKey: qk.evalResults, queryFn: ({ signal }) => ep.getEvalResults({ signal }) });
