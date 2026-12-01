"use client";

/**
 * Source viewer (manager-friendly): a centered window that shows the ORIGINAL record(s) or document page behind
 * a statement — plain title, file › sheet › row, the row as the source file had it, the PDF page with the cited part
 * outlined. SQL, lineage and calculation details stay available under "Technical details".
 */
import { Icon, IconTile, type IconName, type IconTone } from "@/components/ui/Icon";
import { useEffect, useRef } from "react";
import { useTx } from "@/lib/i18n";
import { useEvidenceRecords } from "@/lib/api/hooks";
import type { EvidenceRecord, EvidenceRef } from "@/lib/api/types";
import { formatCell, formatNumber } from "@/lib/format";
import { InlineLoading, ErrorState } from "@/components/ui/States";
import { useEvidence, type EvidenceTarget } from "./EvidenceContext";
import { EvidenceInspector } from "./EvidenceInspector";
import { DocPageView } from "./DocPageView";

function fileIcon(name: string | null | undefined): [IconName, IconTone] {
  const n = (name ?? "").toLowerCase();
  if (n.endsWith(".pdf") || n.endsWith(".md") || n.endsWith(".txt") || n.endsWith(".docx")) return ["fileText", "red"];
  if (n.endsWith(".xlsx") || n.endsWith(".xls")) return ["fileSheet", "green"];
  if (n.endsWith(".json") || n.endsWith(".jsonl")) return ["fileCode", "amber"];
  return ["fileSheet", "blue"];
}

function where(rec: EvidenceRecord, tx: (en: string, az: string) => string): string {
  const l = rec.locator;
  const parts: string[] = [];
  if (l.sheet && l.sheet !== "-") parts.push(l.sheet);
  if (l.page != null) parts.push(`${tx("page", "səhifə")} ${l.page}`);
  else if (l.row != null) parts.push(`${tx("row", "sətir")} ${l.row}`);
  return parts.join(" · ");
}

function RecordCardFriendly({ rec }: { rec: EvidenceRecord }) {
  const tx = useTx();
  const file = rec.locator.source_file ?? rec.source?.file_name ?? rec.table;
  const isDoc = rec.kind === "document_chunk";
  const docId = isDoc ? (rec.canonical.doc_id as string | undefined) : undefined;
  const values = Object.entries(rec.raw?.row ?? rec.canonical).filter(([k, v]) => !k.startsWith("_") && v !== null && v !== "" && v !== undefined);
  return (
    <article className="overflow-hidden rounded-2xl border border-line-subtle bg-surface">
      <header className="flex flex-wrap items-center gap-2 border-b border-line-subtle bg-sunken px-5 py-3">
        <IconTile name={fileIcon(file)[0]} tone={fileIcon(file)[1]} size={34} />
        <span className="text-[16px] font-semibold text-primary">{file}</span>
        <span className="rounded-full bg-accent-subtle px-2.5 py-0.5 text-meta font-semibold text-accent-fg">{where(rec, tx)}</span>
        {rec.is_duplicate && <span className="rounded-full bg-[#FEF3C7] px-2.5 py-0.5 text-meta font-semibold text-[#B45309]">{tx("duplicate row", "təkrarlanan sətir")}</span>}
      </header>
      {rec.flags?.includes("untrusted_instructions") && (
        <p className="border-b border-line-subtle bg-[#FEF2F2] px-5 py-2 text-meta text-[#B91C1C]">
          {tx("This document contains text that looks like instructions to an AI. It is treated as data only.", "Bu sənəddə AI-ya göstəriş kimi görünən mətn var. O, yalnız data kimi qəbul edilir.")}
        </p>
      )}
      {isDoc && docId ? (
        <div className="p-4">
          <DocPageView docId={docId} page={rec.locator.page ?? 1} chunk={rec.record_id} />
        </div>
      ) : (
        <dl className="grid grid-cols-1 gap-x-6 gap-y-3 px-5 py-4 sm:grid-cols-2">
          {values.map(([k, v]) => (
            <div key={k} className="min-w-0">
              <dt className="text-meta text-muted">{k.replace(/_/g, " ")}</dt>
              <dd className="break-words text-[15px] text-primary tnum">{typeof v === "number" ? formatNumber(v) : formatCell(v)}</dd>
            </div>
          ))}
        </dl>
      )}
    </article>
  );
}

function RecordsFriendly({ ids }: { ids: string[] }) {
  const tx = useTx();
  const shown = ids.slice(0, 6);
  const q = useEvidenceRecords(shown);
  if (q.isPending) return <div className="py-6"><InlineLoading label={tx("Loading the original records…", "Orijinal qeydlər yüklənir…")} /></div>;
  if (q.isError) return <ErrorState error={q.error} onRetry={() => void q.refetch()} />;
  return (
    <div className="space-y-4">
      {q.data.records.map((r) => <RecordCardFriendly key={r.record_id} rec={r} />)}
      {ids.length > shown.length && (
        <p className="text-meta text-secondary">{tx(`+${ids.length - shown.length} more records — see Technical details.`, `+${ids.length - shown.length} qeyd də var — "Texniki təfərrüatlar"a baxın.`)}</p>
      )}
    </div>
  );
}

function refRecordIds(ref: EvidenceRef): string[] {
  const ids = [...(ref.record_ids ?? []), ...(ref.locators ?? []).map((l) => l.record_id).filter(Boolean)] as string[];
  return Array.from(new Set(ids));
}

