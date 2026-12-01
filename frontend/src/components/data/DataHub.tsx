"use client";

import { useT, useTx } from "@/lib/i18n";

import { useEffect, useRef, useState } from "react";
import { useDataHubMutations, useEntityReview, useJob, useMappings, useQuality, useRelationships, useSources, useTableRows, useTables } from "@/lib/api/hooks";
import { useEvidence } from "@/components/evidence/EvidenceContext";
import { PageHeader } from "@/components/shell/PageHeader";
import { Tabs } from "@/components/ui/Tabs";
import { Button } from "@/components/ui/Button";
import { Select } from "@/components/ui/Field";
import { DataTable, inferColumns } from "@/components/ui/DataTable";
import { Pane, PaneGrid } from "@/components/ui/Pane";
import { EmptyState, ErrorState, InlineLoading, QueryState } from "@/components/ui/States";
import { SeverityBadge, SyntheticBadge, Tag } from "@/components/ui/Badge";
import { FormulaBlock } from "@/components/ui/CodeBlock";
import { formatNumber, formatTs } from "@/lib/format";
import type { Severity } from "@/lib/api/types";

const ISSUE_LABEL: Record<string, [string, string]> = {
  outlier: ["Unusual value", "Qeyri-adi dəyər"],
  unresolved_reference: ["Unknown name / code", "Tanınmayan ad / kod"],
  missing_values: ["Missing values", "Boş xanalar"],
  duplicate_row: ["Duplicate row", "Təkrarlanan sətir"],
  sentinel_value: ["Placeholder value (e.g. -999)", "Şərti dəyər (məs. -999)"],
  invalid_range: ["Impossible value", "Mümkün olmayan dəyər"],
  empty_source: ["Empty file", "Boş fayl"],
  read_error: ["File could not be read", "Fayl oxuna bilmədi"],
};
type TabId = "sources" | "mapping" | "quality" | "entities" | "tables" | "relationships";
type Row = Record<string, unknown>;

/* ------------------------------------------------------------------ sources + build */

function BuildJob({ jobId, onDone }: { jobId: string; onDone: () => void }) {
  const tx = useTx();
  const job = useJob(jobId);
  const done = useRef(false);
  const st = job.data?.status;
  useEffect(() => {
    if (!done.current && st === "succeeded") {
      done.current = true;
      onDone();
    }
  }, [st, onDone]);
  if (!job.data) return <InlineLoading label={tx("Starting build", "Yenidənqurma başlayır")} />;
  const r = (job.data.result ?? {}) as Row;
  return (
    <div role="status" className="text-meta text-secondary">
      {tx("Rebuild", "Yenilənmə")}: <strong>{job.data.status === "succeeded" ? tx("done", "hazırdır") : job.data.status === "failed" ? tx("failed", "uğursuz") : tx("running…", "gedir…")}</strong>
      {job.data.duration_ms ? ` · ${formatNumber(job.data.duration_ms / 1000, { digits: 1 })} s` : ""}
      {r.version ? ` · ${tx("data version", "data versiyası")} ${String(r.version)} · ${String(r.pending_aliases ?? 0)} ${tx("names need a decision", "ad qərar gözləyir")} · ${String(r.document_chunks ?? 0)} ${tx("document parts", "sənəd hissəsi")}` : ""}
      {job.data.error ? <span className="text-sev-high-fg"> · {String(job.data.error)}</span> : null}
    </div>
  );
}

