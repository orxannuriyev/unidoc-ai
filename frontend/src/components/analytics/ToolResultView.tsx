"use client";

import type { ToolResult } from "@/lib/api/types";
import { EvidenceScope } from "@/components/evidence/EvidenceContext";
import { CitationList } from "@/components/evidence/CitationChip";
import { ChartFrame } from "@/components/charts/ChartFrame";
import { DataTable, inferColumns } from "@/components/ui/DataTable";
import { CauseBasisBadge, EvidenceStatusBadge, Tag } from "@/components/ui/Badge";
import { Pane, PaneGrid } from "@/components/ui/Pane";
import { formatDuration } from "@/lib/format";
import { useTx } from "@/lib/i18n";

type Row = Record<string, unknown>;

/** Collect tabular arrays (lists of plain objects) from a tool's `data` payload, up to depth 2. */
function tables(data: unknown, prefix = "", depth = 0): { name: string; rows: Row[] }[] {
  if (!data || typeof data !== "object" || depth > 2) return [];
  if (Array.isArray(data)) {
    return data.length && data.every((r) => r && typeof r === "object" && !Array.isArray(r)) ? [{ name: prefix || "rows", rows: data as Row[] }] : [];
  }
  return Object.entries(data as Row).flatMap(([k, v]) => tables(v, prefix ? `${prefix}.${k}` : k, depth + 1));
}

function flatRows(rows: Row[]): Row[] {
  return rows.slice(0, 500).map((r) =>
    Object.fromEntries(Object.entries(r).map(([k, v]) => [k, v && typeof v === "object" ? JSON.stringify(v).slice(0, 160) : v])),
  );
}

export function ToolResultView({ result }: { result: ToolResult }) {
  const tx = useTx();
  const tbs = tables(result.data).filter((t) => t.rows.length).slice(0, 6);
  return (
    <EvidenceScope refs={result.evidence}>
      <div className="space-y-0">
        <Pane
          title={tx("Result", "Nəticə")}
          meta={`${formatDuration(result.elapsed_ms ?? null)} · ${result.evidence.length} ${tx("pieces of evidence", "sübut")}`}
        >
          <p className="text-body text-primary">{result.summary}</p>
          {result.status !== "ok" && <p className="mt-1 text-meta text-sev-medium-fg">{tx("Results are partial or unavailable for these inputs.", "Bu parametrlər üçün nəticə natamamdır və ya mövcud deyil.")}</p>}
          {result.warnings.length > 0 && (
            <ul className="mt-2 list-disc pl-5 text-meta text-sev-medium-fg">
              {result.warnings.slice(0, 12).map((w, i) => <li key={i}>{w}</li>)}
            </ul>
          )}
          {result.findings.length > 0 && (
            <ul className="mt-3 space-y-1.5">
              {result.findings.map((f, i) => (
                <li key={i} className="border-l-2 border-line-strong pl-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <EvidenceStatusBadge status={f.status} compact />
                    {f.basis && <CauseBasisBadge basis={f.basis} />}
                  </div>
                  <p className="text-body">{f.claim}</p>
                  <CitationList ids={f.evidence_ids} />
                </li>
              ))}
            </ul>
          )}
        </Pane>
        {result.charts.length > 0 && (
          <PaneGrid className="grid-cols-1 xl:grid-cols-2">
            {result.charts.map((c, i) => (
              <Pane key={i} flush>
                <ChartFrame spec={c} />
              </Pane>
            ))}
          </PaneGrid>
        )}
        {tbs.map((t) => {
          const rows = flatRows(t.rows);
          return (
            <Pane key={t.name} title={t.name.replace(/[._]/g, " ")} meta={<Tag>{`${t.rows.length} ${tx("rows", "sətir")}`}</Tag>} flush>
              <DataTable caption={t.name} hideCaption rows={rows} rowKey={(_, i) => String(i)} columns={inferColumns(rows)} pageSize={15} maxHeight="28rem" />
            </Pane>
          );
        })}
        {Object.keys(result.coverage ?? {}).length > 0 && (
          <details className="border-t border-line px-4 py-2">
            <summary className="cursor-pointer text-meta text-secondary">{tx("Data coverage & assumptions", "Data əhatəsi və fərziyyələr")}</summary>
            <pre className="mt-2 max-h-72 overflow-auto font-mono text-locator text-secondary">{JSON.stringify(result.coverage, null, 2)}</pre>
          </details>
        )}
      </div>
    </EvidenceScope>
  );
}
