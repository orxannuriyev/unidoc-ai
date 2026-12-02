"use client";

/**
 * How the numbers were calculated — exactly what the tools executed: metric, formula, period, comparison period,
 * filters, grouping, assumptions and source coverage. Compact by default, expandable.
 */
import { useState } from "react";
import { Icon } from "@/components/ui/Icon";
import { useTx } from "@/lib/i18n";
import { cn } from "@/lib/cn";
import type { Methodology } from "@/lib/api/types";

function day(s?: string | null) {
  return s ? String(s).slice(0, 10) : "";
}

/** exclusive period end shown as the last included day ("2026-11-01T00:00" -> "2026-10-31") */
function lastDay(s?: string | null) {
  if (!s) return "";
  const v = String(s);
  if (!/T00:00(:00)?$/.test(v)) return v.slice(0, 10);
  const d = new Date(v.slice(0, 10) + "T00:00:00Z");
  d.setUTCDate(d.getUTCDate() - 1);
  return d.toISOString().slice(0, 10);
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="grid gap-1 py-2 sm:grid-cols-[10rem_1fr] sm:gap-4">
      <dt className="text-[12.5px] font-semibold uppercase tracking-wide text-muted">{label}</dt>
      <dd className="min-w-0 text-[14px] leading-6 text-primary">{children}</dd>
    </div>
  );
}

export function MethodologyPanel({ items }: { items: Methodology[] }) {
  const tx = useTx();
  const [open, setOpen] = useState(false);
  const [showSql, setShowSql] = useState(false);
  const m0 = items?.[0];
  if (!m0) return null;
  const nFilters = items.reduce((n, m) => n + (m.filters?.length ?? 0), 0);

  return (
    <div className="mt-3 rounded-xl border border-line-subtle bg-sunken/50">
      <button type="button" onClick={() => setOpen((o) => !o)} aria-expanded={open}
        className="flex w-full flex-wrap items-center gap-x-3 gap-y-1.5 px-4 py-2.5 text-left">
        <Icon name="cog" size={15} className="text-accent-fg" />
        <span className="text-[13.5px] font-semibold text-primary">{tx("Methodology & filters", "Metodologiya və filtrlər")}</span>
        <span className="min-w-0 flex-1 truncate text-[13px] text-secondary">
          {m0.metric}
          {m0.period?.label ? ` · ${m0.period.label}` : ""}
          {m0.comparison?.label ? ` · ${tx("vs", "müqayisə")} ${m0.comparison.label}` : ""}
          {nFilters ? ` · ${nFilters} ${tx("filters", "filtr")}` : ""}
        </span>
        <Icon name="chevronDown" size={15} className={cn("text-muted transition-transform", open && "rotate-180")} />
      </button>
      {open && (
        <div className="nx-anim space-y-4 border-t border-line-subtle px-4 pb-4 pt-1">
          {items.map((m, i) => (
            <dl key={i} className={cn("divide-y divide-line-subtle", i > 0 && "border-t border-line pt-2")}>
              <Row label={tx("Metric", "Göstərici")}>
                {m.metric}{" "}
                <span className="rounded-md bg-accent-subtle px-1.5 py-0.5 text-[11.5px] font-semibold text-accent-fg">
                  {m.kind === "governed" ? tx("governed KPI", "təsdiqlənmiş KPI") : m.kind === "derived" ? tx("derived from the data", "datadan çıxarılıb") : tx("record query", "qeyd sorğusu")}
                </span>
              </Row>
              {m.formula && <Row label={tx("Calculation", "Hesablama")}><code className="break-words font-mono text-[12.5px]">{m.formula}</code>{m.basis ? <span className="text-secondary"> · {m.basis}</span> : null}</Row>}
              {m.period && (
                <Row label={tx("Period", "Dövr")}>
                  {m.period.label ?? ""} <span className="text-secondary">({day(m.period.start)} – {lastDay(m.period.end)}{m.period.timezone && m.period.timezone !== "UTC" ? `, ${m.period.timezone}` : ""})</span>
                </Row>
              )}
              {m.comparison && (
                <Row label={tx("Compared with", "Müqayisə dövrü")}>
                  {m.comparison.label ?? ""} <span className="text-secondary">({day(m.comparison.start)} – {lastDay(m.comparison.end)})</span>
                  {m.comparison.aligned_days ? <span className="block text-[13px] text-secondary">{tx(`like-for-like: first ${m.comparison.aligned_days} days of both periods`, `bərabər şərt: hər iki dövrün ilk ${m.comparison.aligned_days} günü`)}</span> : null}
                </Row>
              )}
              <Row label={tx("Filters", "Filtrlər")}>
                {m.filters?.length ? (
                  <ul className="flex flex-wrap gap-1.5">{m.filters.map((f, j) => <li key={j} className="rounded-md bg-surface px-2 py-0.5 font-mono text-[12px] text-primary ring-1 ring-line-subtle">{f}</li>)}</ul>
                ) : <span className="text-secondary">{tx("none — all records in the period", "yoxdur — dövrdəki bütün qeydlər")}</span>}
              </Row>
              {m.grouping?.length ? <Row label={tx("Grouping", "Qruplaşdırma")}>{m.grouping.join(", ")}</Row> : null}
              {m.assumptions?.length ? (
                <Row label={tx("Assumptions", "Fərziyyələr")}>
                  <ul className="list-disc space-y-0.5 pl-4 text-[13.5px]">{m.assumptions.map((a, j) => <li key={j}>{a}</li>)}</ul>
                </Row>
              ) : null}
              {m.coverage && (m.coverage.rows != null || m.coverage.data_extent) ? (
                <Row label={tx("Source coverage", "Mənbə əhatəsi")}>
                  {m.coverage.rows != null && <span>{m.coverage.rows.toLocaleString()} {tx("records", "qeyd")}</span>}
                  {m.coverage.rows_previous != null && <span className="text-secondary"> · {tx("comparison", "müqayisə")}: {m.coverage.rows_previous.toLocaleString()}</span>}
                  {m.coverage.missing_inputs ? <span className="text-secondary"> · {m.coverage.missing_inputs} {tx("without values, excluded", "dəyərsiz, çıxarılıb")}</span> : null}
                  {m.coverage.data_extent?.[1] ? <span className="text-secondary"> · {tx("data", "data")}: {day(m.coverage.data_extent[0])} – {day(m.coverage.data_extent[1])}</span> : null}
                  {m.table ? <span className="text-secondary"> · main.{m.table}</span> : null}
                </Row>
              ) : null}
              {m.sql?.length ? (
                <Row label="SQL">
                  <button type="button" onClick={() => setShowSql((x) => !x)} className="text-[13px] font-semibold text-accent-fg hover:underline">
                    {showSql ? tx("Hide", "Gizlət") : tx("Show the executed SQL (read-only)", "İcra olunan SQL-i göstər (yalnız oxuma)")}
                  </button>
                  {showSql && m.sql.map((q, j) => <pre key={j} className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-lg bg-surface p-2 font-mono text-[11.5px] text-secondary ring-1 ring-line-subtle">{q}</pre>)}
                </Row>
              ) : null}
            </dl>
          ))}
        </div>
      )}
    </div>
  );
}
