/**
 * Fetch wrapper for the UniDocAI API.
 *
 * - Base URL from NEXT_PUBLIC_API_BASE (default http://localhost:8000); every path starts with /api.
 * - Normalises every failure into ApiError with a `kind` the UI can render honestly:
 *   "network" (backend unreachable), "timeout", "abort", "http" (backend error envelope), "parse".
 * - Timeouts and caller AbortSignals are combined.
 */
import type { ApiErrorBody } from "./types";

export const API_BASE = (process.env.NEXT_PUBLIC_API_BASE ?? "http://localhost:8000").replace(/\/+$/, "");

export type ApiErrorKind = "network" | "timeout" | "abort" | "http" | "parse";

export class ApiError extends Error {
  readonly kind: ApiErrorKind;
  readonly status: number | null;
  readonly code: string;
  readonly detail: unknown;
  readonly path: string;
  /** backend request id (error envelope), quote it when reporting a problem */
  readonly requestId: string | null;

  constructor(opts: { kind: ApiErrorKind; message: string; path: string; status?: number | null; code?: string; detail?: unknown; requestId?: string | null }) {
    super(opts.message);
    this.name = "ApiError";
    this.kind = opts.kind;
    this.status = opts.status ?? null;
    this.code = opts.code ?? opts.kind;
    this.detail = opts.detail;
    this.path = opts.path;
    this.requestId = opts.requestId ?? null;
  }

  /** True when the backend could not be reached at all. */
  get isUnreachable(): boolean {
    return this.kind === "network" || this.kind === "timeout";
  }
}

export function isApiError(e: unknown): e is ApiError {
  return e instanceof ApiError;
}

/** Human, actionable message for an error (DESIGN §9 copy rules: say what happened and what to do). */
export function describeError(e: unknown): { title: string; hint?: string } {
  if (isApiError(e)) {
    switch (e.kind) {
      case "network":
        return { title: "Backend unreachable", hint: `No response from ${API_BASE}. Start the API (uvicorn nexus.api.main:app) and retry.` };
      case "timeout":
        return { title: "The request timed out", hint: "The backend did not answer in time. Retry, or narrow the time window." };
      case "abort":
        return { title: "Request cancelled" };
      case "parse":
        return { title: "Unreadable response", hint: `The backend returned data the UI could not parse (${e.path}).` };
      case "http":
        if (e.status === 404) return { title: e.message || "Not found", hint: `Endpoint or item not found (${e.path}).` };
        if (e.code === "no_warehouse")
          return { title: "No published warehouse yet", hint: "Register sources and run a build in the Data Hub first." };
        if (e.code === "llm_unavailable") return { title: "LLM unavailable", hint: "Use offline (deterministic) mode, or configure an LLM provider key on the backend." };
        return { title: e.message || `Request failed (${e.status})`, hint: e.code && e.code !== "http" ? `Code: ${e.code}` : undefined };
    }
  }
  if (e instanceof Error) return { title: e.message };
  return { title: "Unknown error" };
}

export type QueryValue = string | number | boolean | null | undefined | (string | number)[];

export interface RequestOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  query?: Record<string, QueryValue>;
  /** JSON body (objects) or FormData (uploads). */
  body?: unknown;
  signal?: AbortSignal;
  /** ms; default 20 000. Use 0 to disable. */
  timeoutMs?: number;
  headers?: Record<string, string>;
  /** "json" (default), "blob" (files), "text", or "response" (raw, caller reads body) */
  responseType?: "json" | "blob" | "text" | "response";
}

export function buildUrl(path: string, query?: Record<string, QueryValue>): string {
  const p = path.startsWith("/") ? path : `/${path}`;
  // API_BASE "" = same origin (the site proxies /api to the backend)
  const url = new URL(`${API_BASE}${p}`, typeof window !== "undefined" ? window.location.origin : "http://localhost");
  if (query) {
    for (const [k, v] of Object.entries(query)) {
      if (v === undefined || v === null || v === "") continue;
      // FastAPI list[str] query params are repeated (?ids=a&ids=b); pass a joined string for comma lists.
      if (Array.isArray(v)) for (const item of v) url.searchParams.append(k, String(item));
      else url.searchParams.set(k, String(v));
    }
  }
  return url.toString();
}