function SourcesTab() {
  const tx = useTx();
  const q = useSources();
  const m = useDataHubMutations();
  const [jobId, setJobId] = useState<string | null>(null);
  const [drag, setDrag] = useState(false);
  const fileRef = useRef<HTMLInputElement>(null);
  const upload = (files: FileList | null) => {
    if (files?.length) m.upload.mutate(Array.from(files));
  };
  const build = () => m.build.mutate({}, { onSuccess: (j) => setJobId((j as { job_id: string }).job_id) });
  return (
    <div>
      <Pane title={tx("Add data", "Data əlavə et")} meta={tx("CSV, Excel, JSON, Parquet, PDF, Markdown, TXT, DOCX. Files are checked, then “Rebuild warehouse” organises them.", "CSV, Excel, JSON, Parquet, PDF, Markdown, TXT, DOCX. Fayllar yoxlanılır, sonra “Data bazasını yenilə” onları təşkil edir.")}>
        <div
          onDragOver={(e) => { e.preventDefault(); setDrag(true); }}
          onDragLeave={() => setDrag(false)}
          onDrop={(e) => { e.preventDefault(); setDrag(false); upload(e.dataTransfer.files); }}
          className={`flex flex-wrap items-center gap-3 border-2 border-dashed px-4 py-5 ${drag ? "border-accent-fill bg-accent-subtle" : "border-line-strong"}`}
        >
          <p className="text-body text-secondary">{tx("Drop files here or", "Faylları bura atın və ya")}</p>
          <input ref={fileRef} type="file" multiple className="sr-only" onChange={(e) => upload(e.target.files)} aria-label={tx("Upload files", "Fayl yüklə")} />
          <Button onClick={() => fileRef.current?.click()} loading={m.upload.isPending}>{tx("Choose files", "Fayl seç")}</Button>
          <Button onClick={() => m.loadDemo.mutate({ build: false })} loading={m.loadDemo.isPending}>{tx("Load demo data", "Demo datanı yüklə")}</Button>
          <Button variant="primary" onClick={build} loading={m.build.isPending}>{tx("Rebuild warehouse", "Data bazasını yenilə")}</Button>
        </div>
        {m.upload.isError && <ErrorState error={m.upload.error} />}
        {m.build.isError && <ErrorState error={m.build.error} />}
        {jobId && <div className="mt-2"><BuildJob jobId={jobId} onDone={m.refreshAll} /></div>}
      </Pane>
      <QueryState query={q} isEmpty={(d) => !d.sources.length} empty={<EmptyState title={tx("No files yet", "Hələ fayl yoxdur")}>{tx("Upload files or load the demo data, then rebuild.", "Fayl yükləyin və ya demo datanı yükləyin, sonra yeniləyin.")}</EmptyState>}>
        {(d) => (
          <Pane title={tx("Your files", "Fayllarınız")} meta={d.rebuild_suggested ? tx("Files changed since the last build — rebuild to apply.", "Son yenilənmədən sonra fayllar dəyişib — tətbiq etmək üçün yeniləyin.") : `Warehouse ${d.warehouse_version ?? "—"}`} flush>
            <DataTable<Row>
              caption="Sources"
              hideCaption
              rows={d.sources as unknown as Row[]}
              rowKey={(r) => String(r.source_id)}
              pageSize={25}
              columns={[
                { key: "file_name", header: tx("File", "Fayl"), cell: (r) => <span className="font-mono text-locator">{String(r.file_name)}</span> },
                { key: "kind", header: tx("Kind", "Növ") },
                { key: "synthetic", header: "", cell: (r) => (r.synthetic ? <SyntheticBadge /> : null) },
                { key: "rows", header: tx("Rows", "Sətir"), numeric: true, cell: (r) => formatNumber(((r.warehouse as Row) ?? {}).rows as number) },
                { key: "tables", header: tx("Mapped tables", "Uyğunlaşdırılmış cədvəl"), numeric: true, cell: (r) => { const w = (r.warehouse as Row) ?? {}; return `${w.mapped_tables ?? "–"}/${w.tables ?? "–"}`; } },
                { key: "quality", header: tx("DQ score", "Keyfiyyət balı"), numeric: true, cell: (r) => formatNumber(((r.warehouse as Row) ?? {}).quality_score as number, { digits: 1 }) },
                { key: "registered_at", header: tx("Registered", "Qeydiyyat"), cell: (r) => formatTs(String(r.registered_at ?? "")) },
                { key: "del", header: "", cell: (r) => <Button variant="ghost" onClick={() => m.remove.mutate(String(r.source_id))}>{tx("Remove", "Sil")}</Button> },
              ]}
            />
          </Pane>
        )}
      </QueryState>
    </div>
  );
}

/* ------------------------------------------------------------------ mapping */

