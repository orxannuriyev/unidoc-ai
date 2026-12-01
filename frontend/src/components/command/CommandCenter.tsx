"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useMemo, useState, type CSSProperties, type ReactNode } from "react";
import { useOverview } from "@/lib/api/hooks";
import { useEvidence } from "@/components/evidence/EvidenceContext";
import { useTimeWindow } from "@/components/shell/TimeWindow";
import { ChartFrame } from "@/components/charts/ChartFrame";
import { DataTable } from "@/components/ui/DataTable";
import { Readout, ReadoutStrip } from "@/components/ui/Readout";
import { EmptyState, QueryState } from "@/components/ui/States";
import type { ChartSpec } from "@/lib/api/types";
import { formatNumber, formatTs } from "@/lib/format";
import { useCountUp } from "@/lib/motion";
import { useT } from "@/lib/i18n";
import { cn } from "@/lib/cn";

type Kpi = { metric?: string; label?: string; value?: number | null; unit?: string; formula?: string; components?: Record<string, unknown>; missing_inputs?: string[]; undefined_reason?: string | null };
type Locator = { record_id?: string };
type Ov = {
  as_of?: string;
  kpis: Record<string, Kpi>;
  lines?: { line_id: string; site_id?: string; name?: string; kpis: Record<string, Kpi> }[];
  top_downtime_assets?: { items: { equipment_id: string; name?: string; line_id?: string; downtime_min: number }[] };
  critical_events?: { items: { kind: string; id: string; equipment_id?: string; equipment_name?: string; line_id?: string; ts: string; detail?: string; label?: string; duration_min?: number; locator?: Locator }[] };
  inventory_below_safety_stock?: { items: { product_id: string; product_name?: string; warehouse?: string; snapshot_date?: string; on_hand_qty: number; safety_stock: number; shortfall: number; locator?: Locator }[] };
  late_orders?: { items: { order_id: string; customer_name?: string; product_id?: string; qty?: number; due_date?: string; days_late?: number; locator?: Locator }[]; count?: number };
};

const SHORT: Record<string, string> = { oee: "OEE", availability: "Availability", performance: "Performance", quality_rate: "Quality", downtime: "Downtime", mtbf: "MTBF", mttr: "MTTR", defect_rate: "Defect rate", throughput: "Throughput", order_fulfillment: "On-time delivery" };
const pctKey = (k: string) => ["oee", "availability", "performance", "quality_rate", "defect_rate", "order_fulfillment"].includes(k);
const pct = (v: number | null | undefined, d = 1) => (v == null ? "—" : `${formatNumber(v * 100, { digits: d })}%`);
type Tone = "good" | "watch" | "bad" | "neutral";
// Reference points, not company targets: ~85% OEE is often cited as world class.
const oeeTone = (v: number | null | undefined): Tone => (v == null ? "neutral" : v >= 0.85 ? "good" : v >= 0.65 ? "watch" : "bad");

function useAskLink() {
  const { lang } = useT();
  return (en: string, az: string) => `/copilot?q=${encodeURIComponent(lang === "az" ? az : en)}&run=1`;
}

function CountNumber({ value, digits = 0, suffix = "" }: { value: number | null; digits?: number; suffix?: string }) {
  const v = useCountUp(value);
  return <>{v == null ? "—" : `${formatNumber(v, { digits })}${suffix}`}</>;
}

export function CommandCenter() {
  const { startIso, endIso } = useTimeWindow();
  const q = useOverview({ start: startIso ?? undefined, end: endIso ?? undefined });
  return (
    <div className="flex min-h-0 flex-col pb-8">
      <QueryState query={q} loadingRows={8}>
        {(raw) => <Body d={raw as unknown as Ov} />}
      </QueryState>
    </div>
  );
}

