"use client";

/**
 * Read-only connections to a database (SELECT only) or a REST API (GET only). A sync stores a snapshot as an
 * ordinary source; "Update data" then builds it like any uploaded file.
 */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "@/lib/api/client";
import { Icon, IconTile } from "@/components/ui/Icon";
import { ErrorState, InlineLoading } from "@/components/ui/States";
import { formatTs } from "@/lib/format";
import { useTx } from "@/lib/i18n";
import { cn } from "@/lib/cn";

type Conn = { id: string; name: string; kind: "database" | "rest"; dsn?: string | null; query?: string | null; url?: string | null; records_path?: string | null; last_sync?: { at: string; rows: number } | null };

/** Ready-made starting points for common industrial systems (examples only; nothing is connected until tested). */
const PRESETS: { id: string; label: string; kind: "database" | "rest"; name: string; dsn?: string; query?: string; url?: string; user?: string; password?: string }[] = [
  { id: "1c", label: "1C (OData)", kind: "rest", name: "1C anbar qalıqları", url: "https://1c-server/base/odata/standard.odata/AccumulationRegister_ТоварыНаСкладах_Balance?$format=json", user: "odata_reader", password: "${ENV:ONEC_PASSWORD}" },
  { id: "sap", label: "SAP (OData)", kind: "rest", name: "SAP texniki xidmət sifarişləri", url: "https://sap-gw:44300/sap/opu/odata/sap/API_MAINTENANCEORDER/MaintenanceOrder?$format=json", user: "reader", password: "${ENV:SAP_PASSWORD}" },
  { id: "mssql", label: "MS SQL (ERP / MES)", kind: "database", name: "MES istehsal partiyaları", dsn: "mssql+pytds://reader:${ENV:MES_DB_PASSWORD}@mes-sql:1433/MES", query: "SELECT run_id, line, start_ts, end_ts, good_qty FROM dbo.production_runs WHERE start_ts >= '2026-01-01'" },
  { id: "pg", label: "PostgreSQL", kind: "database", name: "Keyfiyyət laboratoriyası", dsn: "postgresql://reader:${ENV:LIMS_DB_PASSWORD}@lims-db:5432/lims", query: "SELECT sample_id, batch, tested_at, result FROM lab_results" },
  { id: "rest", label: "REST API", kind: "rest", name: "Sensor tarixçəsi", url: "https://historian.local/api/v1/readings?from=2026-11-01" },
];
type Preview = { columns: string[]; rows: (string | null)[][]; row_count: number };

