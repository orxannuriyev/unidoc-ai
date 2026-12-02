"use client";

/**
 * Organisation rules, edited by people and audited on the server:
 * KPI targets (answers compare a computed KPI with them), data freshness warning, and personal-data masking.
 */
import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import * as ep from "@/lib/api/endpoints";
import { Icon, IconTile } from "@/components/ui/Icon";
import { ErrorState, InlineLoading } from "@/components/ui/States";
import { useT, useTx } from "@/lib/i18n";
import { cn } from "@/lib/cn";

type Metric = ep.MemoryState["metrics"][number];
const TARGET_UNITS = new Set(["ratio", "min", "units", "units/h", "orders", "currency"]);

export function RulesCard({ metrics }: { metrics: Metric[] }) {
  const tx = useTx();
  const { lang } = useT();
  const qc = useQueryClient();
  const rules = useQuery({ queryKey: ["rules"], queryFn: ({ signal }) => ep.getRules({ signal }) });
  const [targets, setTargets] = useState<Record<string, ep.KpiTarget>>({});
  const [days, setDays] = useState(2);
  const [cols, setCols] = useState<string[]>([]);
  const [emails, setEmails] = useState(true);
  const [phones, setPhones] = useState(true);
  const [newMetric, setNewMetric] = useState("");
  const [newCol, setNewCol] = useState("");
  const [dirty, setDirty] = useState(false);

  useEffect(() => {
    const r = rules.data;
    if (!r) return;
    setTargets(r.kpi_targets);
    setDays(r.freshness.warn_after_days);
    setCols(r.privacy.sensitive_columns ?? []);
    setEmails(r.privacy.mask_emails !== false);
    setPhones(r.privacy.mask_phones !== false);
    setDirty(false);
  }, [rules.data]);

  const save = useMutation({
    mutationFn: () => ep.putRules({
      kpi_targets: targets,
      freshness: { warn_after_days: days },
      privacy: { sensitive_columns: cols, mask_emails: emails, mask_phones: phones },
    }),
    onSuccess: (r) => { qc.setQueryData(["rules"], r); setDirty(false); },
  });

  const meta = (m: string) => metrics.find((x) => x.metric === m);
  const name = (m: string) => { const x = meta(m); return x ? x.label[lang] ?? x.label.en ?? m : m; };
  const isRatio = (m: string) => meta(m)?.unit === "ratio";
  const active = Object.entries(targets).filter(([m, t]) => t.target !== null && meta(m));
  const addable = metrics.filter((m) => TARGET_UNITS.has(m.unit ?? "") && !active.some(([a]) => a === m.metric));
  const touch = () => setDirty(true);
  const setTarget = (m: string, shown: string) => {
    const n = Number(shown.replace(",", "."));
    if (!Number.isFinite(n) || n < 0) return;
    setTargets((t) => ({ ...t, [m]: { ...t[m], target: isRatio(m) ? n / 100 : n } }));
    touch();
  };
  const colOk = /^[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*$/i.test(newCol.trim());
  const field = "h-10 rounded-xl border border-line bg-surface px-3 text-[14.5px] text-primary";

  return (
    <section className="nx-card nx-anim overflow-hidden">
      <header className="flex flex-wrap items-center gap-3 px-6 pb-4 pt-5">
        <IconTile name="shield" tone="violet" size={38} />
        <div className="min-w-0 flex-1">
          <h2 className="text-[19px] font-semibold text-primary">{tx("Organisation rules", "Təşkilat qaydaları")}</h2>
          <p className="mt-0.5 text-[14px] text-secondary">{tx(
            "Your own targets and policies. Answers cite them as a business rule; every change is recorded in the audit log.",
            "Sizin öz hədəf və siyasətləriniz. Cavablar onlara biznes qaydası kimi istinad edir; hər dəyişiklik audit jurnalına yazılır.",
          )}</p>
        </div>
        <button type="button" disabled={!dirty || save.isPending} onClick={() => save.mutate()}
          className="inline-flex h-10 items-center gap-2 rounded-xl bg-accent-fill px-4 text-[14px] font-semibold text-accent-on hover:bg-accent-hover disabled:opacity-50">
          <Icon name="check" size={15} />{tx("Save", "Yadda saxla")}
        </button>
      </header>
      {rules.isLoading && <div className="px-6 pb-5"><InlineLoading label={tx("Loading…", "Yüklənir…")} /></div>}
      {rules.isError && <div className="px-6 pb-5"><ErrorState error={rules.error} onRetry={() => void rules.refetch()} /></div>}
      {save.isError && <div className="px-6 pb-3"><ErrorState error={save.error} /></div>}

      {rules.data && (
        <div className="grid gap-px border-t border-line-subtle bg-line-subtle lg:grid-cols-[1.35fr_1fr_1fr]">
          {/* KPI targets */}
          <div className="bg-surface px-6 py-5">
            <h3 className="flex items-center gap-2 text-[15px] font-semibold text-primary"><Icon name="target" size={16} className="text-accent-fg" />{tx("KPI targets", "KPI hədəfləri")}</h3>
            <ul className="mt-3 space-y-2">
              {active.map(([m, t]) => (
                <li key={m} className="flex items-center gap-2">
                  <span className="min-w-0 flex-1 text-[14px] leading-5 text-primary">{name(m)}</span>
                  <span title={t.direction === "lower_is_better" ? tx("at most", "ən çox") : tx("at least", "ən az")}
                    className={cn("rounded-full px-2 py-0.5 text-[12px] font-semibold", t.direction === "lower_is_better" ? "bg-amber-500/10 text-amber-700 dark:text-amber-300" : "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300")}>
                    {t.direction === "lower_is_better" ? "≤" : "≥"}
                  </span>
                  <input aria-label={name(m)} inputMode="decimal" className={cn(field, "w-20 text-right tabular-nums")}
                    defaultValue={isRatio(m) ? +(Number(t.target) * 100).toFixed(2) : t.target ?? ""}
                    onBlur={(e) => setTarget(m, e.target.value)} />
                  <span className="w-8 text-[13px] text-muted">{isRatio(m) ? "%" : meta(m)?.unit === "min" ? tx("min", "dəq") : ""}</span>
                  <button type="button" aria-label={tx("Remove", "Sil")} onClick={() => { setTargets((x) => ({ ...x, [m]: { target: null } })); touch(); }}
                    className="grid h-8 w-8 place-items-center rounded-lg text-muted hover:bg-hover hover:text-primary"><Icon name="close" size={14} /></button>
                </li>
              ))}
              {active.length === 0 && <li className="text-[13.5px] text-muted">{tx("No targets set.", "Hədəf təyin edilməyib.")}</li>}
            </ul>
            {addable.length > 0 && (
              <div className="mt-3 flex gap-2">
                <select aria-label={tx("Metric", "Göstərici")} value={newMetric} onChange={(e) => setNewMetric(e.target.value)} className={cn(field, "min-w-0 flex-1")}>
                  <option value="">{tx("Add a target…", "Hədəf əlavə et…")}</option>
                  {addable.map((m) => <option key={m.metric} value={m.metric}>{name(m.metric)}</option>)}
                </select>
                <button type="button" disabled={!newMetric} onClick={() => {
                  const dir = meta(newMetric)?.direction === "lower_is_better" ? "lower_is_better" : "higher_is_better";
                  setTargets((x) => ({ ...x, [newMetric]: { target: 0, direction: dir } })); setNewMetric(""); touch();
                }} className="inline-flex h-10 items-center rounded-xl border border-line px-3 text-[14px] font-semibold text-accent-fg hover:bg-accent-subtle disabled:opacity-50">
                  <Icon name="plus" size={15} />
                </button>
              </div>
            )}
          </div>

          {/* Freshness */}
          <div className="bg-surface px-6 py-5">
            <h3 className="flex items-center gap-2 text-[15px] font-semibold text-primary"><Icon name="clock" size={16} className="text-accent-fg" />{tx("Data freshness", "Data təzəliyi")}</h3>
            <p className="mt-2 text-[13.5px] leading-5 text-secondary">{tx(
              "Warn in an answer when the data behind it ends this many days before the asked period ends.",
              "Cavabın arxasındakı data soruşulan dövrün sonundan bu qədər gün əvvəl bitirsə, cavabda xəbərdarlıq et.",
            )}</p>
            <div className="mt-3 flex items-center gap-2">
              <input type="number" min={0} max={365} aria-label={tx("Days", "Gün")} value={days}
                onChange={(e) => { const n = Math.round(Number(e.target.value)); if (Number.isFinite(n) && n >= 0 && n <= 365) { setDays(n); touch(); } }}
                className={cn(field, "w-24 tabular-nums")} />
              <span className="text-[14px] text-secondary">{tx("days", "gün")}</span>
            </div>
            <p className="mt-3 text-[12.5px] text-muted">{tx("A period entirely after the data is never answered with 0 — the answer says the data ends earlier.", "Tamamilə datadan sonrakı dövr heç vaxt 0 kimi cavablanmır — cavab datanın daha əvvəl bitdiyini deyir.")}</p>
          </div>

          {/* Privacy */}
          <div className="bg-surface px-6 py-5">
            <h3 className="flex items-center gap-2 text-[15px] font-semibold text-primary"><Icon name="eyeOff" size={16} className="text-accent-fg" />{tx("Personal data", "Şəxsi məlumat")}</h3>
            <p className="mt-2 text-[13.5px] leading-5 text-secondary">{tx(
              "Masked before evidence reaches the AI model, the API or the screen.",
              "Sübut AI modelinə, API-yə və ekrana çatmazdan əvvəl gizlədilir.",
            )}</p>
            <div className="mt-3 flex flex-wrap gap-1.5">
              {cols.map((c) => (
                <span key={c} className="inline-flex items-center gap-1 rounded-full bg-sunken py-1 pl-3 pr-1 font-mono text-[12.5px] text-primary">
                  {c}
                  <button type="button" aria-label={tx("Remove", "Sil")} onClick={() => { setCols(cols.filter((x) => x !== c)); touch(); }}
                    className="grid h-6 w-6 place-items-center rounded-full text-muted hover:bg-hover hover:text-primary"><Icon name="close" size={12} /></button>
                </span>
              ))}
            </div>
            <form className="mt-2 flex gap-2" onSubmit={(e) => { e.preventDefault(); if (colOk && !cols.includes(newCol.trim())) { setCols([...cols, newCol.trim()]); setNewCol(""); touch(); } }}>
              <input value={newCol} onChange={(e) => setNewCol(e.target.value)} placeholder={tx("table.column", "cədvəl.sütun")} aria-label={tx("Sensitive column", "Həssas sütun")}
                className={cn(field, "min-w-0 flex-1 font-mono text-[13px]")} />
              <button type="submit" disabled={!colOk} className="inline-flex h-10 items-center rounded-xl border border-line px-3 text-accent-fg hover:bg-accent-subtle disabled:opacity-50"><Icon name="plus" size={15} /></button>
            </form>
            <div className="mt-3 space-y-1.5">
              {([[emails, setEmails, tx("Mask e-mail addresses", "E-poçt ünvanlarını gizlət")], [phones, setPhones, tx("Mask phone numbers", "Telefon nömrələrini gizlət")]] as const).map(([v, set, l]) => (
                <label key={l} className="flex cursor-pointer items-center gap-2 text-[14px] text-primary">
                  <input type="checkbox" checked={v} onChange={(e) => { set(e.target.checked); touch(); }} className="h-4 w-4 accent-[var(--color-accent-fill,#2563eb)]" />{l}
                </label>
              ))}
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