function MappingTab() {
  const tx = useTx();
  const [status, setStatus] = useState<"" | "auto" | "pending" | "unmapped" | "confirmed" | "rejected">("");
  const q = useMappings(status ? { status } : {});
  const m = useDataHubMutations();
  return (
    <QueryState query={q}>
      {(raw) => {
        const d = raw as unknown as { tables: Row[]; columns: Row[] };
        return (
          <>
            <Pane title={tx("How files were understood", "Faylların necə başa düşüldüyü")} meta={tx("Each sheet was matched to a standard data type (e.g. downtime, orders) by its column names and values.", "Hər vərəq sütun adları və dəyərlərinə görə standart data növünə (məs. dayanma, sifariş) uyğunlaşdırılıb.")} flush>
              <DataTable<Row>
                caption="Table mappings"
                hideCaption
                rows={d.tables}
                rowKey={(r, i) => `${r.source_id}-${r.sheet}-${i}`}
                pageSize={0}
                columns={[
                  { key: "source_id", header: tx("Source", "Mənbə"), mono: true },
                  { key: "sheet", header: tx("Sheet", "Vərəq") },
                  { key: "canonical_table", header: tx("→ Canonical table", "→ Standart cədvəl"), mono: true },
                  { key: "table_score", header: tx("Score", "Bal"), numeric: true, cell: (r) => formatNumber(r.table_score as number, { digits: 2 }) },
                  { key: "mapping_status", header: tx("Status", "Status"), cell: (r) => <Tag>{String(r.mapping_status)}</Tag> },
                  { key: "notes", header: tx("Why", "Səbəb"), cell: (r) => <span className="text-meta text-muted">{(r.notes as string[] | undefined)?.join("; ")}</span> },
                ]}
              />
            </Pane>
            <Pane
              title={tx("Column matching", "Sütunların uyğunlaşdırılması")}
              actions={
                <Select aria-label={tx("Filter by status", "Statusa görə süz")} value={status} onChange={(e) => setStatus(e.target.value as typeof status)}>
                  <option value="">{tx("All statuses", "Bütün statuslar")}</option>
                  {["auto", "pending", "unmapped", "confirmed", "rejected"].map((s) => <option key={s} value={s}>{s}</option>)}
                </Select>
              }
              flush
            >
              <DataTable<Row>
                caption="Column mappings"
                hideCaption
                rows={d.columns}
                rowKey={(r, i) => `${r.source_id}-${r.sheet}-${r.source_column}-${i}`}
                pageSize={20}
                columns={[
                  { key: "source_id", header: tx("Source", "Mənbə"), mono: true },
                  { key: "sheet", header: tx("Sheet", "Vərəq") },
                  { key: "source_column", header: tx("Source column", "Mənbə sütunu") },
                  { key: "target", header: tx("→ Canonical", "→ Standart"), mono: true, cell: (r) => (r.canonical_column ? `${r.canonical_table}.${r.canonical_column}` : "—") },
                  { key: "method", header: tx("Method", "Metod") },
                  { key: "score", header: tx("Score", "Bal"), numeric: true, cell: (r) => formatNumber(r.score as number, { digits: 2 }) },
                  { key: "status", header: tx("Status", "Status"), cell: (r) => <Tag>{String(r.status)}</Tag> },
                  {
                    key: "act",
                    header: tx("Decision", "Qərar"),
                    cell: (r) =>
                      r.canonical_column ? (
                        <span className="flex gap-1">
                          {(["confirmed", "rejected"] as const).map((s) => (
                            <Button
                              key={s}
                              size="sm"
                              variant="ghost"
                              onClick={() =>
                                m.overrideMapping.mutate({ kind: "column", source_id: String(r.source_id), sheet: String(r.sheet ?? ""), source_column: String(r.source_column), canonical_table: String(r.canonical_table), canonical_column: String(r.canonical_column), status: s })
                              }
                            >
                              {s === "confirmed" ? tx("Confirm", "Təsdiqlə") : tx("Reject", "Rədd et")}
                            </Button>
                          ))}
                        </span>
                      ) : null,
                  },
                ]}
              />
              {m.overrideMapping.isSuccess && <p className="px-4 py-2 text-meta text-secondary">{tx("Decision saved. Rebuild the warehouse to apply it.", "Qərar yadda saxlanıldı. Tətbiq etmək üçün data bazasını yeniləyin.")}</p>}
            </Pane>
          </>
        );
      }}
    </QueryState>
  );
}

