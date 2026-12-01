"use client";

import { Icon } from "@/components/ui/Icon";
import { useRef, useState, type FormEvent } from "react";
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
  variant = "default",
}: {
  initial?: string;
  onSearch: (q: string) => void;
  busy?: boolean;
  size?: "lg" | "md";
  mode: CopilotMode;
  onModeChange: (m: CopilotMode) => void;
  autoFocus?: boolean;
  /** "hero" = frosted glass card on the night-sky home page, with the answer mode inside the card */
  variant?: "default" | "hero";
}) {
  const tx = useTx();
  const [q, setQ] = useState(initial);
  const inputRef = useRef<HTMLInputElement>(null);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (q.trim()) onSearch(q.trim());
    else inputRef.current?.focus();
  };
  if (variant === "hero") {
    return (
      <form onSubmit={submit} className="nx-glass-light w-full rounded-[24px] p-3 text-left">
        <input
          ref={inputRef}
          value={q}
          onChange={(e) => setQ(e.target.value)}
          autoFocus={autoFocus}
          aria-label={tx("Ask a question about your factory", "Zavodunuz haqqında sual verin")}
          placeholder={tx("Ask: “Why did production stop yesterday?”", "Soruşun: “Dünən istehsal niyə dayandı?”")}
          className="nx-search-input h-14 w-full bg-transparent px-3 text-[18px] text-[#1F1F1F] placeholder:text-[#7C8594] focus:outline-none"
        />
        <div className="flex items-center gap-2 px-1 pt-1">
          {(["offline", "llm"] as const).map((m) => (
            <button
              key={m}
              type="button"
              role="radio"
              aria-checked={mode === m}
              onClick={() => onModeChange(m)}
              title={m === "offline" ? tx("Rule-based engine with the same checks", "Eyni yoxlamalarla qayda əsaslı mühərrik") : tx("AI writes the answer from verified results", "AI cavabı yoxlanılmış nəticələrdən yazır")}
              className={cn(
                "nx-mode-btn inline-flex h-9 items-center gap-1.5 rounded-full border px-3.5 text-[14px] font-medium",
                mode === m ? "border-[#BFD3FB] bg-white text-[#1D4ED8] shadow-[0_2px_8px_rgba(37,99,235,0.15)]" : "border-[#E3E7EE] bg-white/60 text-[#5B616B] hover:bg-white",
              )}
            >
              {m === "offline" ? <><Icon name="checkCircle" size={15} /> {tx("Standard", "Standart")}</> : <><Icon name="sparkle" size={15} /> AI</>}
            </button>
          ))}
          <span className="ml-1 hidden text-[13px] text-[#7C8594] sm:inline">{tx("answers cite the original records", "cavablar orijinal qeydlərə istinad edir")}</span>
          <button
            type="submit"
            disabled={busy}
            aria-label={tx("Search", "Axtar")}
            className="ml-auto inline-flex size-11 items-center justify-center rounded-full bg-[#2563EB] text-white shadow-[0_8px_20px_rgba(37,99,235,0.45)] transition hover:bg-[#1D4ED8] disabled:cursor-wait"
          >
            <Icon name="arrowRight" size={20} strokeWidth={2} />
          </button>
        </div>
      </form>
    );
  }
  return (
    <form onSubmit={submit} className="w-full">
      <div className={cn("nx-search-ring rounded-2xl p-[2px]", busy && "nx-search-busy")}>
        <div className={cn("flex items-center gap-2 rounded-[14px] bg-surface pl-5 pr-2", size === "lg" ? "h-[76px]" : "h-12")}>
          <input
            ref={inputRef}
            value={q}
            onChange={(e) => setQ(e.target.value)}
            autoFocus={autoFocus}
            aria-label={tx("Ask a question about your factory", "Zavodunuz haqqında sual verin")}
            placeholder={tx("e.g. Why did production stop yesterday?", "məs. Dünən istehsal niyə dayandı?")}
            className={cn("nx-search-input min-w-0 flex-1 bg-transparent text-primary placeholder:text-muted focus:outline-none", size === "lg" ? "text-[20px]" : "text-body")}
          />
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
