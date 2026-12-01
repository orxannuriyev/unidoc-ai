/**
 * SSE client for POST endpoints (EventSource only supports GET).
 *
 * Uses fetch + ReadableStream and parses the text/event-stream framing:
 *   event: <name>\n data: <json>\n (data may span several lines) \n\n
 * Comments (":" lines) and retry fields are ignored. Unknown event names are still delivered.
 */
import { ApiError, apiRaw } from "./client";
import type { AskRequest, CopilotStreamEvent } from "./types";

export interface RawSseEvent {
  event: string;
  data: string;
  id?: string;
}

export interface StreamOptions {
  signal?: AbortSignal;
  /** Time allowed until the first byte; the stream itself is not time-limited. Default 30 s. */
  connectTimeoutMs?: number;
}

/** Parse an SSE byte stream into raw events. */
export async function* parseSse(body: ReadableStream<Uint8Array>, signal?: AbortSignal): AsyncGenerator<RawSseEvent> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let event = "message";
  let data: string[] = [];
  let id: string | undefined;

  const flush = (): RawSseEvent | null => {
    if (data.length === 0) {
      event = "message";
      return null;
    }
    const out: RawSseEvent = { event, data: data.join("\n"), id };
    event = "message";
    data = [];
    return out;
  };

  const processLine = (line: string): RawSseEvent | null => {
    if (line === "") return flush();
    if (line.startsWith(":")) return null;
    const colon = line.indexOf(":");
    const field = colon === -1 ? line : line.slice(0, colon);
    let val = colon === -1 ? "" : line.slice(colon + 1);
    if (val.startsWith(" ")) val = val.slice(1);
    if (field === "event") event = val || "message";
    else if (field === "data") data.push(val);
    else if (field === "id") id = val;
    return null;
  };

  try {
    while (true) {
      if (signal?.aborted) return;
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let nl: number;
      while ((nl = buffer.search(/\r\n|\r|\n/)) >= 0) {
        // A lone trailing "\r" may be the first half of "\r\n": wait for more bytes.
        if (buffer[nl] === "\r" && nl === buffer.length - 1) break;
        const line = buffer.slice(0, nl);
        buffer = buffer.slice(nl + (buffer.startsWith("\r\n", nl) ? 2 : 1));
        const ev = processLine(line);
        if (ev) yield ev;
      }
    }
    buffer += decoder.decode();
    for (const line of buffer.split(/\r\n|\r|\n/)) {
      const ev = processLine(line);
      if (ev) yield ev;
    }
    const last = flush();
    if (last) yield last;
  } finally {
    reader.releaseLock();
  }
}

/** POST a JSON body and iterate the SSE response. */
export async function* streamSse(path: string, body: unknown, opts: StreamOptions = {}): AsyncGenerator<RawSseEvent> {
  const { response, cleanup } = await apiRaw(path, {
    method: "POST",
    body,
    signal: opts.signal,
    timeoutMs: opts.connectTimeoutMs ?? 30_000,
    headers: { Accept: "text/event-stream" },
  });
  // Connected: the connect timeout must not cut a long investigation short.
  cleanup();
  if (!response.body) throw new ApiError({ kind: "parse", message: "Streaming is not supported by this browser", path });
  try {
    yield* parseSse(response.body, opts.signal);
  } catch (e) {
    if (opts.signal?.aborted) return;
    throw new ApiError({ kind: "network", message: "The stream was interrupted", path, detail: String(e) });
  }
}

/** Typed copilot stream: POST /api/copilot/stream. */
export async function* streamCopilot(req: AskRequest, opts: StreamOptions = {}): AsyncGenerator<CopilotStreamEvent> {
  for await (const raw of streamSse("/api/copilot/stream", req, opts)) {
    let data: unknown = raw.data;
    try {
      data = JSON.parse(raw.data);
    } catch {
      /* plain-text payload (e.g. answer_delta) */
    }
    yield { event: raw.event, data } as CopilotStreamEvent;
  }
}