/* ------------------------------------------------------------------ quality */

function QualityTab() {
  const tx = useTx();
  const [type, setType] = useState("");
  const q = useQuality(type ? { issue_type: type, limit: 500 } : { limit: 500 });
  const ev = useEvidence();
  return (
    <QueryState query={q}>
      {(raw) => {
        const d = raw as unknown as { issues: Row[]; by_type: Row[]; sources: Row[]; total: number; score_formula?: string; score_note?: string };
        return (
          <>
            <PaneGrid className="grid-cols-1 xl:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]">
              <Pane title={tx("Data quality by file", "Fayllar üzrə data keyfiyyəti")} meta={d.score_note} flush>
                <DataTable<Row>
                  caption="Quality by source"
                  hideCaption
                  rows={d.sources}
                  rowKey={(r) => String(r.source_id)}
                  pageSize={0}
                  columns={[
                    { key: "file_name", header: tx("File", "Fayl"), mono: true },
                    { key: "quality_score", header: tx("Score", "Bal"), numeric: true, cell: (r) => formatNumber(r.quality_score as number, { digits: 1 }) },
                    ...(["completeness", "validity", "uniqueness", "consistency"] as const).map((k) => ({ key: k, header: tx(k[0]!.toUpperCase() + k.slice(1), ({ completeness: "Tamlıq", validity: "Düzgünlük", uniqueness: "Unikallıq", consistency: "Uyğunluq" } as Record<string, string>)[k] ?? k), numeric: true, cell: (r: Row) => formatNumber(((r[k] as number) ?? 0) * 100, { digits: 1 }) + " %" })),
                    { key: "issues", header: tx("Issues", "Problemlər"), numeric: true },
                  ]}
                />
              </Pane>
              <Pane title={tx("Problem types", "Problem növləri")}>
                {d.score_formula && (
                  <details className="mb-3 rounded-xl bg-sunken px-3 py-2 text-meta">
                    <summary className="cursor-pointer text-secondary">{tx("How the score is calculated", "Bal necə hesablanır")}</summary>
                    <div className="mt-2"><FormulaBlock formula={d.score_formula} /></div>
                  </details>
                )}
                <ul className="mt-2 space-y-1">
                  {d.by_type.map((t) => (
                    <li key={`${t.issue_type}-${t.severity}`}>
                      <button className="flex w-full items-center gap-2 text-left text-dense hover:bg-hover" onClick={() => setType(type === t.issue_type ? "" : String(t.issue_type))}>
                        <SeverityBadge severity={(["critical", "high", "medium", "low"].includes(String(t.severity)) ? t.severity : "low") as Severity} />
                        <span className="flex-1">{ISSUE_LABEL[String(t.issue_type)] ? tx(...ISSUE_LABEL[String(t.issue_type)]!) : String(t.issue_type).replace(/_/g, " ")}</span>
                        <span className="tnum text-secondary">{formatNumber(t.n as number)}</span>
                      </button>
                    </li>
                  ))}
                </ul>
              </Pane>
            </PaneGrid>
            <Pane title={`Issues${type ? ` · ${type.replace(/_/g, " ")}` : ""}`} meta={`${formatNumber(d.total)} total`} flush>
              <DataTable<Row>
                caption="Quality issues"
                hideCaption
                rows={d.issues}
                rowKey={(r, i) => `${i}`}
                pageSize={20}
                columns={[
                  { key: "severity", header: tx("Severity", "Ciddilik"), cell: (r) => <SeverityBadge severity={(["critical", "high", "medium", "low"].includes(String(r.severity)) ? r.severity : "low") as Severity} /> },
                  { key: "issue_type", header: tx("Type", "Növ"), cell: (r) => (ISSUE_LABEL[String(r.issue_type)] ? tx(...ISSUE_LABEL[String(r.issue_type)]!) : String(r.issue_type).replace(/_/g, " ")) },
                  { key: "source_id", header: tx("Source", "Mənbə"), mono: true },
                  { key: "sheet", header: tx("Sheet", "Vərəq") },
                  { key: "row", header: tx("Row", "Sətir"), numeric: true },
                  { key: "column", header: tx("Column", "Sütun") },
                  { key: "detail", header: tx("Detail", "Təfərrüat"), cell: (r) => <span className="line-clamp-2">{String(r.detail ?? "")}</span> },
                  {
                    key: "rec",
                    header: "",
                    cell: (r) =>
                      r.row != null && r.sheet ? (
                        <button className="text-meta text-accent-fg underline" onClick={() => ev.openRecords([`${r.source_id}:${r.sheet}:${r.row}`])}>{tx("Open row", "Sətri aç")}</button>
                      ) : null,
                  },
                ]}
              />
            </Pane>
          </>
        );
      }}
    </QueryState>
  );
}

