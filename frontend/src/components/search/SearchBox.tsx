"use client";

import { Icon } from "@/components/ui/Icon";
import { useEffect, useRef, useState, type FormEvent } from "react";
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
  examples = [],
}: {
  initial?: string;
  onSearch: (q: string) => void;
  busy?: boolean;
  size?: "lg" | "md";
  mode: CopilotMode;
  onModeChange: (m: CopilotMode) => void;
  autoFocus?: boolean;
  /** questions typed one by one as an animated placeholder while the field is empty */
  examples?: string[];
}) {
  const tx = useTx();
  const [q, setQ] = useState(initial);
  const inputRef = useRef<HTMLInputElement>(null);
  const typed = useTypewriter(q ? [] : examples);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (q.trim()) onSearch(q.trim());
    else inputRef.current?.focus();
  };
  return (
    <form onSubmit={submit} className="w-full">
      <div className={cn("nx-search-ring rounded-2xl p-[2px]", busy ? "nx-search-busy" : examples.length > 0 && "nx-ring-flow")}>
        <div className={cn("flex items-center gap-2 rounded-[14px] bg-surface pl-5 pr-2", size === "lg" ? "h-[76px]" : "h-12")}>
          <div className="relative flex min-w-0 flex-1 items-center">
          {typed !== null && !q && (
            <span aria-hidden className={cn("pointer-events-none absolute inset-y-0 left-0 flex items-center truncate text-muted", size === "lg" ? "text-[20px]" : "text-body")}>
              {typed}
              <span className="nx-caret" />
            </span>
          )}
          <input
            ref={inputRef}
            value={q}
            onChange={(e) => setQ(e.target.value)}
            autoFocus={autoFocus}
            aria-label={tx("Ask a question about your factory", "Zavodunuz haqqında sual verin")}
            placeholder={typed === null ? tx("e.g. Why did production stop yesterday?", "məs. Dünən istehsal niyə dayandı?") : ""}
            className={cn("nx-search-input w-full min-w-0 flex-1 bg-transparent text-primary placeholder:text-muted focus:outline-none", size === "lg" ? "text-[20px]" : "text-body")}
          />
          </div>
          <button
            type="submit"
            disabled={busy}
            className={cn("inline-flex items-center gap-2 rounded-xl bg-accent-fill font-semibold text-accent-on shadow-[0_6px_16px_rgba(37,99,235,0.35)] transition hover:bg-accent-hover disabled:cursor-wait", size === "lg" ? "h-14 px-7 text-[17px]" : "h-9 px-4 text-label")}
          >
            <svg aria-hidden width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><circle cx="11" cy="11" r="7" /><path d="m20 20-3.5-3.5" /></svg>
            {busy ? tx("Searching…", "Axtarılır…") : tx("Search", "Axtar")}
          </button>
        </div>
      </div>
      <div className="mt-3 flex items-center justify-center gap-3 text-[14px] text-secondary">
        <span>{tx("Answer with", "Cavab rejimi")}</span>
        <div role="radiogroup" aria-label={tx("Answer with", "Cavab rejimi")} className="inline-flex rounded-full bg-sunken p-1">
          {(["offline", "llm"] as const).map((m) => (
            <button
              key={m}
              type="button"
              role="radio"
              aria-checked={mode === m}
              onClick={() => onModeChange(m)}
              title={m === "offline" ? tx("Rule-based engine with the same checks", "Eyni yoxlamalarla qayda əsaslı mühərrik") : tx("AI writes the answer from verified results", "AI cavabı yoxlanılmış nəticələrdən yazır")}
              className={cn(
                "nx-mode-btn rounded-full px-4 py-1.5 text-[14px] font-medium transition-all",
                mode === m ? "bg-surface text-accent-fg shadow-[0_2px_8px_rgba(15,29,49,0.12)]" : "text-secondary hover:text-primary",
              )}
            >
              {m === "offline" ? tx("Standard", "Standart") : <span className="inline-flex items-center gap-1"><Icon name="sparkle" size={14} /> AI</span>}
            </button>
          ))}
        </div>
      </div>
    </form>
  );
}

/** Types each example, pauses, deletes, moves on. null = no examples (or reduced motion): use the static placeholder. */
function useTypewriter(examples: string[]): string | null {
  const [text, setText] = useState("");
  const key = examples.join("|");
  const reduce = typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
  useEffect(() => {
    if (!examples.length || reduce) return;
    let i = 0;
    let n = 0;
    let dir = 1;
    let t: ReturnType<typeof setTimeout>;
    const step = () => {
      const full = examples[i % examples.length]!;
      n += dir;
      setText(full.slice(0, n));
      if (dir === 1 && n >= full.length) {
        dir = -1;
        t = setTimeout(step, 1800);
        return;
      }
      if (dir === -1 && n <= 0) {
        dir = 1;
        i += 1;
        t = setTimeout(step, 350);
        return;
      }
      t = setTimeout(step, dir === 1 ? 45 + Math.random() * 40 : 18);
    };
    t = setTimeout(step, 600);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, reduce]);
  return examples.length && !reduce ? text : null;
}
