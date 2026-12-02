"use client";

/**
 * Data page (manager-friendly): files, how they were understood, data quality, names that need a decision,
 * the organised tables and the links between them. Plain names first; technical ids only as secondary text.
 */
import { useEffect, useMemo, useRef, useState, type CSSProperties, type ReactNode } from "react";
import { useT, useTx } from "@/lib/i18n";
import { useDataHubMutations, useEntityReview, useJob, useMappings, useQuality, useRelationships, useSources, useTableRows, useTables } from "@/lib/api/hooks";
import { useEvidence } from "@/components/evidence/EvidenceContext";
import { PageHeader } from "@/components/shell/PageHeader";
import { Tabs } from "@/components/ui/Tabs";
import { Button } from "@/components/ui/Button";
import { DataTable, inferColumns } from "@/components/ui/DataTable";
import { EmptyState, ErrorState, InlineLoading, QueryState } from "@/components/ui/States";
import { SeverityBadge, SyntheticBadge } from "@/components/ui/Badge";
import { FormulaBlock } from "@/components/ui/CodeBlock";
import { formatNumber, formatTs } from "@/lib/format";
import { cn } from "@/lib/cn";
import { api } from "@/lib/api/client";
import { MemoryTab } from "./MemoryTab";
import { ApiTab } from "./ApiTab";
import { ConnectorsCard } from "./ConnectorsCard";
import { Icon, IconTile, type IconName, type IconTone } from "@/components/ui/Icon";
import type { Severity } from "@/lib/api/types";

type TabId = "sources" | "mapping" | "quality" | "entities" | "tables" | "relationships" | "memory" | "api";
type Row = Record<string, unknown>;
type Tx = (en: string, az: string) => string;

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

/** Plain names for the standard (canonical) tables; unknown tables fall back to a prettified name. */
const TABLE_LABEL: Record<string, [string, string, IconName]> = {
  site: ["Sites", "Zavodlar", "factory"],
  line: ["Production lines", "İstehsal xətləri", "route"],
  equipment: ["Equipment", "Avadanlıqlar", "cog"],
  equipment_dependency: ["Equipment links", "Avadanlıq əlaqələri", "link"],
  component: ["Components", "Komponentlər", "cpu"],
  sensor: ["Sensors", "Sensorlar", "sensor"],
  sensor_reading: ["Sensor readings", "Sensor ölçmələri", "activity"],
  downtime_event: ["Downtime events", "Dayanma hadisələri", "pause"],
  failure: ["Failures", "Nasazlıqlar", "alertCircle"],
  maintenance_work_order: ["Maintenance work orders", "Təmir sifarişləri", "wrench"],
  production_run: ["Production runs", "İstehsal partiyaları", "layers"],
  product_batch: ["Product batches", "Məhsul partiyaları", "box"],
  quality_inspection: ["Quality inspections", "Keyfiyyət yoxlamaları", "flask"],
  defect: ["Defects", "Qüsurlar", "xCircle"],
  product: ["Products", "Məhsullar", "bottle"],
  inventory_snapshot: ["Stock levels", "Anbar qalıqları", "warehouse"],
  sales_order: ["Sales orders", "Satış sifarişləri", "receipt"],
  customer: ["Customers", "Müştərilər", "users"],
  operator: ["Operators", "Operatorlar", "user"],
  financial_parameter: ["Finance parameters", "Maliyyə parametrləri", "coins"],
};
const tableName = (t: string, tx: Tx) => (TABLE_LABEL[t] ? tx(TABLE_LABEL[t][0], TABLE_LABEL[t][1]) : t.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase()));
const tableIcon = (t: string): IconName => TABLE_LABEL[t]?.[2] ?? "table";
const TABLE_TONE: Record<string, IconTone> = { site: "indigo", line: "indigo", equipment: "blue", equipment_dependency: "blue", component: "blue", sensor: "cyan", sensor_reading: "cyan", downtime_event: "amber", failure: "red", defect: "red", maintenance_work_order: "cyan", production_run: "violet", product_batch: "violet", quality_inspection: "green", product: "green", inventory_snapshot: "green", sales_order: "violet", customer: "violet", operator: "slate", financial_parameter: "amber" };
const tableTone = (t: string): IconTone => TABLE_TONE[t] ?? "slate";
function TableIcon({ t, size = 32 }: { t: string; size?: number }) {
  return <IconTile name={tableIcon(t)} tone={tableTone(t)} size={size} />;
}

const STATUS: Record<string, [string, string, string]> = {
  auto: ["Matched automatically", "Avtomatik uyğunlaşıb", "bg-[#DCFCE7] text-[#15803D]"],
  confirmed: ["Confirmed", "Təsdiqlənib", "bg-[#DBEAFE] text-[#1D4ED8]"],
  needs_review: ["Needs a check", "Yoxlanılmalıdır", "bg-[#FEF3C7] text-[#B45309]"],
  pending: ["Needs a check", "Yoxlanılmalıdır", "bg-[#FEF3C7] text-[#B45309]"],
  unmapped: ["Not used", "İstifadə olunmur", "bg-sunken text-secondary"],
  rejected: ["Rejected", "Rədd edilib", "bg-[#FEE2E2] text-[#B91C1C]"],
};

function FileIcon({ name, size = 40 }: { name: string; size?: number }) {
  const n = name.toLowerCase();
  const [ic, tone]: [IconName, IconTone] = /\.(pdf|docx)$/.test(n) ? ["fileText", "red"] : /\.(md|txt)$/.test(n) ? ["fileText", "slate"] : /\.(xlsx|xls)$/.test(n) ? ["fileSheet", "green"] : /\.(json|jsonl)$/.test(n) ? ["fileCode", "amber"] : /\.parquet$/.test(n) ? ["layers", "violet"] : ["fileSheet", "blue"];
  return <IconTile name={ic} tone={tone} size={size} />;
}

