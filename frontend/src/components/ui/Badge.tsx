/**
 * Badges. Radius 2 px (things you pick up), never pills (DESIGN §6.6). Sentence case.
 * Every status badge pairs hue with a glyph and words.
 */
import type { ReactNode } from "react";
import { cn } from "@/lib/cn";
import type { CauseBasis, FindingStatus, Severity } from "@/lib/api/types";
import { EvidenceGlyph, SeverityGlyph } from "./Glyph";

const base = "inline-flex items-center gap-1 h-6 px-1.5 rounded-xs text-label whitespace-nowrap align-middle";

export function Tag({ children, className, title }: { children: ReactNode; className?: string; title?: string }) {
  return (
    <span className={cn(base, "border border-line text-secondary bg-surface", className)} title={title}>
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
  return (
    <span className={cn(base, "border", EV_CLASS[status], className)} style={{ borderColor: EV_BORDER[status] }}>
      <EvidenceGlyph status={status} size={10} />
      {compact ? <span className="sr-only">{EVIDENCE_LABEL[status]}</span> : EVIDENCE_LABEL[status]}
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

export function CauseBasisBadge({ basis, className }: { basis: CauseBasis; className?: string }) {
  const b = BASIS_LABEL[basis];
  const strong = basis === "documented";
  return (
    <span
      className={cn(base, "border bg-surface", strong ? "border-line-strong text-primary" : "border-line text-secondary", basis === "hypothesis" && "italic", className)}
      title={b.hint}
    >
      <span aria-hidden className="font-mono text-locator">
        {basis === "documented" ? "doc" : basis === "statistical" ? "≈" : basis === "temporal" ? "→t" : "?"}
      </span>
      {b.label}
      <span className="sr-only">: {b.hint}</span>
    </span>
  );
}

/* ------------------------------------------------------------------ severity */

export const SEVERITY_LABEL: Record<Severity, string> = { critical: "Critical", high: "High", medium: "Medium", low: "Low" };

export function SeverityBadge({ severity, className }: { severity: Severity; className?: string }) {
  const cls: Record<Severity, string> = {
    critical: "text-sev-critical-fg bg-sev-critical-subtle",
    high: "text-sev-high-fg bg-sev-high-subtle",
    medium: "text-sev-medium-fg bg-sev-medium-subtle",
    low: "text-sev-low-fg bg-sev-low-subtle",
  };
  return (
    <span className={cn(base, cls[severity], className)}>
      <SeverityGlyph severity={severity} size={10} />
      {SEVERITY_LABEL[severity]}
    </span>
  );
}

/* ------------------------------------------------------------------ provenance */

/** Always visible when the backend reports synthetic data (CLAUDE.md non-negotiable). */
export function SyntheticBadge({ className }: { className?: string }) {
  return (
    <span
      className={cn(base, "hatched border border-line-strong text-primary font-semibold", className)}
      title="This warehouse contains synthetic (generated) data, not real plant observations."
    >
      Synthetic data
    </span>
  );
}

export function ModeBadge({ mode, available, className }: { mode: "llm" | "offline" | string | null | undefined; available?: boolean; className?: string }) {
  const offline = mode !== "llm";
  return (
    <span
      className={cn(base, "border", offline ? "border-line-strong text-secondary bg-surface" : "border-line text-primary bg-surface", className)}
      title={offline ? "No language model in use: answers come from the rule-based planner and deterministic tools." : "Answers are planned and written by a language model, grounded in tool results."}
    >
      {offline ? (available === false ? "LLM unavailable — offline (deterministic)" : "Offline (deterministic)") : "LLM"}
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
    <span className="inline-flex min-w-5 h-5 items-center justify-center rounded-xs bg-accent-fill text-accent-on text-label px-1 tnum" aria-label={`${count} ${label}`}>
      {count > 99 ? "99+" : count}
    </span>
  );
}