function Hero({ d }: { d: Ov }) {
  const { t } = useT();
  const router = useRouter();
  const [q, setQ] = useState("");
  const downtimeH = d.kpis.downtime?.value != null ? d.kpis.downtime.value / 60 : null;
  const stats: { label: string; node: ReactNode; tone: Tone }[] = [
    { label: t("home.kpi.oee"), node: <CountNumber value={d.kpis.oee?.value != null ? d.kpis.oee.value * 100 : null} digits={1} suffix="%" />, tone: oeeTone(d.kpis.oee?.value) },
    { label: t("home.kpi.downtime"), node: <CountNumber value={downtimeH} digits={0} />, tone: "watch" },
    { label: t("home.kpi.late"), node: <CountNumber value={d.late_orders?.count ?? d.late_orders?.items.length ?? 0} />, tone: (d.late_orders?.count ?? 0) > 0 ? "watch" : "good" },
    { label: t("home.kpi.lowstock"), node: <CountNumber value={d.inventory_below_safety_stock?.items.length ?? 0} />, tone: (d.inventory_below_safety_stock?.items.length ?? 0) > 0 ? "bad" : "good" },
  ];
  return (
    <section className="nx-hero nx-anim mx-4 mt-5 p-6 md:mx-6 md:p-8" aria-label={t("home.hello")}>
      <div className="nx-hero-glow" aria-hidden />
      <div className="relative flex flex-wrap items-start justify-between gap-6">
        <div className="max-w-2xl">
          <p className="inline-flex items-center gap-2 text-meta font-semibold text-[var(--nx-teal-bright)]">
            <span className="nx-live-dot" aria-hidden /> {t("home.live")} · {d.as_of ? formatTs(d.as_of) : ""}
          </p>
          <h1 className="mt-2 text-[34px] font-semibold leading-[42px] tracking-tight text-white">{t("home.hello")}</h1>
          <p className="mt-2 text-body-long text-[var(--nx-navy-text)]">{t("home.sub")}</p>
          <form
            className="mt-5 flex max-w-xl gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              if (q.trim()) router.push(`/copilot?q=${encodeURIComponent(q.trim())}&run=1`);
            }}
          >
            <input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder={t("ask.placeholder")}
              aria-label={t("ask.title")}
              className="h-11 min-w-0 flex-1 rounded-xl border border-[var(--nx-navy-line)] bg-white/10 px-4 text-body text-white placeholder:text-[var(--nx-navy-muted)] focus:bg-white/15 focus:outline-none"
            />
            <button type="submit" className="h-11 rounded-xl bg-[var(--nx-teal)] px-5 text-label font-semibold text-white transition hover:bg-[var(--nx-teal-bright)] hover:text-[var(--nx-navy-900)]">
              {t("ask.button")} →
            </button>
          </form>
        </div>
      </div>
      <div className="relative mt-7 grid grid-cols-2 gap-3 lg:grid-cols-4">
        {stats.map((s, i) => (
          <div key={s.label} className={cn("nx-hero-stat nx-anim p-4", `nx-tone-${s.tone}`)} style={{ "--i": i + 1 } as CSSProperties}>
            <p className="text-meta text-[var(--nx-navy-text)]">{s.label}</p>
            <p className="mt-1 text-[32px] font-semibold leading-10 text-white tnum">{s.node}</p>
            <span className="mt-2 block h-1 w-12 rounded-full" style={{ background: "var(--tone)" }} />
          </div>
        ))}
      </div>
    </section>
  );
}

function AttentionCard({ i, tone, eyebrow, big, children, action }: { i: number; tone: Tone; eyebrow: string; big: ReactNode; children: ReactNode; action?: ReactNode }) {
  return (
    <section className={cn("nx-card nx-anim nx-lift nx-tone-bar flex flex-col gap-2 p-5 pl-6", `nx-tone-${tone}`)} style={{ "--i": i } as CSSProperties}>
      <span className="nx-tone-chip self-start">{eyebrow}</span>
      <div className="mt-1 text-[26px] font-semibold leading-8 text-primary tnum">{big}</div>
      <div className="text-body text-secondary">{children}</div>
      {action && <div className="mt-auto pt-3">{action}</div>}
    </section>
  );
}