/* ------------------------------------------------------------------ entity review */

function EntitiesTab() {
  const tx = useTx();
  const q = useEntityReview({ include_decided: true });
  const m = useDataHubMutations();
  const ev = useEvidence();
  return (
    <QueryState query={q} isEmpty={(d) => !((d as unknown as { items: Row[] }).items ?? []).length} empty={<EmptyState title={tx("Nothing needs review", "Yoxlanılmalı heç nə yoxdur")} />}>
      {(raw) => {
        const items = (raw as unknown as { items: Row[] }).items;
        return (
          <Pane title={tx("Names that need your decision", "Qərarınızı gözləyən adlar")} meta={tx("Names that could mean more than one machine/product are never merged automatically. Confirm the right one or reject, then rebuild.", "Birdən çox avadanlıq/məhsul mənasını verə bilən adlar avtomatik birləşdirilmir. Düzgününü təsdiqləyin və ya rədd edin, sonra yeniləyin.")} flush>
            <ul className="divide-y divide-line">
              {items.map((it) => {
                const cands = (it.candidates as Row[]) ?? [];
                return (
                  <li key={String(it.review_id)} className="px-4 py-3">
                    <p className="text-body text-primary">
                      <Tag>{String(it.entity_type)}</Tag> “<strong>{String(it.alias)}</strong>” {it.decision ? <Tag>{`decided: ${String((it.decision as Row).action ?? it.decision)}`}</Tag> : null}
                    </p>
                    <ul className="mt-2 space-y-1">
                      {cands.map((c) => {
                        const e = (c.evidence as Row) ?? {};
                        return (
                          <li key={String(c.canonical_id)} className="flex flex-wrap items-center gap-2 text-dense">
                            <span className="font-mono text-locator">{String(c.canonical_id)}</span>
                            <span className="text-muted">{String(c.method)} · score {formatNumber(c.score as number, { digits: 2 })}</span>
                            {e.reason ? <span className="text-meta text-secondary">{String(e.reason)}</span> : null}
                            {e.record_id ? <button className="text-meta text-accent-fg underline" onClick={() => ev.openRecords([String(e.record_id)])}>{tx("evidence", "sübut")}</button> : null}
                            <Button size="sm" onClick={() => m.decideEntity.mutate({ reviewId: String(it.review_id), action: "confirm", canonical_id: String(c.canonical_id) })}>{tx("Confirm", "Təsdiqlə")}</Button>
                            <Button size="sm" variant="ghost" onClick={() => m.decideEntity.mutate({ reviewId: String(it.review_id), action: "reject", canonical_id: String(c.canonical_id) })}>{tx("Reject", "Rədd et")}</Button>
                          </li>
                        );
                      })}
                    </ul>
                  </li>
                );
              })}
            </ul>
            {m.decideEntity.isSuccess && <p className="px-4 py-2 text-meta text-secondary">{tx("Decision saved. Rebuild the warehouse to apply it.", "Qərar yadda saxlanıldı. Tətbiq etmək üçün data bazasını yeniləyin.")}</p>}
            {m.decideEntity.isError && <ErrorState error={m.decideEntity.error} />}
          </Pane>
        );
      }}
    </QueryState>
  );
}

/* ------------------------------------------------------------------ tables */

