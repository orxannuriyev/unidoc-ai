"use client";

import type { ReactNode } from "react";
import { renderCitations } from "@/components/evidence/CitationChip";

/**
 * Minimal, safe Markdown renderer for answer text: headings (#..###), bullet lists, paragraphs,
 * **bold** and *italic*. No HTML is ever injected; `[E#]` citations become evidence chips.
 */
function inline(text: string, key: string): ReactNode[] {
  const out: ReactNode[] = [];
  const re = /(\*\*[^*]+\*\*|\*[^*\s][^*]*\*)/g;
  let last = 0;
  let m: RegExpExecArray | null;
  let i = 0;
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(...wrap(renderCitations(text.slice(last, m.index)), `${key}-t${i++}`));
    const tok = m[0];
    if (tok.startsWith("**")) out.push(<strong key={`${key}-b${i++}`} className="font-semibold text-primary">{renderCitations(tok.slice(2, -2))}</strong>);
    else out.push(<em key={`${key}-i${i++}`}>{renderCitations(tok.slice(1, -1))}</em>);
    last = m.index + tok.length;
  }
  if (last < text.length) out.push(...wrap(renderCitations(text.slice(last)), `${key}-t${i++}`));
  return out;
}

function wrap(nodes: ReactNode[], key: string): ReactNode[] {
  return nodes.map((n, j) => <span key={`${key}-${j}`}>{n}</span>);
}

/** Plain-language cleanup for display: drop ontology class prefixes ("Equipment:X" → "X") and inline formulas
 * ("31,850 AZN = Σ_lines stop_h x rate" → "31,850 AZN"). Formulas stay available in the evidence inspector. */
export function plainify(text: string): string {
  return text
    .replace(/\b(?:Equipment|ProductionLine|Product|Sensor|Site|Customer|SalesOrder|Failure|DowntimeEvent|MaintenanceWorkOrder|InventoryPosition|ProductionRun|ProductBatch|Component|Operator|Document|DocumentChunk|Enterprise):(?=[A-Za-z0-9])/g, "")
    .replace(/\s=\s(?:Σ|sum\b|Σ_)[^[\n]*?(?=\s*(?:\[E\d|$))/g, "")
    .replace(/\b([a-z]+)_([a-z_]+)\b/g, (m) => (/^(?:on_hand|run_rate|good_output)$/.test(m) ? m.replace(/_/g, " ") : m));
}

export function Markdown({ text, className, plain = true }: { text: string; className?: string; plain?: boolean }) {
  const lines = (plain ? plainify(text) : text).replace(/\r\n/g, "\n").split("\n");
  const blocks: ReactNode[] = [];
  let list: string[] = [];
  let para: string[] = [];
  const flushList = () => {
    if (!list.length) return;
    const k = `l${blocks.length}`;
    blocks.push(
      <ul key={k} className="my-1 list-none space-y-1 pl-0">
        {list.map((li, j) => (
          <li key={`${k}-${j}`} className="relative pl-4 before:absolute before:left-0 before:top-[0.6em] before:h-1 before:w-2 before:bg-line-strong">
            {inline(li, `${k}-${j}`)}
          </li>
        ))}
      </ul>,
    );
    list = [];
  };
  const flushPara = () => {
    if (!para.length) return;
    const k = `p${blocks.length}`;
    blocks.push(<p key={k} className="my-1">{inline(para.join(" "), k)}</p>);
    para = [];
  };
  for (const raw of lines) {
    const line = raw.trimEnd();
    const h = /^(#{1,4})\s+(.*)$/.exec(line);
    const li = /^\s*[-*•]\s+(.*)$/.exec(line);
    if (h) {
      flushList();
      flushPara();
      const k = `h${blocks.length}`;
      const level = (h[1] ?? "#").length;
      const ht = h[2] ?? "";
      blocks.push(
        level <= 2 ? (
          <h3 key={k} className="mt-4 mb-1 text-title-pane font-semibold text-primary first:mt-0">{inline(ht, k)}</h3>
        ) : (
          <h4 key={k} className="mt-3 mb-1 text-body font-semibold text-primary first:mt-0">{inline(ht, k)}</h4>
        ),
      );
    } else if (li) {
      flushPara();
      list.push(li[1] ?? "");
    } else if (!line.trim()) {
      flushList();
      flushPara();
    } else {
      flushList();
      para.push(line.trim());
    }
  }
  flushList();
  flushPara();
  return <div className={className}>{blocks}</div>;
}
