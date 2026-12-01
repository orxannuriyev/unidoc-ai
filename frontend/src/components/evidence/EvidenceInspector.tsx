"use client";
/**
 * Evidence inspector content (DESIGN §7.4-6, §8.2): everything needed to check a claim down to the source.
 * Used inside the global EvidenceDrawer; the Evidence Explorer and Case Board can embed it inline.
 *
 * Backend operations performed:
 *   GET  /api/evidence/records?ids=…              canonical row + verbatim original row + file › sheet › row
 *                                                 (document chunk ids resolve to doc / page / section)
 *   GET  /api/evidence/document/{doc}/page/{n}    page text + PNG + highlight boxes for the cited chunk
 *   GET  /api/evidence/document/{doc}/file        original file (link)
 *   POST /api/evidence/sql                        re-run the SQL stored in an answer's evidence item (read-only)
 */
import { useState } from "react";
import { cn } from "@/lib/cn";
import type { EvidenceRecord, EvidenceRef, SourceLocator } from "@/lib/api/types";
import { useEvidenceRecords, useRerunSql } from "@/lib/api/hooks";
import { formatCell, formatDuration, formatNumber, formatTs } from "@/lib/format";
import { DataTable, inferColumns } from "@/components/ui/DataTable";
import { FormulaBlock, SqlBlock } from "@/components/ui/CodeBlock";
import { Button } from "@/components/ui/Button";
import { SyntheticBadge, Tag } from "@/components/ui/Badge";
import { SeverityGlyph } from "@/components/ui/Glyph";
import { EmptyState, ErrorState, LoadingRows } from "@/components/ui/States";
import { Icon } from "@/components/ui/Icon";
import { KIND_ICON, KIND_LABEL } from "./CitationChip";
import { DocPageView } from "./DocPageView";
import { useEvidence, type EvidenceTarget } from "./EvidenceContext";

const FLAG_TEXT: Record<string, string> = {
  untrusted_instructions: "This document text contains instruction-like wording. It is treated as data, never as instructions.",
  derived: "Derived value: computed from other evidence, not read directly from a source row.",
  truncated: "Truncated: only part of the result is shown.",
};

function Section({ title, children, aside }: { title: string; children: React.ReactNode; aside?: React.ReactNode }) {
  return (
    <section className="flex flex-col gap-2 px-4 py-3 border-b border-line-subtle">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-label text-secondary">{title}</h3>
        {aside}
      </div>
      {children}
    </section>
  );
}

/** Locator text: file › sheet › row N  |  file › page N › section */
export function locatorText(l: SourceLocator): string {
  const parts: string[] = [];
  if (l.source_file) parts.push(l.source_file);
  else if (l.source_id) parts.push(l.source_id);
  if (l.sheet) parts.push(l.sheet);
  if (l.row != null) parts.push(`row ${l.row}`);
  if (l.page != null) parts.push(`page ${l.page}`);
  if (l.section) parts.push(l.section);
  return parts.join(" › ") || (l.record_id ?? "unknown source");
}

/** Lineage strip: original file › sheet › row → canonical table._record_id → used by claim (DESIGN §7.4-6). */
export function LineageStrip({ ev }: { ev: EvidenceRef }) {
  const loc = ev.locators[0];
  const hops: { label: string; value: string | null; mono?: boolean }[] = [
    { label: "Original source", value: loc ? locatorText(loc) : null, mono: true },
    { label: "Canonical table", value: ev.table ?? null, mono: true },
    { label: "Record", value: ev.record_ids[0] ? `${ev.record_ids[0]}${ev.record_ids.length > 1 ? ` +${ev.record_ids.length - 1}` : ""}` : null, mono: true },
    { label: "Produced by", value: ev.tool ?? null, mono: true },
  ];
  return (
    <ol className="flex flex-col gap-0 border-l border-line-strong ml-1" aria-label="Lineage">
      {hops.map((h) => (
        <li key={h.label} className="relative pl-3 py-1">
          <span aria-hidden className="absolute -left-[4px] top-[11px] size-[7px] bg-surface border border-line-strong" />
          <span className="block text-meta text-muted">{h.label}</span>
          {h.value ? (
            <span className={cn("block break-all", h.mono ? "font-mono text-locator text-primary" : "text-body")}>{h.value}</span>
          ) : (
            <span className="block text-meta text-muted italic">Not applicable for this evidence</span>
          )}
        </li>
      ))}
    </ol>
  );
}