function TablesTab() {
  const tx = useTx();
  const tables = useTables("main");
  const [name, setName] = useState<string | null>(null);
  const [page, setPage] = useState(0);
  const rows = useTableRows(name, { offset: page * 50, limit: 50 });
  const ev = useEvidence();
  const list = ((tables.data as { tables?: Row[] } | undefined)?.tables ?? []) as { name: string; rows: number; duplicates?: number }[];
  return (
    <PaneGrid className="grid-cols-1 lg:grid-cols-[16rem_minmax(0,1fr)]">
      <Pane title={tx("Standard tables", "Standart cədvəllər")} flush>
        <ul>
          {list.map((t) => (
            <li key={t.name}>
              <button className={`flex w-full justify-between px-3 py-1.5 text-left text-dense hover:bg-hover ${name === t.name ? "bg-selected" : ""}`} onClick={() => { setName(t.name); setPage(0); }}>
                <span className="font-mono text-locator">{t.name}</span>
                <span className="tnum text-muted">{formatNumber(t.rows)}</span>
              </button>
            </li>
          ))}
        </ul>
      </Pane>
      <Pane title={name ?? tx("Select a table", "Cədvəl seçin")} meta={tx("Every row points to its original file, sheet and row — click a record id to see it.", "Hər sətir orijinal fayl, vərəq və sətrə istinad edir — görmək üçün qeyd id-sinə klikləyin.")} flush>
        {!name ? (
          <EmptyState title={tx("Pick a table on the left", "Soldan cədvəl seçin")} />
        ) : (
          <QueryState query={rows}>
            {(d) => {
              const r = (d.rows ?? []) as Row[];
              const cols = inferColumns(r).map((c) =>
                c.key === "_record_id"
                  ? { ...c, cell: (row: Row) => <button className="font-mono text-locator text-accent-fg underline" onClick={() => ev.openRecords([String(row._record_id)])}>{String(row._record_id)}</button> }
                  : c,
              );
              return <DataTable caption={name} hideCaption rows={r} columns={cols} rowKey={(x, i) => String(x._record_id ?? i)} page={page} total={(d.total as number) ?? null} onPageChange={setPage} maxHeight="34rem" />;
            }}
          </QueryState>
        )}
      </Pane>
    </PaneGrid>
  );
}

function RelationshipsTab() {
  const tx = useTx();
  const q = useRelationships();
  return (
    <QueryState query={q}>
      {(d) => (
        <Pane title={tx("Links found between tables", "Cədvəllər arasında tapılan əlaqələr")} meta={tx("Coverage = share of values that were found in the linked table.", "Əhatə = əlaqəli cədvəldə tapılan dəyərlərin payı.")} flush>
          <DataTable caption="Relationships" hideCaption rows={d.relationships as Row[]} rowKey={(_, i) => String(i)} columns={inferColumns(d.relationships as Row[])} pageSize={0} />
        </Pane>
      )}
    </QueryState>
  );
}

export function DataHub() {
  const { t } = useT();
  const tx = useTx();
  const [tab, setTab] = useState<TabId>("sources");
  const review = useEntityReview({});
  const pending = (review.data as { undecided?: number } | undefined)?.undecided;
  return (
    <div className="flex min-h-0 flex-col">
      <PageHeader
        title={t("page.data.title")}
        description={t("page.data.desc")} />
      <div className="mx-4 mt-3 md:mx-6">
        <Tabs<TabId>
          label={tx("Data sections", "Data bölmələri")}
          value={tab}
          onChange={setTab}
          items={[
            { id: "sources", label: tx("Files", "Fayllar") },
            { id: "mapping", label: tx("How files were read", "Faylların oxunması") },
            { id: "quality", label: tx("Data quality", "Data keyfiyyəti") },
            { id: "entities", label: tx("Needs decision", "Qərar gözləyir"), count: pending ?? undefined },
            { id: "tables", label: tx("Tables", "Cədvəllər") },
            { id: "relationships", label: tx("Links", "Əlaqələr") },
          ]}
        />
      </div>
      {tab === "sources" && <SourcesTab />}
      {tab === "mapping" && <MappingTab />}
      {tab === "quality" && <QualityTab />}
      {tab === "entities" && <EntitiesTab />}
      {tab === "tables" && <TablesTab />}
      {tab === "relationships" && <RelationshipsTab />}
    </div>
  );
}