/* ------------------------------------------------------------------ small building blocks */

function Card({ title, sub, actions, children, flush, className, i = 0 }: { title?: ReactNode; sub?: ReactNode; actions?: ReactNode; children?: ReactNode; flush?: boolean; className?: string; i?: number }) {
  return (
    <section className={cn("nx-card nx-anim overflow-hidden", className)} style={{ "--i": i } as CSSProperties}>
      {(title || actions) && (
        <header className="flex flex-wrap items-start justify-between gap-3 px-6 pt-5 pb-4">
          <div className="min-w-0">
            {title && <h2 className="text-[19px] font-semibold text-primary">{title}</h2>}
            {sub && <p className="mt-1 max-w-[72ch] text-[14px] leading-6 text-secondary">{sub}</p>}
          </div>
          {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
        </header>
      )}
      <div className={cn(!flush && "px-6 pb-6", flush && Boolean(title || actions) && "border-t border-line-subtle")}>{children}</div>
    </section>
  );
}

function Stat({ icon, tone, label, value, i }: { icon: IconName; tone: IconTone; label: string; value: ReactNode; i: number }) {
  return (
    <div className="nx-card nx-anim flex items-center gap-4 px-5 py-4" style={{ "--i": i } as CSSProperties}>
      <IconTile name={icon} tone={tone} size={46} />
      <div className="min-w-0">
        <p className="text-[13px] font-medium text-secondary">{label}</p>
        <p className="text-[22px] font-semibold leading-7 text-primary tnum">{value}</p>
      </div>
    </div>
  );
}

function Pill({ className, children, title }: { className?: string; children: ReactNode; title?: string }) {
  return <span title={title} className={cn("inline-flex items-center gap-1 whitespace-nowrap rounded-full px-2.5 py-0.5 text-[12.5px] font-semibold", className)}>{children}</span>;
}

function StatusPill({ status }: { status: string }) {
  const tx = useTx();
  const s = STATUS[status];
  return <Pill className={s?.[2] ?? "bg-sunken text-secondary"}>{s ? tx(s[0], s[1]) : status}</Pill>;
}

/** 0–100 quality score as a coloured pill. */
function ScorePill({ score }: { score: number | null | undefined }) {
  if (score == null) return <span className="text-muted">—</span>;
  const c = score >= 98 ? "bg-[#DCFCE7] text-[#15803D]" : score >= 90 ? "bg-[#FEF3C7] text-[#B45309]" : "bg-[#FEE2E2] text-[#B91C1C]";
  return <Pill className={cn("tnum", c)}>{formatNumber(score, { digits: 1 })}</Pill>;
}

/** 0–1 share as a thin bar + percent. */
function Meter({ value, className }: { value: number; className?: string }) {
  const pct = Math.max(0, Math.min(1, value)) * 100;
  const c = pct >= 95 ? "bg-[#22C55E]" : pct >= 80 ? "bg-[#F59E0B]" : "bg-[#EF4444]";
  return (
    <span className={cn("inline-flex items-center gap-2", className)}>
      <span className="h-2 w-20 overflow-hidden rounded-full bg-sunken">
        <span className={cn("block h-full rounded-full transition-[width] duration-700", c)} style={{ width: `${pct}%` }} />
      </span>
      <span className="w-12 text-right text-[13px] font-semibold text-secondary tnum">{formatNumber(pct, { digits: 0 })}%</span>
    </span>
  );
}

function Segmented<T extends string>({ value, onChange, items }: { value: T; onChange: (v: T) => void; items: { id: T; label: string; count?: number }[] }) {
  return (
    <div className="inline-flex flex-wrap gap-1 rounded-xl bg-sunken p-1">
      {items.map((it) => (
        <button
          key={it.id}
          type="button"
          onClick={() => onChange(it.id)}
          aria-pressed={value === it.id}
          className={cn("h-8 rounded-lg px-3 text-[13.5px] font-medium transition-colors", value === it.id ? "bg-surface text-primary shadow-[0_1px_3px_rgba(15,29,49,0.1)]" : "text-secondary hover:text-primary")}
        >
          {it.label}
          {it.count !== undefined && <span className="ml-1.5 text-muted tnum">{it.count}</span>}
        </button>
      ))}
    </div>
  );
}

function Body({ children }: { children: ReactNode }) {
  return <div className="mx-4 mt-5 space-y-5 pb-10 md:mx-6">{children}</div>;
}

/* ------------------------------------------------------------------ files + rebuild */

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
  if (!job.data) return <InlineLoading label={tx("Starting the update…", "Yenilənmə başlayır…")} />;
  const r = (job.data.result ?? {}) as Row;
  const ok = st === "succeeded";
  const bad = st === "failed";
  return (
    <div role="status" className={cn("mt-4 flex flex-wrap items-center gap-2 rounded-xl px-4 py-3 text-[14px]", ok ? "bg-[#DCFCE7] text-[#166534]" : bad ? "bg-[#FEE2E2] text-[#991B1B]" : "bg-accent-subtle text-accent-fg")}>
      <Icon name={ok ? "checkCircle" : bad ? "alertCircle" : "refresh"} size={18} className={ok || bad ? "" : "animate-spin"} />
      <strong>{ok ? tx("Data updated", "Data yeniləndi") : bad ? tx("Update failed", "Yenilənmə alınmadı") : tx("Updating data…", "Data yenilənir…")}</strong>
      {job.data.duration_ms ? <span>· {formatNumber(job.data.duration_ms / 1000, { digits: 1 })} s</span> : null}
      {r.version ? <span>· {tx("version", "versiya")} {String(r.version)} · {String(r.pending_aliases ?? 0)} {tx("names need a decision", "ad qərar gözləyir")}</span> : null}
      {job.data.error ? <span>· {String(job.data.error)}</span> : null}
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
  const remove = (r: Row) => {
    if (window.confirm(tx(`Delete “${String(r.file_name)}” permanently? An uploaded copy is deleted from the server. To only leave it out of the data, use “Exclude” instead.`, `“${String(r.file_name)}” birdəfəlik silinsin? Yüklənmiş nüsxə serverdən silinəcək. Yalnız datadan çıxarmaq üçün “Datadan çıxar” düyməsindən istifadə edin.`))) m.remove.mutate(String(r.source_id));
  };
  const toggleExclude = async (r: Row) => {
    await api(`/api/sources/${encodeURIComponent(String(r.source_id))}/${r.excluded ? "include" : "exclude"}`, { method: "POST" });
    m.refreshAll();
  };
  return (
    <Body>
      <QueryState query={q}>
        {(d) => {
          const src = d.sources as unknown as Row[];
          const w = (r: Row) => (r.warehouse as Row) ?? {};
          const tabular = src.filter((s) => s.kind !== "document");
          const scores = tabular.map((s) => w(s).quality_score as number).filter((x) => typeof x === "number");
          const avg = scores.length ? scores.reduce((a, b) => a + b, 0) / scores.length : null;
          const allSynthetic = src.length > 0 && src.every((x) => x.synthetic);
          const rows = tabular.reduce((a, s) => a + (Number(w(s).rows) || 0), 0);
          return (
            <>
              <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
                <Stat i={0} icon="folder" tone="blue" label={tx("Files", "Fayllar")} value={formatNumber(src.length)} />
                <Stat i={1} icon="layers" tone="indigo" label={tx("Tables / documents", "Cədvəl / sənəd")} value={`${tabular.length} / ${src.length - tabular.length}`} />
                <Stat i={2} icon="rows" tone="violet" label={tx("Rows read", "Oxunan sətir")} value={formatNumber(rows)} />
                <Stat i={3} icon="shield" tone="green" label={tx("Average data quality", "Orta data keyfiyyəti")} value={avg == null ? "—" : `${formatNumber(avg, { digits: 1 })} / 100`} />
              </div>

              <Card i={4} title={tx("Add data", "Data əlavə et")} sub={tx("Add files, then press “Update data” — the system reads and organises them by itself.", "Faylları əlavə edin, sonra “Datanı yenilə” düyməsini basın — sistem onları özü oxuyub təşkil edir.")}>
                <div
                  onDragOver={(e) => { e.preventDefault(); setDrag(true); }}
                  onDragLeave={() => setDrag(false)}
                  onDrop={(e) => { e.preventDefault(); setDrag(false); upload(e.dataTransfer.files); }}
                  className={cn("flex flex-col items-center gap-3 rounded-2xl border-2 border-dashed px-6 py-8 text-center transition-colors", drag ? "border-accent-fill bg-accent-subtle" : "border-line bg-sunken/50")}
                >
                  <span aria-hidden className="flex size-14 items-center justify-center rounded-2xl bg-gradient-to-br from-[#3B82F6] to-[#4F46E5] text-white shadow-[0_8px_20px_rgba(37,99,235,0.3)]"><Icon name="upload" size={26} strokeWidth={1.8} /></span>
                  <div>
                    <p className="text-[16px] font-semibold text-primary">{tx("Drag files here", "Faylları bura sürükləyin")}</p>
                    <p className="mt-0.5 text-[13.5px] text-muted">Excel · CSV · JSON · Parquet · PDF · Word · Markdown · TXT</p>
                  </div>
                  <input ref={fileRef} type="file" multiple className="sr-only" onChange={(e) => upload(e.target.files)} aria-label={tx("Upload files", "Fayl yüklə")} />
                  <div className="mt-1 flex flex-wrap justify-center gap-2">
                    <Button onClick={() => fileRef.current?.click()} loading={m.upload.isPending}>{tx("Choose files", "Fayl seç")}</Button>
                    <Button variant="primary" onClick={build} loading={m.build.isPending}><span className="inline-flex items-center gap-2"><Icon name="refresh" size={16} />{tx("Update data", "Datanı yenilə")}</span></Button>
                  </div>
                  <button type="button" onClick={() => m.loadDemo.mutate({ build: false })} disabled={m.loadDemo.isPending} className="text-[13px] text-muted underline-offset-2 hover:text-accent-fg hover:underline">
                    {m.loadDemo.isPending ? tx("Loading sample files…", "Nümunə fayllar yüklənir…") : tx("or load the sample factory files", "və ya nümunə zavod fayllarını yükləyin")}
                  </button>
                </div>
                {Boolean(d.rebuild_suggested) && <p className="mt-4 rounded-xl bg-[#FEF3C7] px-4 py-3 text-[14px] text-[#92400E]">{tx("Files changed since the last update — press “Update data” to apply.", "Son yenilənmədən sonra fayllar dəyişib — tətbiq etmək üçün “Datanı yenilə” düyməsini basın.")}</p>}
                {m.upload.isError && <ErrorState error={m.upload.error} />}
                {m.build.isError && <ErrorState error={m.build.error} />}
                {jobId && <BuildJob jobId={jobId} onDone={m.refreshAll} />}
              </Card>

              <ConnectorsCard />

              {!src.length ? (
                <EmptyState title={tx("No files yet", "Hələ fayl yoxdur")}>{tx("Add files or load the sample files, then update.", "Fayl əlavə edin və ya nümunə faylları yükləyin, sonra yeniləyin.")}</EmptyState>
              ) : (
                <Card i={5} title={tx("Your files", "Fayllarınız")} sub={`${tx("Data version", "Data versiyası")}: ${d.warehouse_version ?? "—"}`} actions={allSynthetic ? <SyntheticBadge /> : undefined} flush>
                  <ul className="divide-y divide-line-subtle">
                    {src.map((r) => {
                      const doc = r.kind === "document";
                      const wh = w(r);
                      return (
                        <li key={String(r.source_id)} className={cn("group flex flex-wrap items-center gap-x-5 gap-y-2 px-6 py-3.5 transition-colors hover:bg-hover/60", Boolean(r.excluded) && "bg-sunken/50 [&>*:not(:last-child):not(:nth-last-child(2))]:opacity-50")}>
                          <FileIcon name={String(r.file_name)} />
                          <div className="min-w-0 flex-1 basis-60">
                            <p className="truncate text-[15.5px] font-semibold text-primary">{String(r.file_name)}</p>
                            <p className="text-[13px] text-muted">
                              {doc ? tx("Document", "Sənəd") : `${formatNumber(Number(wh.rows) || 0)} ${tx("rows", "sətir")} · ${wh.mapped_tables ?? 0} ${tx("data types", "data növü")}`} · {formatTs(String(r.registered_at ?? ""))}
                            </p>
                          </div>
                          {!allSynthetic && <span className="w-24 text-right">{r.synthetic ? <SyntheticBadge /> : null}</span>}
                          <span className="flex w-32 items-center justify-end gap-2 text-[13px] text-secondary">{!doc && <>{tx("Quality", "Keyfiyyət")} <ScorePill score={wh.quality_score as number | null} /></>}</span>
                          <button type="button" onClick={() => void toggleExclude(r)} title={r.excluded ? tx("Bring back into the data", "Dataya qaytar") : tx("Exclude from the data (keeps the file)", "Datadan çıxar (fayl saxlanılır)")}
                            className={cn("inline-flex h-9 items-center gap-1.5 rounded-full px-3 text-[12.5px] font-semibold transition", r.excluded ? "bg-[#FEF3C7] text-[#B45309]" : "text-muted opacity-60 hover:bg-hover hover:text-primary group-hover:opacity-100")}>
                            <Icon name={r.excluded ? "eye" : "eyeOff"} size={15} />{r.excluded ? tx("Excluded · bring back", "Çıxarılıb · qaytar") : tx("Exclude", "Datadan çıxar")}
                          </button>
                          <button type="button" onClick={() => remove(r)} aria-label={`${tx("Delete", "Sil")} ${String(r.file_name)}`} title={tx("Delete permanently", "Birdəfəlik sil")} className="inline-flex size-9 items-center justify-center rounded-full text-muted opacity-60 transition hover:bg-[#FEE2E2] hover:text-[#B91C1C] group-hover:opacity-100">
                            <Icon name="trash" size={16} />
                          </button>
                        </li>
                      );
                    })}
                  </ul>
                </Card>
              )}
            </>
          );
        }}
      </QueryState>
    </Body>
  );
}

/* ------------------------------------------------------------------ how files were read */

function MappingTab() {
  const tx = useTx();
  const [filter, setFilter] = useState<"all" | "check" | "unmapped">("all");
  const q = useMappings({});
  const m = useDataHubMutations();
  return (
    <Body>
      <QueryState query={q}>
        {(raw) => {
          const d = raw as unknown as { tables: Row[]; columns: Row[] };
          const check = d.columns.filter((c) => ["needs_review", "pending"].includes(String(c.status)));
          const unmapped = d.columns.filter((c) => c.status === "unmapped");
          const cols = filter === "check" ? check : filter === "unmapped" ? unmapped : d.columns;
          return (
            <>
              <Card i={0} title={tx("What each sheet contains", "Hər vərəqdə nə var")} sub={tx("Each file sheet was recognised by its columns and values and placed into a standard data type.", "Hər fayl vərəqi sütun və dəyərlərinə görə tanınıb və standart data növünə yerləşdirilib.")} flush>
                <ul className="divide-y divide-line-subtle">
                  {d.tables.map((r, i) => {
                    const t = String(r.canonical_table ?? "");
                    return (
                      <li key={`${r.source_id}-${r.sheet}-${i}`} className="flex flex-wrap items-center gap-x-4 gap-y-2 px-6 py-3" title={(r.notes as string[] | undefined)?.join("; ")}>
                        <div className="min-w-0 flex-1 basis-56">
                          <p className="truncate text-[15px] text-primary">
                            <span className="font-semibold">{String(r.source_id)}</span>
                            {r.sheet && r.sheet !== "-" ? <span className="text-secondary"> › {String(r.sheet)}</span> : null}
                          </p>
                        </div>
                        <span aria-hidden className="text-muted">→</span>
                        <span className="flex min-w-0 flex-1 basis-48 items-center gap-2 text-[15px] font-semibold text-primary">
                          <TableIcon t={t} />
                          {t ? tableName(t, tx) : tx("Not recognised", "Tanınmayıb")}
                        </span>
                        <span className="text-[13px] text-secondary">{tx("Certainty", "Əminlik")}</span>
                        <Meter value={Number(r.table_score) || 0} />
                        <StatusPill status={String(r.mapping_status)} />
                      </li>
                    );
                  })}
                </ul>
              </Card>

              <Card
                i={1}
                title={tx("Column matching", "Sütunların uyğunlaşdırılması")}
                sub={tx("Which file column became which standard field. Uncertain matches wait for your confirmation.", "Hansı fayl sütununun hansı standart sahəyə çevrildiyi. Əmin olunmayan uyğunluqlar təsdiqinizi gözləyir.")}
                actions={
                  <Segmented
                    value={filter}
                    onChange={setFilter}
                    items={[
                      { id: "all", label: tx("All", "Hamısı"), count: d.columns.length },
                      { id: "check", label: tx("Needs a check", "Yoxlanılmalı"), count: check.length },
                      { id: "unmapped", label: tx("Not used", "İstifadə olunmur"), count: unmapped.length },
                    ]}
                  />
                }
                flush
              >
                <DataTable<Row>
                  caption="Column mappings"
                  hideCaption
                  rows={cols}
                  rowKey={(r, i) => `${r.source_id}-${r.sheet}-${r.source_column}-${i}`}
                  pageSize={15}
                  columns={[
                    { key: "source_column", header: tx("File column", "Fayl sütunu"), cell: (r) => <span><span className="font-semibold text-primary">{String(r.source_column)}</span><span className="block text-[12.5px] text-muted">{String(r.source_id)}{r.sheet && r.sheet !== "-" ? ` › ${String(r.sheet)}` : ""}</span></span> },
                    { key: "target", header: tx("Standard field", "Standart sahə"), cell: (r) => (r.canonical_column ? <span><span className="text-primary">{String(r.canonical_column).replace(/_/g, " ")}</span><span className="block text-[12.5px] text-muted">{tableName(String(r.canonical_table), tx)}</span></span> : <span className="text-muted">—</span>) },
                    { key: "score", header: tx("Certainty", "Əminlik"), cell: (r) => (r.canonical_column ? <Meter value={Number(r.score) || 0} /> : <span className="text-muted">—</span>) },
                    { key: "status", header: tx("Status", "Status"), cell: (r) => <StatusPill status={String(r.status)} /> },
                    {
                      key: "act",
                      header: "",
                      cell: (r) =>
                        r.canonical_column && ["needs_review", "pending"].includes(String(r.status)) ? (
                          <span className="flex justify-end gap-1">
                            {(["confirmed", "rejected"] as const).map((s) => (
                              <Button
                                key={s}
                                size="sm"
                                variant={s === "confirmed" ? "secondary" : "ghost"}
                                onClick={() => m.overrideMapping.mutate({ kind: "column", source_id: String(r.source_id), sheet: String(r.sheet ?? ""), source_column: String(r.source_column), canonical_table: String(r.canonical_table), canonical_column: String(r.canonical_column), status: s })}
                              >
                                {s === "confirmed" ? tx("Confirm", "Təsdiqlə") : tx("Reject", "Rədd et")}
                              </Button>
                            ))}
                          </span>
                        ) : null,
                    },
                  ]}
                />
                {m.overrideMapping.isSuccess && <p className="border-t border-line-subtle px-6 py-3 text-[14px] text-[#15803D]">{tx("Decision saved. Update the data to apply it.", "Qərar yadda saxlanıldı. Tətbiq etmək üçün datanı yeniləyin.")}</p>}
              </Card>
            </>
          );
        }}
      </QueryState>
    </Body>
  );
}

/* ------------------------------------------------------------------ quality */

function QualityTab() {
  const tx = useTx();
  const [type, setType] = useState("");
  const q = useQuality(type ? { issue_type: type, limit: 500 } : { limit: 500 });
  const ev = useEvidence();
  const sev = (s: unknown) => (["critical", "high", "medium", "low"].includes(String(s)) ? s : "low") as Severity;
  const issueName = (t: unknown) => (ISSUE_LABEL[String(t)] ? tx(...ISSUE_LABEL[String(t)]!) : String(t).replace(/_/g, " "));
  return (
    <Body>
      <QueryState query={q}>
        {(raw) => {
          const d = raw as unknown as { issues: Row[]; by_type: Row[]; sources: Row[]; total: number; score_formula?: string };
          const scored = d.sources.filter((s) => typeof s.quality_score === "number");
          const byType = Object.values(
            d.by_type.reduce<Record<string, { t: string; n: number; sev: unknown }>>((acc, r) => {
              const k = String(r.issue_type);
              const order = ["critical", "high", "medium", "low", "info"];
              const cur = acc[k];
              acc[k] = { t: k, n: (cur?.n ?? 0) + Number(r.n), sev: !cur || order.indexOf(String(r.severity)) < order.indexOf(String(cur.sev)) ? r.severity : cur.sev };
              return acc;
            }, {}),
          ).sort((a, b) => b.n - a.n);
          return (
            <>
              <Card i={0} title={tx("What kind of problems were found", "Hansı problemlər tapılıb")} sub={tx("Click a type to see only those problems below.", "Aşağıda yalnız həmin problemləri görmək üçün növə klikləyin.")}>
                <div className="flex flex-wrap gap-2">
                  {byType.map((t) => (
                    <button
                      key={t.t}
                      type="button"
                      onClick={() => setType(type === t.t ? "" : t.t)}
                      aria-pressed={type === t.t}
                      className={cn("nx-lift inline-flex items-center gap-2 rounded-2xl border px-4 py-2.5 text-left transition-colors", type === t.t ? "border-accent-fill bg-accent-subtle" : "border-line-subtle bg-surface hover:border-line")}
                    >
                      <SeverityBadge severity={sev(t.sev)} />
                      <span className="text-[15px] font-medium text-primary">{issueName(t.t)}</span>
                      <span className="rounded-full bg-sunken px-2 text-[13px] font-semibold text-secondary tnum">{formatNumber(t.n)}</span>
                    </button>
                  ))}
                </div>
              </Card>

              <div className="grid grid-cols-1 gap-5 xl:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)]">
                <Card
                  i={1}
                  title={tx("Quality by file", "Fayllar üzrə keyfiyyət")}
                  sub={tx("100 = no missing, wrong, duplicate or unknown values.", "100 = boş, səhv, təkrar və ya tanınmayan dəyər yoxdur.")}
                  flush
                >
                  <ul className="divide-y divide-line-subtle">
                    {scored.map((s) => (
                      <li key={String(s.source_id)} className="flex items-center gap-3 px-6 py-3">
                        <FileIcon name={String(s.file_name)} size={32} />
                        <span className="min-w-0 flex-1 truncate text-[14.5px] text-primary">{String(s.file_name)}</span>
                        {Number(s.issues) > 0 && <span className="text-[12.5px] text-muted">{formatNumber(Number(s.issues))} {tx("issues", "problem")}</span>}
                        <ScorePill score={s.quality_score as number} />
                      </li>
                    ))}
                  </ul>
                  {d.score_formula && (
                    <details className="border-t border-line-subtle px-6 py-3 text-[13px]">
                      <summary className="cursor-pointer text-secondary hover:text-primary">{tx("How the score is calculated", "Bal necə hesablanır")}</summary>
                      <div className="mt-2"><FormulaBlock formula={d.score_formula} /></div>
                    </details>
                  )}
                </Card>

                <Card
                  i={2}
                  title={type ? issueName(type) : tx("All problems", "Bütün problemlər")}
                  sub={`${formatNumber(d.total)} ${tx("found", "tapılıb")}`}
                  actions={type ? <Button size="sm" variant="ghost" onClick={() => setType("")}><span className="inline-flex items-center gap-1.5"><Icon name="close" size={14} />{tx("Clear filter", "Filtri sil")}</span></Button> : undefined}
                  flush
                >
                  <DataTable<Row>
                    caption="Quality issues"
                    hideCaption
                    rows={d.issues}
                    rowKey={(_, i) => `${i}`}
                    pageSize={12}
                    columns={[
                      { key: "severity", header: tx("Severity", "Ciddilik"), cell: (r) => <SeverityBadge severity={sev(r.severity)} /> },
                      { key: "where", header: tx("Where", "Harada"), cell: (r) => <span><span className="text-primary">{String(r.source_id)}</span><span className="block text-[12.5px] text-muted">{[r.sheet && r.sheet !== "-" ? String(r.sheet) : null, r.row != null ? `${tx("row", "sətir")} ${String(r.row)}` : null, r.column ? String(r.column) : null].filter(Boolean).join(" · ")}</span></span> },
                      { key: "detail", header: tx("What is wrong", "Nə problemdir"), cell: (r) => <span className="line-clamp-2 text-secondary">{!type && <strong className="text-primary">{issueName(r.issue_type)}: </strong>}{String(r.detail ?? "")}</span> },
                      {
                        key: "rec",
                        header: "",
                        cell: (r) =>
                          r.row != null && r.sheet ? (
                            <button type="button" className="whitespace-nowrap rounded-full bg-accent-subtle px-3 py-1 text-[13px] font-semibold text-accent-fg hover:bg-[var(--nx-accent-fill)] hover:text-white" onClick={() => ev.openRecords([`${r.source_id}:${r.sheet}:${r.row}`])}>
                              {tx("Open row", "Sətri aç")}
                            </button>
                          ) : null,
                      },
                    ]}
                  />
                </Card>
              </div>
            </>
          );
        }}
      </QueryState>
    </Body>
  );
}

/* ------------------------------------------------------------------ names that need a decision */

function EntitiesTab() {
  const tx = useTx();
  const q = useEntityReview({ include_decided: true });
  const m = useDataHubMutations();
  const ev = useEvidence();
  return (
    <Body>
      <QueryState query={q} isEmpty={(d) => !((d as unknown as { items: Row[] }).items ?? []).length} empty={<EmptyState title={tx("Nothing needs a decision", "Qərar gözləyən heç nə yoxdur")} />}>
        {(raw) => {
          const items = (raw as unknown as { items: Row[] }).items;
          return (
            <>
              <div className="nx-anim flex items-start gap-3 rounded-2xl bg-accent-subtle px-5 py-4 text-[14.5px] leading-6 text-primary">
                <IconTile name="bulb" tone="blue" size={36} />
                <p>{tx("Some names in the files could mean more than one machine or product. They are never merged automatically — pick the right one (or reject), then update the data.", "Fayllardakı bəzi adlar birdən çox avadanlıq və ya məhsul mənasını verə bilər. Onlar heç vaxt avtomatik birləşdirilmir — düzgün olanı seçin (və ya rədd edin), sonra datanı yeniləyin.")}</p>
              </div>
              {m.decideEntity.isSuccess && <p className="rounded-xl bg-[#DCFCE7] px-4 py-3 text-[14px] text-[#166534]">{tx("Decision saved. Update the data to apply it.", "Qərar yadda saxlanıldı. Tətbiq etmək üçün datanı yeniləyin.")}</p>}
              {m.decideEntity.isError && <ErrorState error={m.decideEntity.error} />}
              <ul className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                {items.map((it, i) => {
                  const cands = (it.candidates as Row[]) ?? [];
                  const dec = Array.isArray(it.decision) ? (it.decision as Row[]) : it.decision ? [it.decision as Row] : [];
                  const decOf = (id: unknown) => dec.find((x) => String(x.canonical_id) === String(id))?.status as string | undefined;
                  const real = cands.filter((c) => c.canonical_id != null);
                  return (
                    <li key={String(it.review_id)} className="nx-card nx-anim p-5" style={{ "--i": Math.min(i, 10) } as CSSProperties}>
                      <div className="flex flex-wrap items-center gap-2">
                        <Pill className="bg-sunken text-secondary">{tableName(String(it.entity_type), tx)}</Pill>
                        {dec.length ? <Pill className="bg-[#DCFCE7] text-[#15803D]"><Icon name="check" size={12} strokeWidth={2.2} />{tx("Decided", "Qərar verilib")}</Pill> : real.length ? <Pill className="bg-[#FEF3C7] text-[#B45309]">{tx("Waiting for you", "Sizi gözləyir")}</Pill> : <Pill className="bg-sunken text-secondary">{tx("No match", "Uyğun yoxdur")}</Pill>}
                      </div>
                      <p className="mt-3 text-[13px] text-secondary">{tx("Name in the file", "Fayldakı ad")}</p>
                      <p className="text-[20px] font-semibold text-primary">“{String(it.alias)}”</p>
                      {!real.length ? (
                        <p className="mt-3 rounded-xl bg-sunken px-4 py-3 text-[14px] leading-6 text-secondary">
                          {tx("This code was not found in the master data, so its rows are kept as “unknown” and are not linked to any machine.", "Bu kod əsas məlumatlarda tapılmadı, ona görə onun sətirləri “tanınmayan” kimi saxlanılır və heç bir avadanlığa bağlanmır.")}
                        </p>
                      ) : (
                        <>
                          <p className="mt-3 text-[13px] text-secondary">{tx("Which one is it?", "Hansıdır?")}</p>
                          <ul className="mt-2 space-y-2">
                            {real.map((c) => {
                              const e = (c.evidence as Row) ?? {};
                              const st = decOf(c.canonical_id);
                              return (
                                <li key={String(c.canonical_id)} className={cn("flex flex-wrap items-center gap-2 rounded-xl border px-3 py-2.5", st === "confirmed" ? "border-[#86EFAC] bg-[#F0FDF4]" : "border-line-subtle")}>
                                  <span className="min-w-0 flex-1">
                                    <span className="font-semibold text-primary">{String(c.canonical_id)}</span>
                                    <span className="block text-[12.5px] text-muted">{e.reason ? String(e.reason) : `${tx("match", "uyğunluq")} ${formatNumber((Number(c.score) || 0) * 100, { digits: 0 })}%`}</span>
                                  </span>
                                  {e.record_id ? <Button size="sm" variant="ghost" onClick={() => ev.openRecords([String(e.record_id)])}>{tx("Source", "Mənbə")}</Button> : null}
                                  {st ? (
                                    <StatusPill status={st} />
                                  ) : (
                                    <>
                                      <Button size="sm" variant="primary" onClick={() => m.decideEntity.mutate({ reviewId: String(it.review_id), action: "confirm", canonical_id: String(c.canonical_id) })}>{tx("This one", "Budur")}</Button>
                                      <Button size="sm" variant="ghost" onClick={() => m.decideEntity.mutate({ reviewId: String(it.review_id), action: "reject", canonical_id: String(c.canonical_id) })}>{tx("No", "Xeyr")}</Button>
                                    </>
                                  )}
                                </li>
                              );
                            })}
                          </ul>
                        </>
                      )}
                    </li>
                  );
                })}
              </ul>
            </>
          );
        }}
      </QueryState>
    </Body>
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
  const list = useMemo(
    () => (((tables.data as { tables?: Row[] } | undefined)?.tables ?? []) as { name: string; rows: number }[]).slice().sort((a, b) => tableName(a.name, tx).localeCompare(tableName(b.name, tx))),
    [tables.data, tx],
  );
  return (
    <Body>
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-[18rem_minmax(0,1fr)]">
        <Card i={0} title={tx("Data types", "Data növləri")} sub={tx("Everything the files were organised into.", "Faylların təşkil olunduğu bütün növlər.")} flush>
          <ul className="max-h-[38rem] overflow-y-auto p-2">
            {list.map((t) => (
              <li key={t.name}>
                <button
                  type="button"
                  onClick={() => { setName(t.name); setPage(0); }}
                  className={cn("flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left transition-colors", name === t.name ? "bg-accent-fill text-accent-on shadow-[0_4px_12px_rgba(37,99,235,0.25)]" : "hover:bg-hover")}
                >
                  <IconTile name={tableIcon(t.name)} tone={name === t.name ? "blue" : tableTone(t.name)} size={30} />
                  <span className={cn("min-w-0 flex-1 truncate text-[14.5px] font-medium", name === t.name ? "" : "text-primary")}>{tableName(t.name, tx)}</span>
                  <span className={cn("text-[12.5px] tnum", name === t.name ? "text-white/80" : "text-muted")}>{formatNumber(t.rows)}</span>
                </button>
              </li>
            ))}
          </ul>
        </Card>
        <Card
          i={1}
          title={name ? <span className="flex items-center gap-2"><TableIcon t={name} size={30} />{tableName(name, tx)}</span> : tx("Choose a data type", "Data növü seçin")}
          sub={name ? tx("Every row remembers its original file, sheet and row — click a record to see the original.", "Hər sətir orijinal fayl, vərəq və sətri yadda saxlayır — orijinalı görmək üçün qeydə klikləyin.") : undefined}
          flush
        >
          {!name ? (
            <div className="flex flex-col items-center gap-2 px-6 py-16 text-center">
              <IconTile name="table" tone="blue" size={56} />
              <p className="text-[16px] font-semibold text-primary">{tx("Pick a data type on the left", "Soldan data növü seçin")}</p>
              <p className="text-[14px] text-secondary">{tx("Its rows will appear here.", "Onun sətirləri burada görünəcək.")}</p>
            </div>
          ) : (
            <QueryState query={rows}>
              {(d) => {
                const r = (d.rows ?? []) as Row[];
                const cols = inferColumns(r)
                  .filter((c) => !String(c.key).startsWith("_") || c.key === "_record_id")
                  .map((c) =>
                    c.key === "_record_id"
                      ? { ...c, header: tx("Original", "Orijinal"), cell: (row: Row) => <button type="button" className="whitespace-nowrap rounded-full bg-accent-subtle px-3 py-1 text-[12.5px] font-semibold text-accent-fg hover:bg-[var(--nx-accent-fill)] hover:text-white" onClick={() => ev.openRecords([String(row._record_id)])}>{tx("Open", "Aç")}</button> }
                      : { ...c, header: String(c.key).replace(/_/g, " ") },
                  );
                return <DataTable caption={name} hideCaption rows={r} columns={cols} rowKey={(x, i) => String(x._record_id ?? i)} page={page} total={(d.total as number) ?? null} onPageChange={setPage} maxHeight="34rem" />;
              }}
            </QueryState>
          )}
        </Card>
      </div>
    </Body>
  );
}

/* ------------------------------------------------------------------ links */

function RelationshipsTab() {
  const tx = useTx();
  const q = useRelationships();
  return (
    <Body>
      <QueryState query={q}>
        {(d) => {
          const rels = (d.relationships as Row[]).slice().sort((a, b) => tableName(String(a.from_table), tx).localeCompare(tableName(String(b.from_table), tx)));
          return (
            <Card i={0} title={tx("How the data is connected", "Data necə əlaqələndirilib")} sub={tx("Records are linked through shared codes (e.g. machine id). Coverage = share of codes that were found on the other side.", "Qeydlər ortaq kodlarla (məs. avadanlıq kodu) əlaqələndirilir. Əhatə = kodların qarşı tərəfdə tapılan payı.")} flush>
              <ul className="divide-y divide-line-subtle">
                {rels.map((r, i) => {
                  const from = String(r.from_table);
                  const to = String(r.to_table);
                  return (
                    <li key={i} className="flex flex-wrap items-center gap-x-4 gap-y-2 px-6 py-3">
                      <span className="flex min-w-0 flex-1 basis-48 items-center gap-2 text-[15px] font-semibold text-primary"><TableIcon t={from} />{tableName(from, tx)}</span>
                      <span className="flex items-center gap-2 text-[13px] text-muted">
                        <span className="rounded-full bg-sunken px-2.5 py-0.5 font-mono">{String(r.from_column)}</span>→
                      </span>
                      <span className="flex min-w-0 flex-1 basis-48 items-center gap-2 text-[15px] font-semibold text-primary"><TableIcon t={to} />{tableName(to, tx)}</span>
                      {r.method === "declared" ? <Pill className="bg-[#DBEAFE] text-[#1D4ED8]">{tx("Known link", "Məlum əlaqə")}</Pill> : <Pill className="bg-[#EDE9FE] text-[#6D28D9]">{tx("Discovered", "Aşkarlanıb")}</Pill>}
                      <Meter value={Number(r.coverage) || 0} />
                    </li>
                  );
                })}
              </ul>
            </Card>
          );
        }}
      </QueryState>
    </Body>
  );
}

function TabLabel({ icon, text }: { icon: IconName; text: string }) {
  return <span className="inline-flex items-center gap-2"><Icon name={icon} size={16} strokeWidth={1.8} />{text}</span>;
}

export function DataHub() {
  const { t } = useT();
  const tx = useTx();
  const [tab, setTab] = useState<TabId>("sources");
  const review = useEntityReview({});
  const pending = (review.data as { undecided?: number } | undefined)?.undecided;
  return (
    <div className="flex min-h-0 flex-col">
      <PageHeader title={t("page.data.title")} description={t("page.data.desc")} />
      <div className="mx-4 mt-3 md:mx-6">
        <Tabs<TabId>
          label={tx("Data sections", "Data bölmələri")}
          value={tab}
          onChange={setTab}
          items={[
            { id: "sources", label: <TabLabel icon="folder" text={tx("Files", "Fayllar")} /> },
            { id: "mapping", label: <TabLabel icon="compass" text={tx("How files were read", "Faylların oxunması")} /> },
            { id: "quality", label: <TabLabel icon="shield" text={tx("Data quality", "Data keyfiyyəti")} /> },
            // technical tabs (data types, links) are kept in code but not shown — the product stays simple
            { id: "entities", label: <TabLabel icon="help" text={tx("Needs decision", "Qərar gözləyir")} />, count: pending || undefined },
            { id: "memory", label: <TabLabel icon="bulb" text={tx("Memory", "Yaddaş")} /> },
            { id: "api", label: <TabLabel icon="link" text="API" /> },
          ]}
        />
      </div>
      <div key={tab} className="nx-anim">
        {tab === "sources" && <SourcesTab />}
        {tab === "mapping" && <MappingTab />}
        {tab === "quality" && <QualityTab />}
        {tab === "entities" && <EntitiesTab />}
        {tab === "tables" && <TablesTab />}
        {tab === "relationships" && <RelationshipsTab />}
        {tab === "memory" && <MemoryTab />}
        {tab === "api" && <ApiTab />}
      </div>
    </div>
  );
}
