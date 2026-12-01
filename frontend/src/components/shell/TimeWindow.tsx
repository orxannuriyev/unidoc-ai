"use client";
/**
 * Global time window (DESIGN §5.5 "one selection, one time", §7.2 context bar).
 * Stored in the URL as ?win=<expr> (URL is state) via history.replaceState — no useSearchParams,
 * so static prerendering of pages is unaffected. Modules read it with useTimeWindow().
 * Relative expressions are anchored on the warehouse as-of time from GET /api/status when available
 * (historic or synthetic data would otherwise fall outside "last 7 days"), else on the wall clock.
 * Backend calls receive explicit ISO bounds: `start` / `end` from `resolved` (e.g. GET /api/overview?start=&end=).
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { DEFAULT_WINDOW, parseWindow, type ResolvedWindow } from "@/lib/time-window";
import { useStatus } from "@/lib/api/hooks";

interface TimeWindowApi {
  expr: string;
  resolved: ResolvedWindow | null;
  /** ISO bounds ready for query params, or null when the expression is invalid */
  startIso: string | null;
  endIso: string | null;
  /** what "now" means for relative expressions */
  anchor: { at: Date; source: "data" | "clock" };
  setExpr: (expr: string) => void;
}

const Ctx = createContext<TimeWindowApi | null>(null);

function readUrl(): string | null {
  try {
    return new URL(window.location.href).searchParams.get("win");
  } catch {
    return null;
  }
}

export function TimeWindowProvider({ children }: { children: ReactNode }) {
  const [expr, setExprState] = useState(DEFAULT_WINDOW);

  useEffect(() => {
    const fromUrl = readUrl();
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the URL is only readable after hydration
    if (fromUrl && !("error" in parseWindow(fromUrl))) setExprState(fromUrl);
    const onPop = () => {
      const w = readUrl();
      setExprState(w && !("error" in parseWindow(w)) ? w : DEFAULT_WINDOW);
    };
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);

  const setExpr = useCallback((next: string) => {
    setExprState(next);
    try {
      const url = new URL(window.location.href);
      if (next === DEFAULT_WINDOW) url.searchParams.delete("win");
      else url.searchParams.set("win", next);
      window.history.replaceState(window.history.state, "", url);
    } catch {
      /* ignore */
    }
  }, []);

  const status = useStatus();
  const asOf = status.data?.warehouse?.as_of ?? null;

  const value = useMemo<TimeWindowApi>(() => {
    const dataAnchor = asOf ? new Date(asOf) : null;
    const anchor = dataAnchor && !Number.isNaN(dataAnchor.getTime()) ? { at: dataAnchor, source: "data" as const } : { at: new Date(), source: "clock" as const };
    const r = parseWindow(expr, anchor.at);
    const resolved = "error" in r ? null : r;
    return { expr, resolved, startIso: resolved?.start.toISOString() ?? null, endIso: resolved?.end.toISOString() ?? null, anchor, setExpr };
  }, [expr, setExpr, asOf]);

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useTimeWindow(): TimeWindowApi {
  const c = useContext(Ctx);
  if (!c) throw new Error("useTimeWindow must be used inside <TimeWindowProvider>");
  return c;
}
