"use client";
/**
 * Citation chip [E#] (DESIGN §9 EvidenceChip): mono id + kind icon, opens the global evidence drawer.
 * Accessible name states what the evidence is ("Evidence E4, SQL query on main.downtime_event, 3 rows").
 * An id that is not in the current EvidenceScope renders as unresolved (never silently dropped).
 */
import { Fragment, type ReactNode } from "react";
import { cn } from "@/lib/cn";
import type { EvidenceKind, EvidenceRef } from "@/lib/api/types";
import { Icon, type IconName } from "@/components/ui/Icon";
import { SeverityGlyph } from "@/components/ui/Glyph";
import { useEvidence, useEvidenceScope, useEvidenceScopeAnswerId } from "./EvidenceContext";

export const KIND_ICON: Record<EvidenceKind, IconName> = {
  record: "record",
  sql: "sql",
  graph: "edge",
  document: "document",
  computation: "computation",
};

export const KIND_LABEL: Record<EvidenceKind, string> = {
  record: "Source records",
  sql: "SQL query",
  graph: "Graph edges",
  document: "Document",
  computation: "Computation",
};

export function describeEvidence(ref: EvidenceRef): string {
  const parts = [`Evidence ${ref.id}`, `${KIND_LABEL[ref.kind]}${ref.table ? ` on ${ref.table}` : ""}`];
  if (ref.row_count != null) parts.push(`${ref.row_count} rows`);
  else if (ref.title) parts.push(ref.title);
  return parts.join(", ");
}

export function CitationChip({ id, evidence, className }: { id?: string; evidence?: EvidenceRef; className?: string }) {
  const scope = useEvidenceScope();
  const answerId = useEvidenceScopeAnswerId();
  const { openRef } = useEvidence();
  const ref = evidence ?? scope.find((e) => e.id === id);
  const label = ref?.id ?? id ?? "?";

  if (!ref) {
    return (
      <span
        className={cn("inline-flex items-center h-5 px-1 rounded-xs border border-dotted border-line-strong font-mono text-locator text-muted align-baseline", className)}
        title={`${label} is not among the evidence returned with this answer`}
      >
        {label}
        <span className="sr-only"> (evidence not found in this answer)</span>
      </span>
    );
  }

  const conflicting = ref.conflicts_with.length > 0;
  return (
    <button
      type="button"
      onClick={() => openRef(ref, scope.length ? scope : [ref], answerId)}
      aria-label={describeEvidence(ref) + (conflicting ? `, conflicts with ${ref.conflicts_with.join(", ")}` : "")}
      title={ref.title}
      className={cn(
        "inline-flex items-center gap-0.5 h-5 px-1 rounded-xs border border-line bg-surface align-baseline",
        "font-mono text-locator text-accent-fg hover:bg-accent-subtle hover:border-accent-fill",
        className,
      )}
    >
      <Icon name={KIND_ICON[ref.kind]} size={12} />
      {ref.id}
      {conflicting ? <SeverityGlyph severity="high" size={9} /> : null}
    </button>
  );
}

export function CitationList({ ids, className }: { ids: string[]; className?: string }) {
  if (!ids.length) return null;
  return (
    <span className={cn("inline-flex flex-wrap gap-1 align-baseline", className)}>
      {ids.map((id) => (
        <CitationChip key={id} id={id} />
      ))}
    </span>
  );
}

const CITE_RE = /\[((?:E\d+)(?:\s*,\s*E\d+)*)\]/g;

/**
 * Renders plain text with [E1] / [E1, E2] markers replaced by chips. Paragraphs split on blank lines.
 * Deliberately not a Markdown renderer: module owners can wrap their own renderer and call `renderCitations`.
 */
export function CitedText({ text, className }: { text: string; className?: string }) {
  const paras = text.split(/\n{2,}/).filter((p) => p.trim());
  return (
    <div className={cn("flex flex-col gap-3 text-body-long measure", className)}>
      {paras.map((p, i) => (
        <p key={i}>{renderCitations(p)}</p>
      ))}
    </div>
  );
}

export function renderCitations(text: string): ReactNode[] {
  const out: ReactNode[] = [];
  let last = 0;
  for (const m of text.matchAll(CITE_RE)) {
    const idx = m.index ?? 0;
    if (idx > last) out.push(<Fragment key={`t${idx}`}>{text.slice(last, idx)}</Fragment>);
    const ids = m[1]!.split(",").map((s) => s.trim());
    out.push(
      <span key={`c${idx}`} className="inline-flex gap-0.5 mx-0.5">
        {ids.map((id) => (
          <CitationChip key={id} id={id} />
        ))}
      </span>,
    );
    last = idx + m[0].length;
  }
  if (last < text.length) out.push(<Fragment key="end">{text.slice(last)}</Fragment>);
  return out;
}