/** Combine a caller signal with a timeout. Returns the signal and a cleanup + a flag telling whether the timeout fired. */
function withTimeout(signal: AbortSignal | undefined, timeoutMs: number) {
  const controller = new AbortController();
  let timedOut = false;
  const onAbort = () => controller.abort(signal?.reason);
  if (signal) {
    if (signal.aborted) controller.abort(signal.reason);
    else signal.addEventListener("abort", onAbort, { once: true });
  }
  const timer =
    timeoutMs > 0
      ? setTimeout(() => {
          timedOut = true;
          controller.abort(new DOMException("timeout", "TimeoutError"));
        }, timeoutMs)
      : null;
  return {
    signal: controller.signal,
    timedOut: () => timedOut,
    cleanup: () => {
      if (timer) clearTimeout(timer);
      signal?.removeEventListener("abort", onAbort);
    },
  };
}

async function toHttpError(res: Response, path: string): Promise<ApiError> {
  let code = `http_${res.status}`;
  let message = res.statusText || `HTTP ${res.status}`;
  let detail: unknown;
  let requestId: string | null = null;
  try {
    const text = await res.text();
    if (text) {
      try {
        const body = JSON.parse(text) as Partial<ApiErrorBody> & { detail?: unknown };
        if (body.error) {
          code = body.error.code ?? code;
          message = body.error.message ?? message;
          detail = body.error.detail;
          requestId = body.error.request_id ?? null;
        } else if (body.detail !== undefined) {
          // FastAPI default validation errors: {detail: ...}
          detail = body.detail;
          message = typeof body.detail === "string" ? body.detail : message;
        }
      } catch {
        message = text.slice(0, 300);
      }
    }
  } catch {
    /* body unreadable: keep status text */
  }
  return new ApiError({ kind: "http", status: res.status, code, message, detail, path, requestId });
}

/** Low-level request returning the raw Response (status already checked). */
export async function apiRaw(path: string, opts: RequestOptions = {}): Promise<{ response: Response; cleanup: () => void }> {
  const { method = "GET", query, body, signal, timeoutMs = 20_000, headers = {} } = opts;
  const t = withTimeout(signal, timeoutMs);
  const init: RequestInit = { method, signal: t.signal, headers: { Accept: "application/json", ...headers } };
  if (body !== undefined) {
    if (body instanceof FormData) init.body = body;
    else {
      init.body = JSON.stringify(body);
      (init.headers as Record<string, string>)["Content-Type"] = "application/json";
    }
  }
  let response: Response;
  try {
    response = await fetch(buildUrl(path, query), init);
  } catch (e) {
    t.cleanup();
    if (t.timedOut()) throw new ApiError({ kind: "timeout", message: "Request timed out", path });
    if (signal?.aborted || (e instanceof DOMException && e.name === "AbortError"))
      throw new ApiError({ kind: "abort", message: "Request cancelled", path });
    throw new ApiError({ kind: "network", message: "Backend unreachable", path, detail: String(e) });
  }
  if (!response.ok) {
    t.cleanup();
    throw await toHttpError(response, path);
  }
  return { response, cleanup: t.cleanup };
}

/** Typed JSON request. */
export async function api<T>(path: string, opts: RequestOptions = {}): Promise<T> {
  const { response, cleanup } = await apiRaw(path, opts);
  try {
    const type = opts.responseType ?? "json";
    if (type === "blob") return (await response.blob()) as T;
    if (type === "text") return (await response.text()) as T;
    if (type === "response") return response as T;
    if (response.status === 204) return undefined as T;
    const text = await response.text();
    if (!text) return undefined as T;
    try {
      return JSON.parse(text) as T;
    } catch {
      throw new ApiError({ kind: "parse", message: "Response was not valid JSON", path });
    }
  } catch (e) {
    if (isApiError(e)) throw e;
    if (opts.signal?.aborted) throw new ApiError({ kind: "abort", message: "Request cancelled", path });
    throw new ApiError({ kind: "network", message: "Connection dropped while reading the response", path, detail: String(e) });
  } finally {
    cleanup();
  }
}

/** Download a file response (reports, original documents) and keep the server-provided file name. */
export async function apiDownload(path: string, opts: RequestOptions = {}): Promise<{ blob: Blob; filename: string | null }> {
  const { response, cleanup } = await apiRaw(path, { timeoutMs: 120_000, ...opts });
  try {
    const blob = await response.blob();
    const cd = response.headers.get("content-disposition") ?? "";
    const m = /filename\*?=(?:UTF-8'')?"?([^";]+)"?/i.exec(cd);
    return { blob, filename: m?.[1] ? decodeURIComponent(m[1]) : null };
  } finally {
    cleanup();
  }
}

/** Trigger a browser save for a blob. */
export function saveBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}
