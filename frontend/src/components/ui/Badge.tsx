"use client";
/**
 * Badges: soft pills (theme v3), bilingual labels. Every status badge pairs hue with a glyph and words.
 */
import { Icon } from "./Icon";
import type { ReactNode } from "react";
import { useTx } from "@/lib/i18n";
import { cn } from "@/lib/cn";
import type { CauseBasis, FindingStatus, Severity } from "@/lib/api/types";
import { EvidenceGlyph, SeverityGlyph } from "./Glyph";

const base = "inline-flex items-center gap-1.5 h-7 px-2.5 rounded-full text-[13px] font-medium whitespace-nowrap align-middle";

export function Tag({ children, className, title }: { children: ReactNode; className?: string; title?: string }) {
  return (
    <span className={cn(base, "bg-sunken text-secondary", className)} title={title}>
      {children}
    </span>
  );
}

/* ------------------------------------------------------------------ evidence state */

export const EVIDENCE_LABEL: Record<FindingStatus, string> = {
  verified: "Verified",
  inferred: "Inferred",
  insufficient_evidence: "Insufficient evidence",
};
const EVIDENCE_LABEL_AZ: Record<FindingStatus, string> = { verified: "Təsdiqlənib", inferred: "Ehtimal", insufficient_evidence: "Sübut kifayət deyil" };

const EV_CLASS: Record<FindingStatus, string> = {
  verified: "text-ev-verified-fg bg-ev-verified-subtle border-solid",
  inferred: "text-ev-inferred-fg bg-ev-inferred-subtle border-dashed",
  insufficient_evidence: "text-ev-insufficient-fg bg-ev-insufficient-subtle border-dotted",
};
const EV_BORDER: Record<FindingStatus, string> = {
  verified: "var(--nx-evidence-verified-glyph)",
  inferred: "var(--nx-evidence-inferred-glyph)",
  insufficient_evidence: "var(--nx-evidence-insufficient-glyph)",
};

/** Verified / inferred / insufficient evidence: glyph + border stroke style + words. */
export function EvidenceStatusBadge({ status, compact = false, className }: { status: FindingStatus; compact?: boolean; className?: string }) {
  const tx = useTx();
  const label = tx(EVIDENCE_LABEL[status], EVIDENCE_LABEL_AZ[status]);
  return (
    <span className={cn(base, "border", EV_CLASS[status], className)} style={{ borderColor: EV_BORDER[status] }}>
      {!compact && <EvidenceGlyph status={status} size={10} />}
      {label}
    </span>
  );
}

/* ------------------------------------------------------------------ cause basis */

/** DESIGN §5.4: association is not causation, visibly — labelled in words. */
export const BASIS_LABEL: Record<CauseBasis, { label: string; hint: string }> = {
  documented: { label: "Documented", hint: "A record or document explicitly states this cause." },
  statistical: { label: "Association", hint: "Statistical association found by analysis — not proven causation." },
  temporal: { label: "Preceded in time", hint: "Happened before the event — order in time, not proven causation." },
  hypothesis: { label: "Hypothesis", hint: "A plausible explanation not yet supported by records." },
};
const BASIS_AZ: Record<CauseBasis, { label: string; hint: string }> = {
  documented: { label: "Sənədləşdirilib", hint: "Qeyd və ya sənəd bu səbəbi açıq şəkildə göstərir." },
  statistical: { label: "Statistik əlaqə", hint: "Analizlə tapılan əlaqə — sübut olunmuş səbəb deyil." },
  temporal: { label: "Əvvəl baş verib", hint: "Hadisədən əvvəl baş verib — zaman ardıcıllığıdır, sübut olunmuş səbəb deyil." },
  hypothesis: { label: "Fərziyyə", hint: "Qeydlərlə hələ təsdiqlənməmiş ehtimal olunan izah." },
};

export function CauseBasisBadge({ basis, className }: { basis: CauseBasis; className?: string }) {
  const tx = useTx();
  const b = tx("en", "az") === "az" ? BASIS_AZ[basis] : BASIS_LABEL[basis];
  const strong = basis === "documented";
  return (
    <span
      className={cn(base, "border bg-surface", strong ? "border-line-strong text-primary" : "border-line text-secondary", basis === "hypothesis" && "italic", className)}
      title={b.hint}
    >
      <span aria-hidden>
        <Icon name={basis === "documented" ? "fileText" : basis === "statistical" ? "activity" : basis === "temporal" ? "clock" : "help"} size={12} />
      </span>
      {b.label}
      <span className="sr-only">: {b.hint}</span>
    </span>
  );
}

/* ------------------------------------------------------------------ severity */

export const SEVERITY_LABEL: Record<Severity, string> = { critical: "Critical", high: "High", medium: "Medium", low: "Low" };

const SEVERITY_AZ: Record<Severity, string> = { critical: "Kritik", high: "Yüksək", medium: "Orta", low: "Aşağı" };

export function SeverityBadge({ severity, className }: { severity: Severity; className?: string }) {
  const tx = useTx();
  const cls: Record<Severity, string> = {
    critical: "text-sev-critical-fg bg-sev-critical-subtle",
    high: "text-sev-high-fg bg-sev-high-subtle",
    medium: "text-sev-medium-fg bg-sev-medium-subtle",
    low: "text-sev-low-fg bg-sev-low-subtle",
  };
  return (
    <span className={cn(base, cls[severity], className)}>
      <SeverityGlyph severity={severity} size={10} />
      {tx(SEVERITY_LABEL[severity], SEVERITY_AZ[severity])}
    </span>
  );
}

/* ------------------------------------------------------------------ provenance */

/** Always visible when the backend reports synthetic data (CLAUDE.md non-negotiable). */
export function SyntheticBadge({ className }: { className?: string }) {
  const tx = useTx();
  return (
    <span
      className={cn(base, "bg-[#FEF3C7] text-[#B45309] font-semibold", className)}
      title="This warehouse contains synthetic (generated) data, not real plant observations."
    >
      {tx("Demo data", "Demo data")}
    </span>
  );
}

export function ModeBadge({ mode, available, className }: { mode: "llm" | "offline" | string | null | undefined; available?: boolean; className?: string }) {
  const tx = useTx();
  const offline = mode !== "llm";
  return (
    <span
      className={cn(base, offline ? "bg-sunken text-secondary" : "bg-[#EEF2FF] text-[#4F46E5] font-semibold", className)}
      title={offline ? "No language model in use: answers come from the rule-based planner and deterministic tools." : "Answers are planned and written by a language model, grounded in tool results."}
    >
      {offline ? (available === false ? tx("AI unavailable — rule-based", "AI yoxdur — Standart rejim") : tx("Rule-based", "Standart")) : "AI"}
    </span>
  );
}

export function VersionBadge({ version, className }: { version: string | null | undefined; className?: string }) {
  return (
    <span className={cn(base, "border border-line text-secondary bg-surface", className)} title="Warehouse version: data, graph and document index are versioned together.">
      <span className="text-muted">Data version</span>
      <span className="font-mono text-locator text-primary">{version ?? "none"}</span>
    </span>
  );
}

/** Small count badge (e.g. pending reviews on the rail). */
export function CountBadge({ count, label }: { count: number; label: string }) {
  if (count <= 0) return null;
  return (
    <span className="inline-flex min-w-5 h-5 items-center justify-center rounded-full bg-accent-fill text-accent-on text-label px-1.5 tnum" aria-label={`${count} ${label}`}>
      {count > 99 ? "99+" : count}
    </span>
  );
}
