"use client";
/**
 * Global evidence inspector state (shared by every module).
 *
 *   const ev = useEvidence();
 *   ev.openRef(ref, scopeRefs)       // an EvidenceRef from an Answer / ToolResult (E# chip)
 *   ev.openRecords(["rec_123"])      // canonical _record_id values → GET /api/evidence/records
 *   ev.openDocument(docId, page)     // a document page → GET /api/evidence/document/{id}/page/{n}
 *
 * <EvidenceScope refs={answer.evidence}> makes E# ids resolvable for chips rendered inside it
 * (E# ids are investigation-scoped, so the scope is per answer / tool result).
 */
import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from "react";
import type { EvidenceRef } from "@/lib/api/types";

export type EvidenceTarget =
  | { type: "ref"; ref: EvidenceRef; scope: EvidenceRef[]; /** stored answer id (ans_…): enables SQL re-run */ answerId?: string | null }
  | { type: "records"; ids: string[]; title?: string }
  | { type: "document"; docId: string; page: number; title?: string };

interface EvidenceApi {
  target: EvidenceTarget | null;
  /** previous targets (for "Back" inside the drawer) */
  history: EvidenceTarget[];
  open: (t: EvidenceTarget) => void;
  openRef: (ref: EvidenceRef, scope?: EvidenceRef[], answerId?: string | null) => void;
  openRecords: (ids: string[], title?: string) => void;
  openDocument: (docId: string, page: number, title?: string) => void;
  back: () => void;
  close: () => void;
}

const Ctx = createContext<EvidenceApi | null>(null);

export function EvidenceProvider({ children }: { children: ReactNode }) {
  const [target, setTarget] = useState<EvidenceTarget | null>(null);
  const [history, setHistory] = useState<EvidenceTarget[]>([]);
  const returnFocus = useRef<HTMLElement | null>(null);

  const targetRef = useRef<EvidenceTarget | null>(null);

  const open = useCallback((t: EvidenceTarget) => {
    const cur = targetRef.current;
    if (cur) setHistory((h) => [...h.slice(-19), cur]);
    else {
      returnFocus.current = document.activeElement as HTMLElement | null;
      setHistory([]);
    }
    targetRef.current = t;
    setTarget(t);
  }, []);

  const back = useCallback(() => {
    const prev = history[history.length - 1] ?? null;
    targetRef.current = prev;
    setTarget(prev);
    setHistory(history.slice(0, -1));
  }, [history]);

  const close = useCallback(() => {
    targetRef.current = null;
    setTarget(null);
    setHistory([]);
    const el = returnFocus.current;
    returnFocus.current = null;
    if (el && document.contains(el)) setTimeout(() => el.focus(), 0);
  }, []);

  const api = useMemo<EvidenceApi>(
    () => ({
      target,
      history,
      open,
      openRef: (ref, scope = [], answerId = null) => open({ type: "ref", ref, scope, answerId }),
      openRecords: (ids, title) => open({ type: "records", ids, title }),
      openDocument: (docId, page, title) => open({ type: "document", docId, page, title }),
      back,
      close,
    }),
    [target, history, open, back, close],
  );

  return <Ctx.Provider value={api}>{children}</Ctx.Provider>;
}

export function useEvidence(): EvidenceApi {
  const c = useContext(Ctx);
  if (!c) throw new Error("useEvidence must be used inside <EvidenceProvider>");
  return c;
}

/* ------------------------------------------------------------------ scope */

interface Scope {
  refs: EvidenceRef[];
  answerId: string | null;
}
const ScopeCtx = createContext<Scope>({ refs: [], answerId: null });

/** Wrap an answer / tool result so its E# chips resolve. Pass `answerId` (ans_…) for stored copilot answers. */
export function EvidenceScope({ refs, answerId = null, children }: { refs: EvidenceRef[]; answerId?: string | null; children: ReactNode }) {
  const value = useMemo(() => ({ refs, answerId }), [refs, answerId]);
  return <ScopeCtx.Provider value={value}>{children}</ScopeCtx.Provider>;
}

export function useEvidenceScope(): EvidenceRef[] {
  return useContext(ScopeCtx).refs;
}

export function useEvidenceScopeAnswerId(): string | null {
  return useContext(ScopeCtx).answerId;
}