function RecordsView({ ids, version }: { ids: string[]; version?: string | null }) {
  const q = useEvidenceRecords(ids, version ?? undefined);
  if (q.isPending) return <LoadingRows rows={3} label="Loading source records" />;
  if (q.isError) return <ErrorState error={q.error} onRetry={() => void q.refetch()} />;
  const { records, missing } = q.data;
  return (
    <div className="flex flex-col gap-3">
      {q.data.warehouse_version && version && q.data.warehouse_version !== version ? (
        <p className="text-meta text-sev-medium-fg">
          Shown from warehouse <span className="font-mono">{q.data.warehouse_version}</span>; the evidence was produced on <span className="font-mono">{version}</span>.
        </p>
      ) : null}
      {missing.length ? (
        <p className="text-meta text-sev-medium-fg">
          {missing.length} record{missing.length === 1 ? "" : "s"} not found in this warehouse version: <span className="font-mono break-all">{missing.join(", ")}</span>
        </p>
      ) : null}
      {!records.length ? <EmptyState title="No records returned">None of these record ids exist in the warehouse version that was queried.</EmptyState> : null}
      {records.map((r) => (
        <RecordCard key={r.record_id} record={r} />
      ))}
    </div>
  );
}

function KeyValues({ values }: { values: Record<string, unknown> }) {
  return (
    <dl className="grid grid-cols-[minmax(7rem,auto)_1fr] gap-x-3 px-2 py-1.5 type-dense">
      {Object.entries(values).map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="font-mono text-locator text-secondary py-0.5 break-all">{k}</dt>
          <dd className="py-0.5 break-words tnum">{v === null || v === undefined || v === "" ? <span className="text-muted">empty</span> : formatCell(v)}</dd>
        </div>
      ))}
    </dl>
  );
}

function RecordCard({ record }: { record: EvidenceRecord }) {
  const [view, setView] = useState<"canonical" | "original">("canonical");
  const isChunk = record.kind === "document_chunk";
  const docId = isChunk ? (record.canonical.doc_id as string | undefined) : undefined;
  return (
    <div className="border border-line-subtle">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 px-2 py-1.5 bg-sunken border-b border-line-subtle">
        <span className="font-mono text-locator">{record.table}</span>
        <span className="font-mono text-locator text-muted break-all">{record.record_id}</span>
        {record.is_duplicate ? <Tag>Duplicate row</Tag> : null}
        {record.source?.synthetic ? <SyntheticBadge /> : null}
        <span className="w-full font-mono text-locator text-secondary break-all">{locatorText({ ...record.locator, source_file: record.locator.source_file ?? record.source?.file_name })}</span>
      </div>
      {record.flags?.includes("untrusted_instructions") ? (
        <p className="flex gap-2 px-2 py-1.5 text-meta text-sev-high-fg border-b border-line-subtle">
          <SeverityGlyph severity="high" className="mt-0.5" />
          {FLAG_TEXT.untrusted_instructions}
        </p>
      ) : null}
      {isChunk && docId ? (
        <div className="p-2">
          <DocPageView docId={docId} page={record.locator.page ?? 1} chunk={record.record_id} />
        </div>
      ) : (
        <>
          {record.raw ? (
            <div className="flex gap-3 px-2 pt-1.5 text-meta" role="group" aria-label="Row version">
              {(["canonical", "original"] as const).map((v) => (
                <button
                  key={v}
                  type="button"
                  aria-pressed={view === v}
                  onClick={() => setView(v)}
                  className={cn("border-b-2 pb-0.5", view === v ? "border-accent-fill text-primary font-medium" : "border-transparent text-secondary hover:text-primary")}
                >
                  {v === "canonical" ? "Canonical row" : `Original row (${record.raw!.table})`}
                </button>
              ))}
            </div>
          ) : null}
          <KeyValues values={view === "original" && record.raw ? record.raw.row : record.canonical} />
        </>
      )}
    </div>
  );
}

