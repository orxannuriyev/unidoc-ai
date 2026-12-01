"use client";

import { useState, type FormEvent } from "react";
import { cn } from "@/lib/cn";
import { useTx } from "@/lib/i18n";
import type { CopilotMode } from "@/lib/api/types";

/** Large gradient-bordered search field with the Free / AI mode switch. */
export function SearchBox({
  initial = "",
  onSearch,
  busy = false,
  size = "lg",
  mode,
  onModeChange,
  autoFocus = false,
}: {
  initial?: string;
  onSearch: (q: string) => void;
  busy?: boolean;
  size?: "lg" | "md";
  mode: CopilotMode;
  onModeChange: (m: CopilotMode) => void;
  autoFocus?: boolean;
}) {
  const tx = useTx();
  const [q, setQ] = useState(initial);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (q.trim()) onSearch(q.trim());
  };
  return (
    <form onSubmit={submit} className="w-full">
      <div className={cn("nx-search-ring rounded-2xl p-[2px]", busy && "nx-search-busy")}>
        <div className={cn("flex items-center gap-2 rounded-[14px] bg-surface pl-5 pr-2", size === "lg" ? "h-16" : "h-12")}>
          <input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            autoFocus={autoFocus}
            aria-label={tx("Ask a question about your factory", "Zavodunuz haqqında sual verin")}
            placeholder={tx("e.g. Why did production stop yesterday?", "məs. Dünən istehsal niyə dayandı?")}
            className={cn("nx-search-input min-w-0 flex-1 bg-transparent text-primary placeholder:text-muted focus:outline-none", size === "lg" ? "text-[18px]" : "text-body")}
          />
          <button
            type="submit"
            disabled={!q.trim() || busy}
            className={cn("inline-flex items-center gap-2 rounded-xl bg-accent-fill font-semibold text-accent-on transition hover:bg-accent-hover disabled:opacity-60", size === "lg" ? "h-12 px-5 text-body" : "h-9 px-4 text-label")}
          >
            <svg aria-hidden width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5" /></svg>
            {busy ? tx("Searching…", "Axtarılır…") : tx("Search", "Axtar")}
          </button>
        </div>
      </div>
      <div className="mt-2.5 flex items-center justify-center gap-2 text-meta text-secondary">
        <span>{tx("Answer with", "Cavab rejimi")}:</span>
        {(["offline", "llm"] as const).map((m) => (
          <button
            key={m}
            type="button"
            onClick={() => onModeChange(m)}
            aria-pressed={mode === m}
            className={cn("rounded-full px-3 py-0.5 transition-colors", mode === m ? "bg-accent-subtle font-semibold text-accent-fg" : "hover:bg-hover")}
          >
            {m === "offline" ? tx("Rule-based (free)", "Qayda əsaslı (pulsuz)") : tx("AI (≈ $0.01)", "AI (≈ $0.01)")}
          </button>
        ))}
      </div>
    </form>
  );
}