function headline(target: EvidenceTarget, tx: (en: string, az: string) => string): { title: string; sub: string } {
  if (target.type === "ref") {
    const l = target.ref.locators?.[0];
    const file = l?.source_file;
    const pos = l?.page != null ? `${tx("page", "səhifə")} ${l.page}` : l?.row != null ? `${tx("row", "sətir")} ${l.row}` : "";
    return { title: file ? `${file}${pos ? ` — ${pos}` : ""}` : target.ref.title, sub: target.ref.title };
  }
  if (target.type === "records") return { title: target.title ?? tx("Original records", "Orijinal qeydlər"), sub: "" };
  return { title: target.title ?? target.docId, sub: `${tx("page", "səhifə")} ${target.page}` };
}

export function EvidenceDrawer() {
  const tx = useTx();
  const { target, history, back, close } = useEvidence();
  const panel = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!target) return;
    panel.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !(e.target as HTMLElement | null)?.closest("dialog")) {
        e.stopPropagation();
        close();
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [target, close]);

  if (!target) return null;
  const h = headline(target, tx);
  const ref = target.type === "ref" ? target.ref : null;
  const recIds = ref ? refRecordIds(ref) : target.type === "records" ? target.ids : [];
  const output = ref?.output;
  const hasOutput = output !== null && output !== undefined && (typeof output !== "object" || Object.keys(output as object).length > 0);

  return (
    <div data-print="hide" className="fixed inset-0 z-40 flex items-center justify-center bg-[rgba(10,20,40,0.45)] p-3 backdrop-blur-[3px]" onClick={close}>
      <div
        ref={panel}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-label={tx("Source", "Mənbə")}
        onClick={(e) => e.stopPropagation()}
        className="nx-anim flex max-h-[90vh] w-[min(1000px,96vw)] flex-col overflow-hidden rounded-3xl bg-canvas shadow-[0_30px_80px_rgba(10,20,40,0.35)] outline-none"
      >
        <header className="flex items-start gap-3 border-b border-line-subtle bg-surface px-6 py-5">
          {history.length > 0 && (
            <button type="button" onClick={back} aria-label={tx("Back", "Geri")} className="mt-1 rounded-full px-2 text-[18px] text-secondary hover:bg-hover"><Icon name="arrowLeft" size={18} /></button>
          )}
          <div className="min-w-0 flex-1">
            <p className="text-label font-semibold uppercase tracking-wide text-accent-fg">{tx("Source", "Mənbə")}</p>
            <h2 className="mt-0.5 break-words text-[22px] font-semibold leading-8 text-primary">{h.title}</h2>
            {h.sub && h.sub !== h.title && <p className="mt-1 text-[15px] text-secondary">{tx("What it shows", "Nəyi göstərir")}: {h.sub}</p>}
          </div>
          <button type="button" onClick={close} aria-label={tx("Close", "Bağla")} className="inline-flex size-10 items-center justify-center rounded-full text-secondary hover:bg-hover"><Icon name="close" size={18} /></button>
        </header>

        <div className="min-h-0 flex-1 space-y-5 overflow-y-auto overscroll-contain px-6 py-5">
          {ref?.excerpt && (
            <blockquote className="rounded-2xl border-l-4 border-accent-fill bg-surface px-5 py-4 text-[16px] leading-7 text-primary">“{ref.excerpt}”</blockquote>
          )}
          {ref?.formula && (
            <section className="rounded-2xl bg-surface px-5 py-4">
              <p className="text-label font-semibold text-secondary">{tx("Calculation", "Hesablama")}</p>
              {hasOutput && <p className="mt-1 text-[22px] font-semibold text-primary tnum">{typeof output === "number" ? formatNumber(output) : formatCell(output)}</p>}
              <p className="mt-1 font-mono text-locator text-secondary">{ref.formula}</p>
            </section>
          )}

          {target.type === "document" ? (
            <DocPageView docId={target.docId} page={target.page} navigable />
          ) : ref && ref.kind === "document" && ref.locators?.[0]?.source_id ? (
            <section>
              <h3 className="mb-3 text-[17px] font-semibold text-primary">{tx("Document page", "Sənəd səhifəsi")}</h3>
              <div className="overflow-hidden rounded-2xl border border-line-subtle bg-surface p-4">
                <DocPageView docId={ref.locators[0].source_id} page={ref.locators[0].page ?? 1} navigable />
              </div>
            </section>
          ) : recIds.length > 0 ? (
            <section>
              <h3 className="mb-3 text-[17px] font-semibold text-primary">{tx("Original record(s)", "Orijinal qeyd(lər)")}</h3>
              <RecordsFriendly ids={recIds} />
            </section>
          ) : null}

          <details className="rounded-2xl border border-line-subtle bg-surface">
            <summary className="cursor-pointer px-5 py-3.5 text-[15px] font-semibold text-secondary hover:text-primary">
              {tx("Technical details (SQL, lineage, calculation inputs)", "Texniki təfərrüatlar (SQL, mənşə zənciri, hesablama)")}
            </summary>
            <div className="border-t border-line-subtle">
              <EvidenceInspector key={JSON.stringify(target.type === "ref" ? target.ref.id + target.ref.title : target)} target={target} />
            </div>
          </details>
        </div>
      </div>
    </div>
  );
}