function ActionLink({ href, children }: { href: string; children: ReactNode }) {
  return (
    <Link href={href} className="group inline-flex items-center gap-1.5 rounded-lg bg-accent-fill px-3.5 py-2 text-label font-semibold text-accent-on transition hover:bg-accent-hover">
      {children} <span className="transition-transform group-hover:translate-x-0.5">→</span>
    </Link>
  );
}

function RecordLink({ locator, children }: { locator?: Locator; children: ReactNode }) {
  const ev = useEvidence();
  if (!locator?.record_id) return <>{children}</>;
  return (
    <button className="font-mono text-locator text-accent-fg underline decoration-dotted" onClick={(e) => { e.stopPropagation(); ev.openRecords([locator.record_id!]); }}>
      {children}
    </button>
  );
}

function Bar({ label, value, i }: { label: string; value: number | null; i: number }) {
  return (
    <div className="grid grid-cols-[6.5rem_1fr_3rem] items-center gap-2 text-meta">
      <span className="text-secondary">{label}</span>
      <span className="h-2 overflow-hidden rounded-full bg-sunken">
        <span className="nx-grow block h-full rounded-full bg-accent-fill" style={{ width: `${Math.max(0, Math.min(1, value ?? 0)) * 100}%`, "--i": i } as CSSProperties} />
      </span>
      <span className="text-right tnum text-primary">{pct(value, 0)}</span>
    </div>
  );
}

function SectionTitle({ title, sub }: { title: string; sub?: string }) {
  return (
    <div className="mx-4 mt-9 md:mx-6">
      <h2 className="text-title-section text-primary">{title}</h2>
      {sub && <p className="mt-1 text-body text-secondary">{sub}</p>}
    </div>
  );
}