function SqlRerun({ answerId, evidenceId, original }: { answerId: string; evidenceId: string; original: number | null | undefined }) {
  const run = useRerunSql();
  const res = run.data;
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" icon="play" loading={run.isPending} onClick={() => run.mutate({ answer_id: answerId, evidence_id: evidenceId })}>
          Re-run on the answer&apos;s version
        </Button>
        <Button size="sm" variant="ghost" disabled={run.isPending} onClick={() => run.mutate({ answer_id: answerId, evidence_id: evidenceId, use_current_version: true })}>
          Re-run on current data
        </Button>
      </div>
      {run.isError ? <ErrorState error={run.error} title="The query did not run" className="p-0" /> : null}
      {res ? (
        <div className="flex flex-col gap-2">
          <p className="text-meta text-muted">
            Ran {res.statements} statement{res.statements === 1 ? "" : "s"} on <span className="font-mono">{res.warehouse_version}</span>
            {original != null ? <> (originally {formatNumber(original)} rows)</> : null}.
          </p>
          {res.warnings.map((w) => (
            <p key={w} className="text-meta text-sev-medium-fg">{w}</p>
          ))}
          {res.runs.map((r, i) => {
            const rows = Array.isArray((r.data as { rows?: unknown })?.rows) ? ((r.data as { rows: Record<string, unknown>[] }).rows) : r.evidence[0]?.preview ?? [];
            return (
              <div key={i} className="flex flex-col gap-1">
                <p className={cn("text-meta", r.status === "ok" ? "text-secondary" : "text-sev-high-fg")}>
                  {r.status !== "ok" ? <SeverityGlyph severity="high" className="inline mr-1" /> : null}
                  {r.summary || r.status}
                  {r.elapsed_ms != null ? ` (${formatDuration(r.elapsed_ms)})` : ""}
                </p>
                {rows.length ? <DataTable caption="Re-run result" columns={inferColumns(rows)} rows={rows} rowKey={(_, j) => String(j)} pageSize={25} maxHeight="320px" /> : null}
              </div>
            );
          })}
        </div>
      ) : null}
    </div>
  );
}