export function ConnectorsCard() {
  const tx = useTx();
  const qc = useQueryClient();
  const list = useQuery({ queryKey: ["connectors"], queryFn: ({ signal }) => api<{ connectors: Conn[] }>("/api/connectors", { signal }) });
  const [open, setOpen] = useState(false);
  const [kind, setKind] = useState<"database" | "rest">("database");
  const [form, setForm] = useState({ name: "", dsn: "", query: "", url: "", records_path: "", user: "", password: "" });
  const body = () => ({ name: form.name.trim(), kind, ...(kind === "database" ? { dsn: form.dsn.trim(), query: form.query }
    : { url: form.url.trim(), records_path: form.records_path.trim() || null, auth_user: form.user.trim() || null, auth_password: form.password || null }) });
  const usePreset = (p: (typeof PRESETS)[number]) => {
    setKind(p.kind);
    test.reset();
    setForm({ name: p.name, dsn: p.dsn ?? "", query: p.query ?? "", url: p.url ?? "", records_path: "", user: p.user ?? "", password: p.password ?? "" });
  };
  const test = useMutation({ mutationFn: () => api<Preview>("/api/connectors/test", { method: "POST", body: body(), timeoutMs: 60_000 }) });
  const save = useMutation({
    mutationFn: async () => {
      const c = await api<Conn>("/api/connectors", { method: "POST", body: body() });
      return api<{ rows: number }>(`/api/connectors/${c.id}/sync`, { method: "POST", timeoutMs: 120_000 });
    },
    onSuccess: () => { void qc.invalidateQueries(); setOpen(false); test.reset(); },
  });
  const sync = useMutation({ mutationFn: (id: string) => api(`/api/connectors/${id}/sync`, { method: "POST", timeoutMs: 120_000 }), onSuccess: () => qc.invalidateQueries() });
  const input = "h-11 w-full rounded-xl border border-line bg-surface px-3.5 text-[14.5px] text-primary placeholder:text-muted";
  const conns = list.data?.connectors ?? [];

  return (
    <section className="nx-card nx-anim overflow-hidden">
      <header className="flex flex-wrap items-center gap-3 px-6 pb-4 pt-5">
        <IconTile name="link" tone="indigo" size={38} />
        <div className="min-w-0 flex-1">
          <h2 className="text-[19px] font-semibold text-primary">{tx("Connect a system", "Sistemə qoşul")}</h2>
          <p className="mt-0.5 text-[14px] text-secondary">{tx("Read-only: a database (SELECT only) or a REST API (GET only). Nothing is ever written back.", "Yalnız oxuma: verilənlər bazası (yalnız SELECT) və ya REST API (yalnız GET). Heç vaxt geri heç nə yazılmır.")}</p>
        </div>
        <button type="button" onClick={() => setOpen((o) => !o)} className="inline-flex h-10 items-center gap-2 rounded-xl border border-line px-4 text-[14px] font-semibold text-accent-fg hover:bg-accent-subtle">
          <Icon name={open ? "close" : "link"} size={15} />{open ? tx("Close", "Bağla") : tx("New connection", "Yeni qoşulma")}
        </button>
      </header>

      {open && (
        <div className="nx-anim space-y-3 border-t border-line-subtle px-6 py-5">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="mr-1 text-[13px] text-secondary">{tx("Templates:", "Şablonlar:")}</span>
            {PRESETS.map((p) => (
              <button key={p.id} type="button" onClick={() => usePreset(p)} className="rounded-full border border-line-subtle px-3 py-1 text-[13px] font-medium text-secondary hover:border-accent-fg hover:text-accent-fg">{p.label}</button>
            ))}
          </div>
          <div className="inline-flex rounded-xl bg-sunken p-1">
            {(["database", "rest"] as const).map((k) => (
              <button key={k} type="button" onClick={() => { setKind(k); test.reset(); }} aria-pressed={kind === k}
                className={cn("h-9 rounded-lg px-4 text-[14px] font-medium", kind === k ? "bg-accent-fill text-accent-on shadow-sm" : "text-secondary hover:text-primary")}>
                {k === "database" ? tx("Database", "Verilənlər bazası") : "REST API"}
              </button>
            ))}
          </div>
          <input className={input} placeholder={tx("Name, e.g. MES production runs", "Ad, məs. MES istehsal partiyaları")} value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
          {kind === "database" ? (
            <>
              <input className={cn(input, "font-mono text-[13px]")} placeholder="postgresql://reader:${ENV:MES_DB_PASSWORD}@mes-db:5432/mes" value={form.dsn} onChange={(e) => setForm({ ...form, dsn: e.target.value })} />
              <textarea className={cn(input, "h-28 py-2.5 font-mono text-[13px]")} placeholder="SELECT run_id, line, start_ts, good_qty FROM production_runs WHERE start_ts >= '2026-01-01'" value={form.query} onChange={(e) => setForm({ ...form, query: e.target.value })} />
            </>
          ) : (
            <>
              <input className={cn(input, "font-mono text-[13px]")} placeholder="https://historian.local/api/v1/readings?from=2026-11-01" value={form.url} onChange={(e) => setForm({ ...form, url: e.target.value })} />
              <div className="grid gap-3 sm:grid-cols-2">
                <input className={input} placeholder={tx("Login (optional)", "Login (istəyə görə)")} value={form.user} onChange={(e) => setForm({ ...form, user: e.target.value })} />
                <input className={cn(input, "font-mono text-[13px]")} placeholder={tx("Password: ${ENV:NAME}", "Parol: ${ENV:AD}")} value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} />
              </div>
              <input className={input} placeholder={tx("Records path (optional; OData / lists are found automatically)", "Qeydlərin yolu (istəyə görə; OData və siyahılar avtomatik tapılır)")} value={form.records_path} onChange={(e) => setForm({ ...form, records_path: e.target.value })} />
            </>
          )}
          <p className="text-[12.5px] text-muted">{tx("Passwords and tokens: write ${ENV:NAME}; the value is read from the server environment, never stored.", "Parol və tokenlər: ${ENV:AD} yazın; dəyər server mühitindən oxunur, heç vaxt saxlanılmır.")}</p>
          <div className="flex flex-wrap gap-2">
            <button type="button" disabled={form.name.trim().length < 2 || test.isPending} onClick={() => test.mutate()} className="inline-flex h-10 items-center gap-2 rounded-xl border border-line px-4 text-[14px] font-semibold text-secondary hover:text-primary disabled:opacity-50">
              <Icon name="search" size={15} />{tx("Test (preview)", "Yoxla (önbaxış)")}
            </button>
            <button type="button" disabled={!test.data || save.isPending} onClick={() => save.mutate()} className="inline-flex h-10 items-center gap-2 rounded-xl bg-accent-fill px-4 text-[14px] font-semibold text-accent-on hover:bg-accent-hover disabled:opacity-50">
              <Icon name="download" size={15} />{tx("Save and take snapshot", "Saxla və snapshot götür")}
            </button>
          </div>
          {(test.isPending || save.isPending) && <InlineLoading label={tx("Reading (read-only)…", "Oxunur (yalnız oxuma)…")} />}
          {test.isError && <ErrorState error={test.error} />}
          {save.isError && <ErrorState error={save.error} />}
          {test.data && (
            <div className="overflow-auto rounded-xl border border-line-subtle">
              <p className="bg-sunken px-3 py-1.5 text-[12.5px] text-secondary">{tx(`${test.data.row_count} rows · first ${test.data.rows.length} shown`, `${test.data.row_count} sətir · ilk ${test.data.rows.length}-i göstərilir`)}</p>
              <table className="w-full text-[12.5px]">
                <thead><tr>{test.data.columns.map((c) => <th key={c} className="whitespace-nowrap px-3 py-1.5 text-left font-semibold text-secondary">{c}</th>)}</tr></thead>
                <tbody>{test.data.rows.slice(0, 8).map((r, i) => <tr key={i} className="border-t border-line-subtle">{r.map((v, j) => <td key={j} className="whitespace-nowrap px-3 py-1.5 text-primary">{v ?? "—"}</td>)}</tr>)}</tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {conns.length > 0 && (
        <ul className="divide-y divide-line-subtle border-t border-line-subtle">
          {conns.map((c) => (
            <li key={c.id} className="flex flex-wrap items-center gap-x-4 gap-y-2 px-6 py-3">
              <IconTile name={c.kind === "database" ? "table" : "link"} tone="indigo" size={32} />
              <span className="min-w-0 flex-1">
                <span className="block truncate text-[15px] font-semibold text-primary">{c.name}</span>
                <span className="block truncate font-mono text-[12px] text-muted">{c.kind === "database" ? c.dsn : c.url}</span>
              </span>
              <span className="text-[12.5px] text-secondary">{c.last_sync ? `${formatTs(c.last_sync.at)} · ${c.last_sync.rows} ${tx("rows", "sətir")}` : tx("not synced", "yüklənməyib")}</span>
              <button type="button" disabled={sync.isPending} onClick={() => sync.mutate(c.id)} className="inline-flex h-9 items-center gap-1.5 rounded-full border border-line-subtle px-3 text-[13px] text-secondary hover:text-primary disabled:opacity-50">
                <Icon name="refresh" size={13} className={sync.isPending && sync.variables === c.id ? "animate-spin" : ""} />{tx("Take a new snapshot", "Yeni snapshot")}
              </button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
