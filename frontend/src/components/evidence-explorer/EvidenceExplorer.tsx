"use client";

import { useT, useTx } from "@/lib/i18n";

import { useSearchParams } from "next/navigation";
import { useState } from "react";
import { useEvidence } from "@/components/evidence/EvidenceContext";
import { useAnswers, useTableRows, useTables } from "@/lib/api/hooks";
import { PageHeader } from "@/components/shell/PageHeader";
import { Pane, PaneGrid } from "@/components/ui/Pane";
import { Button } from "@/components/ui/Button";
import { Field, Input, Select } from "@/components/ui/Field";
import { DataTable, inferColumns } from "@/components/ui/DataTable";
import { EmptyState, QueryState } from "@/components/ui/States";
import { formatTs } from "@/lib/format";
import Link from "next/link";

type Row = Record<string, unknown>;

/** Browse original records by id or by lineage (file/sheet/row), and reopen evidence of stored investigations. */
export function EvidenceExplorer() {
  const tx = useTx();
  const { t } = useT();
  const params = useSearchParams();
  const ev = useEvidence();
  const [ids, setIds] = useState(params.get("ids") ?? "");
  const tables = useTables("main");
  const [table, setTable] = useState("");
  const [column, setColumn] = useState("_source_file");
  const [value, setValue] = useState("");
  const [applied, setApplied] = useState<{ column: string; value: string } | null>(null);
  const rows = useTableRows(table || null, applied ? { column: applied.column, value: applied.value, limit: 100 } : { limit: 100 });
  const answers = useAnswers();
  const list = ((tables.data as { tables?: { name: string; columns?: { name: string }[] }[] } | undefined)?.tables ?? []);
  const cols = list.find((t) => t.name === table)?.columns?.map((c) => c.name) ?? [];

  return (
    <div className="flex min-h-0 flex-col">
      <PageHeader
        title={t("page.evidence.title")}
        description={t("page.evidence.desc")}
      />
      <PaneGrid className="grid-cols-1 xl:grid-cols-2">
        <Pane title={tx("Open a record", "Qeydi aç")} meta={tx("Record ids look like file:sheet:row — you find them in answers and tables.", "Qeyd id-ləri fayl:vərəq:sətir formasındadır — onları cavablarda və cədvəllərdə tapırsınız.")}>
          <form
            className="flex flex-wrap items-end gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              const list = ids.split(/[\s,]+/).map((x) => x.trim()).filter(Boolean);
              if (list.length) ev.openRecords(list);
            }}
          >
            <Field label={tx("Record ids", "Qeyd id-ləri")} htmlFor="ev-ids" className="min-w-[18rem] flex-1">
              <Input id="ev-ids" value={ids} onChange={(e) => setIds(e.target.value)} placeholder="asset_registry_xlsx:Equipment:13" />
            </Field>
            <Button type="submit" variant="primary">{tx("Open", "Aç")}</Button>
          </form>
        </Pane>
        <Pane title={tx("Proof of saved answers", "Saxlanılan cavabların sübutu")} flush>
          <QueryState query={answers} isEmpty={(d) => !d.answers.length} empty={<EmptyState title={tx("No saved answers yet", "Hələ saxlanılan cavab yoxdur")} />}>
            {(d) => (
              <ul className="max-h-56 divide-y divide-line-subtle overflow-auto">
                {d.answers.slice(0, 30).map((a) => (
                  <li key={a.answer_id} className="flex items-center justify-between gap-2 px-4 py-1.5 text-dense">
                    <span className="truncate">{a.question}</span>
                    <span className="shrink-0 text-meta text-muted">{a.evidence_count} {tx("items", "sübut")} · {formatTs(a.saved_at ?? null)}</span>
                    <Link className="shrink-0 text-meta text-accent-fg underline" href={`/investigations/${a.answer_id}`}>{tx("Open", "Aç")}</Link>
                  </li>
                ))}
              </ul>
            )}
          </QueryState>
        </Pane>
      </PaneGrid>
      <Pane title={tx("Browse records", "Qeydlərə bax")} meta={tx("Filter any table by a column (e.g. file name); click a record id to see the original row.", "İstənilən cədvəli sütuna görə süzün (məs. fayl adı); orijinal sətri görmək üçün qeyd id-sinə klikləyin.")}>
        <form
          className="grid grid-cols-1 items-end gap-2 sm:grid-cols-[1fr_1fr_1.5fr_auto]"
          onSubmit={(e) => {
            e.preventDefault();
            setApplied(value.trim() ? { column, value: value.trim() } : null);
          }}
        >
          <Field label={tx("Table", "Cədvəl")} htmlFor="ev-t">
            <Select id="ev-t" value={table} onChange={(e) => { setTable(e.target.value); setApplied(null); }}>
              <option value="">{tx("Choose…", "Seçin…")}</option>
              {list.map((t) => <option key={t.name} value={t.name}>{t.name}</option>)}
            </Select>
          </Field>
          <Field label={tx("Column", "Sütun")} htmlFor="ev-c">
            <Select id="ev-c" value={column} onChange={(e) => setColumn(e.target.value)} disabled={!table}>
              {cols.map((c) => <option key={c} value={c}>{c}</option>)}
            </Select>
          </Field>
          <Field label={tx("Equals", "Bərabərdir")} htmlFor="ev-v">
            <Input id="ev-v" value={value} onChange={(e) => setValue(e.target.value)} placeholder={tx("e.g. downtime_log.xlsx", "məs. downtime_log.xlsx")} disabled={!table} />
          </Field>
          <Button type="submit" disabled={!table}>{tx("Filter", "Filtrlə")}</Button>
        </form>
      </Pane>
      {table && (
        <Pane flush>
          <QueryState query={rows}>
            {(d) => {
              const r = (d.rows ?? []) as Row[];
              const columns = inferColumns(r).map((c) =>
                c.key === "_record_id"
                  ? { ...c, cell: (row: Row) => <button className="font-mono text-locator text-accent-fg underline" onClick={() => ev.openRecords([String(row._record_id)])}>{String(row._record_id)}</button> }
                  : c,
              );
              return r.length ? <DataTable caption={table} hideCaption rows={r} columns={columns} rowKey={(x, i) => String(x._record_id ?? i)} pageSize={25} maxHeight="32rem" /> : <EmptyState title={tx("No rows match", "Uyğun sətir yoxdur")} />;
            }}
          </QueryState>
        </Pane>
      )}
    </div>
  );
}