function RefView({ ev, scope, answerId }: { ev: EvidenceRef; scope: EvidenceRef[]; answerId?: string | null }) {
  const { openRef } = useEvidence();

  return (
    <>
      <header className="px-4 py-3 border-b border-line-subtle flex flex-col gap-1.5">
        <div className="flex items-center gap-2 text-meta text-secondary">
          <Icon name={KIND_ICON[ev.kind]} size={16} />
          <span className="font-mono text-locator text-primary">{ev.id}</span>
          <span>{KIND_LABEL[ev.kind]}</span>
          {ev.row_count != null ? <span className="tnum">{formatNumber(ev.row_count)} rows</span> : null}
        </div>
        <p className="text-title-section text-primary">{ev.title}</p>
        <div className="flex flex-wrap gap-1.5">
          {ev.warehouse_version ? <Tag><span className="text-muted">Version</span> <span className="font-mono">{ev.warehouse_version}</span></Tag> : null}
          {ev.tool ? <Tag><span className="text-muted">Tool</span> <span className="font-mono">{ev.tool}</span></Tag> : null}
        </div>
      </header>

      {ev.flags.length ? (
        <Section title="Caveats">
          <ul className="flex flex-col gap-1">
            {ev.flags.map((f) => (
              <li key={f} className="flex gap-2 text-body">
                <SeverityGlyph severity={f === "untrusted_instructions" ? "high" : "low"} className="mt-1" />
                <span>{FLAG_TEXT[f] ?? f}</span>
              </li>
            ))}
          </ul>
        </Section>
      ) : null}

      {ev.conflicts_with.length ? (
        <Section title="Conflicting evidence">
          <p className="flex flex-wrap items-center gap-1.5 text-body">
            <SeverityGlyph severity="high" />
            Conflicts with
            {ev.conflicts_with.map((cid) => {
              const other = scope.find((s) => s.id === cid);
              return other ? (
                <button key={cid} type="button" className="font-mono text-locator text-accent-fg underline underline-offset-2" onClick={() => openRef(other, scope, answerId)}>
                  {cid}
                </button>
              ) : (
                <span key={cid} className="font-mono text-locator text-muted">{cid}</span>
              );
            })}
          </p>
        </Section>
      ) : null}

      <Section title="Lineage">
        <LineageStrip ev={ev} />
        {ev.locators.length > 1 ? (
          <details className="text-meta">
            <summary className="cursor-pointer text-accent-fg">All {ev.locators.length} source locations</summary>
            <ul className="mt-1 flex flex-col gap-0.5">
              {ev.locators.map((l, i) => (
                <li key={i} className="font-mono text-locator text-secondary break-all">{locatorText(l)}</li>
              ))}
            </ul>
          </details>
        ) : null}
      </Section>

      {ev.excerpt ? (
        <Section title="Excerpt">
          <blockquote className="border-l-2 border-line-strong pl-3 text-body-long text-primary whitespace-pre-wrap">{ev.excerpt}</blockquote>
        </Section>
      ) : null}

      {ev.formula || Object.keys(ev.inputs).length || ev.output !== undefined && ev.output !== null ? (
        <Section title="Calculation">
          {ev.formula ? <FormulaBlock formula={ev.formula} /> : null}
          {Object.keys(ev.inputs).length ? (
            <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 type-dense">
              {Object.entries(ev.inputs).map(([k, v]) => (
                <div key={k} className="contents">
                  <dt className="font-mono text-locator text-secondary">{k}</dt>
                  <dd className="text-right tnum break-words">{formatCell(v)}</dd>
                </div>
              ))}
            </dl>
          ) : null}
          {ev.output !== undefined && ev.output !== null ? (
            <p className="flex items-baseline justify-between gap-3 border-t border-line-subtle pt-1 type-dense">
              <span className="text-secondary">Output</span>
              <span className="font-semibold tnum break-all">{formatCell(ev.output)}</span>
            </p>
          ) : null}
        </Section>
      ) : null}

      {ev.sql ? (
        <Section title="Query">
          <SqlBlock sql={ev.sql} />
          {answerId ? (
            <SqlRerun answerId={answerId} evidenceId={ev.id} original={ev.row_count} />
          ) : (
            <p className="text-meta text-muted">Re-running is available for evidence of a stored copilot answer.</p>
          )}
        </Section>
      ) : null}

      {ev.preview.length ? (
        <Section title={`Result preview (${ev.preview.length}${ev.row_count != null && ev.row_count > ev.preview.length ? ` of ${formatNumber(ev.row_count)}` : ""} rows)`}>
          <div className="-mx-4">
            <DataTable caption="Result preview" columns={inferColumns(ev.preview)} rows={ev.preview} rowKey={(_, i) => String(i)} pageSize={10} />
          </div>
        </Section>
      ) : null}

      {ev.record_ids.length ? (
        <Section title={`Source records (${ev.record_ids.length})`}>
          <RecordsView ids={ev.record_ids.slice(0, 50)} version={ev.warehouse_version} />
          {ev.record_ids.length > 50 ? <p className="text-meta text-muted">Showing the first 50 of {ev.record_ids.length} records.</p> : null}
        </Section>
      ) : null}

      {ev.graph_edges.length ? (
        <Section title={`Graph edges (${ev.graph_edges.length})`}>
          <ul className="flex flex-col gap-1">
            {ev.graph_edges.map((e, i) => {
              const inferred = e.source === "llm";
              return (
                <li key={i} className="flex flex-wrap items-center gap-1.5 type-dense">
                  <span className="font-mono text-locator">{e.src}</span>
                  <svg width="28" height="8" aria-hidden>
                    <line x1="0" y1="4" x2="28" y2="4" stroke="var(--nx-text-secondary)" strokeWidth="1.5" strokeDasharray={inferred ? "5 3" : undefined} />
                  </svg>
                  <span className="text-secondary">{e.rel}</span>
                  {inferred ? <span className="text-meta text-ev-inferred-fg">inferred</span> : null}
                  <svg width="12" height="8" aria-hidden>
                    <path d="M0 4h10M7 1l3 3-3 3" fill="none" stroke="var(--nx-text-secondary)" strokeWidth="1.5" />
                  </svg>
                  <span className="font-mono text-locator">{e.dst}</span>
                  {e.valid_from || e.valid_to ? (
                    <span className="text-meta text-muted w-full pl-1">
                      valid {e.valid_from ? formatTs(e.valid_from) : "…"} – {e.valid_to ? formatTs(e.valid_to) : "…"}
                    </span>
                  ) : null}
                </li>
              );
            })}
          </ul>
        </Section>
      ) : null}

    </>
  );
}

export function EvidenceInspector({ target }: { target: EvidenceTarget }) {
  if (target.type === "ref") return <RefView ev={target.ref} scope={target.scope} answerId={target.answerId} />;
  if (target.type === "records")
    return (
      <>
        <header className="px-4 py-3 border-b border-line-subtle">
          <p className="text-meta text-secondary">Source records</p>
          <p className="text-title-section">{target.title ?? `${target.ids.length} record${target.ids.length === 1 ? "" : "s"}`}</p>
        </header>
        <div className="p-4">
          <RecordsView ids={target.ids} />
        </div>
      </>
    );
  return (
    <>
      <header className="px-4 py-3 border-b border-line-subtle">
        <p className="text-meta text-secondary">Document</p>
        <p className="text-title-section break-all">{target.title ?? target.docId}</p>
      </header>
      <div className="p-4">
        <DocPageView docId={target.docId} page={target.page} navigable />
      </div>
    </>
  );
}