function Body({ d }: { d: Ov }) {
  const { t } = useT();
  const askLink = useAskLink();
  const biggest = d.critical_events?.items?.slice().sort((a, b) => (b.duration_min ?? 0) - (a.duration_min ?? 0))[0];
  const late = d.late_orders?.count ?? d.late_orders?.items.length ?? 0;
  const low = d.inventory_below_safety_stock?.items ?? [];
  const lines = (d.lines ?? []).filter((l) => l.kpis.oee?.value != null).sort((a, b) => a.kpis.oee!.value! - b.kpis.oee!.value!);
  const worst = lines[0];
  const machine = biggest ? biggest.equipment_name ?? biggest.equipment_id ?? "" : "";
  const day = biggest?.ts.slice(0, 10) ?? "";

  const downtimeSpec = useMemo<ChartSpec | null>(() => {
    const items = d.top_downtime_assets?.items ?? [];
    if (!items.length) return null;
    return { type: "bar", title: "", x: "asset", y: ["downtime_min"], unit: "min", data: items.map((i) => ({ asset: i.name ?? i.equipment_id, downtime_min: i.downtime_min })), evidence_ids: [], annotations: [], point_evidence: {} } as unknown as ChartSpec;
  }, [d.top_downtime_assets]);

  return (
    <>
      <Hero d={d} />

      <SectionTitle title={t("home.attention")} sub={t("home.attention.sub")} />
      <div className="mx-4 mt-4 grid grid-cols-1 gap-4 md:mx-6 md:grid-cols-2 xl:grid-cols-4">
        <AttentionCard
          i={1}
          tone={biggest ? "bad" : "good"}
          eyebrow={t("home.card.stop")}
          big={biggest ? `${formatNumber((biggest.duration_min ?? 0) / 60, { digits: 1 })} h` : "—"}
          action={biggest ? <ActionLink href={askLink(`Why did ${machine} stop on ${day} and what was the business impact?`, `${machine} ${day} tarixində niyə dayandı və biznesə təsiri nə oldu?`)}>{t("home.why")}</ActionLink> : undefined}
        >
          {biggest
            ? t("home.card.stop.text", { machine, when: formatTs(biggest.ts), line: biggest.line_id ? t("home.card.stop.line", { line: biggest.line_id }) : "", reason: biggest.detail ?? biggest.label ?? "" })
            : t("home.card.stop.none")}
        </AttentionCard>
        <AttentionCard
          i={2}
          tone={oeeTone(d.kpis.oee?.value)}
          eyebrow={t("home.card.oee")}
          big={pct(d.kpis.oee?.value)}
          action={worst ? <ActionLink href={askLink(`What drove the OEE losses of ${worst.line_id} in this period?`, `${worst.line_id} xəttində bu dövrdə OEE itkilərinə nə səbəb oldu?`)}>{t("home.whyNotHigher")}</ActionLink> : undefined}
        >
          {t("home.card.oee.text")} {worst ? t("home.card.oee.worst", { line: worst.name ?? worst.line_id, value: pct(worst.kpis.oee?.value) }) : null}
        </AttentionCard>
        <AttentionCard
          i={3}
          tone={late > 0 ? "watch" : "good"}
          eyebrow={t("home.card.late")}
          big={formatNumber(late)}
          action={late > 0 ? <ActionLink href={askLink("Which customer orders are late this period and why?", "Bu dövrdə hansı müştəri sifarişləri gecikib və niyə?")}>{t("home.whyLate")}</ActionLink> : undefined}
        >
          {t("home.card.late.text")}
        </AttentionCard>
        <AttentionCard
          i={4}
          tone={low.length ? "bad" : "good"}
          eyebrow={t("home.card.stock")}
          big={formatNumber(low.length)}
          action={low[0] ? <ActionLink href={askLink(`Which customer orders are at risk because ${low[0].product_id} is below safety stock?`, `${low[0].product_id} təhlükəsizlik ehtiyatından aşağı olduğuna görə hansı sifarişlər risk altındadır?`)}>{t("home.atRisk")}</ActionLink> : undefined}
        >
          {low[0] ? t("home.card.stock.text", { product: low[0].product_name ?? low[0].product_id, onhand: formatNumber(low[0].on_hand_qty), min: formatNumber(low[0].safety_stock) }) : t("home.card.stock.none")}
        </AttentionCard>
      </div>

      {lines.length > 0 && (
        <>
          <SectionTitle title={t("home.lines")} sub={t("home.lines.sub")} />
          <div className="mx-4 mt-4 grid grid-cols-1 gap-4 md:mx-6 md:grid-cols-2 xl:grid-cols-4">
            {lines.map((l, i) => (
              <Link
                key={l.line_id}
                href={askLink(`How did ${l.line_id} perform in this period and what caused its losses?`, `${l.line_id} xətti bu dövrdə necə işləyib və itkilərin səbəbi nə olub?`)}
                className={cn("nx-card nx-anim nx-lift nx-tone-bar block p-5 pl-6", `nx-tone-${oeeTone(l.kpis.oee?.value)}`)}
                style={{ "--i": i + 1 } as CSSProperties}
              >
                <p className="text-label font-semibold text-primary">{l.name ?? l.line_id}</p>
                <p className="text-meta text-muted">{l.line_id}</p>
                <p className="mt-3 text-[30px] font-semibold leading-9 text-primary tnum">
                  <CountNumber value={l.kpis.oee?.value != null ? l.kpis.oee.value * 100 : null} digits={1} suffix="%" /> <span className="text-meta font-normal text-muted">OEE</span>
                </p>
                <div className="mt-3 space-y-2">
                  <Bar i={i} label={t("home.bar.run")} value={l.kpis.availability?.value ?? null} />
                  <Bar i={i} label={t("home.bar.speed")} value={l.kpis.performance?.value ?? null} />
                  <Bar i={i} label={t("home.bar.quality")} value={l.kpis.quality_rate?.value ?? null} />
                </div>
                <p className="mt-3 text-meta text-secondary">{t("home.downtime", { h: formatNumber((l.kpis.downtime?.value ?? 0) / 60, { digits: 1 }) })}</p>
              </Link>
            ))}
          </div>
        </>
      )}

      {downtimeSpec && (
        <>
          <SectionTitle title={t("home.lost")} sub={t("home.lost.sub")} />
          <div className="nx-card nx-anim mx-4 mt-4 p-4 md:mx-6">
            <ChartFrame spec={downtimeSpec} height={300} bare />
          </div>
        </>
      )}

      <SectionTitle title={t("home.details")} sub={t("home.details.sub")} />
      <Details title={t("home.d.kpis")}>
        <ReadoutStrip label="KPIs">
          {Object.keys(SHORT).filter((k) => d.kpis[k]).map((k) => {
            const kpi = d.kpis[k]!;
            const v = kpi.value == null ? null : pctKey(k) && (kpi.unit === "ratio" || kpi.value <= 1) ? kpi.value * 100 : kpi.value;
            const unit = kpi.value == null ? kpi.unit : pctKey(k) ? "%" : kpi.unit === "ratio" ? null : kpi.unit;
            return (
              <Readout key={k} label={SHORT[k] ?? k} value={v} unit={unit} digits={pctKey(k) ? 1 : 0} formula={kpi.formula} inputs={kpi.components}
                missingInputs={kpi.missing_inputs?.length ? kpi.missing_inputs : kpi.value == null && kpi.undefined_reason ? [kpi.undefined_reason] : null} />
            );
          })}
        </ReadoutStrip>
      </Details>
      <Details title={`${t("home.d.stops")} (${d.critical_events?.items.length ?? 0})`}>
        <DataTable
          caption="Stops" hideCaption rows={d.critical_events?.items ?? []} rowKey={(r) => r.id} pageSize={8}
          empty={<EmptyState title="—" />}
          columns={[
            { key: "ts", header: "Start", cell: (r) => formatTs(r.ts), width: "10rem" },
            { key: "equipment_name", header: "Machine", cell: (r) => r.equipment_name ?? r.equipment_id },
            { key: "line_id", header: "Line", mono: true },
            { key: "duration_min", header: "Min", numeric: true, cell: (r) => formatNumber(r.duration_min ?? null) },
            { key: "detail", header: "Reason", cell: (r) => <span className="line-clamp-1" title={r.detail}>{r.detail ?? r.label}</span> },
            { key: "src", header: "Source", cell: (r) => <RecordLink locator={r.locator}>{r.id}</RecordLink> },
          ]}
        />
      </Details>
      <Details title={`${t("home.d.stock")} (${low.length})`}>
        <DataTable
          caption="Low stock" hideCaption rows={low} rowKey={(r) => `${r.product_id}-${r.warehouse}`} pageSize={8} empty={<EmptyState title="—" />}
          columns={[
            { key: "product_name", header: "Product", cell: (r) => r.product_name ?? r.product_id },
            { key: "warehouse", header: "Warehouse", mono: true },
            { key: "on_hand_qty", header: "In stock", numeric: true, cell: (r) => formatNumber(r.on_hand_qty) },
            { key: "safety_stock", header: "Minimum", numeric: true, cell: (r) => formatNumber(r.safety_stock) },
            { key: "src", header: "Source", cell: (r) => <RecordLink locator={r.locator}>{r.snapshot_date ?? "record"}</RecordLink> },
          ]}
        />
      </Details>
      <Details title={`${t("home.d.late")} (${late})`}>
        <DataTable
          caption="Late orders" hideCaption rows={d.late_orders?.items ?? []} rowKey={(r) => r.order_id} pageSize={8} empty={<EmptyState title="—" />}
          columns={[
            { key: "order_id", header: "Order", cell: (r) => <RecordLink locator={r.locator}>{r.order_id}</RecordLink> },
            { key: "customer_name", header: "Customer" },
            { key: "product_id", header: "Product", mono: true },
            { key: "qty", header: "Qty", numeric: true, cell: (r) => formatNumber(r.qty ?? null) },
            { key: "due_date", header: "Due" },
            { key: "days_late", header: "Days late", numeric: true },
          ]}
        />
      </Details>
    </>
  );
}

function Details({ title, children }: { title: string; children: ReactNode }) {
  return (
    <details className="nx-card mx-4 mt-3 overflow-hidden md:mx-6">
      <summary className="cursor-pointer px-5 py-3.5 text-label font-semibold text-primary hover:bg-hover">{title}</summary>
      <div className="border-t border-line-subtle">{children}</div>
    </details>
  );
}
