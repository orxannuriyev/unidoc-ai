"use client";

import Link from "next/link";
import { useState, type CSSProperties, type ReactNode } from "react";
import { useOverview } from "@/lib/api/hooks";
import { useEvidence } from "@/components/evidence/EvidenceContext";
import { useTimeWindow } from "@/components/shell/TimeWindow";
import { DataTable } from "@/components/ui/DataTable";
import { Readout, ReadoutStrip } from "@/components/ui/Readout";
import { EmptyState, QueryState } from "@/components/ui/States";
import { formatNumber, formatTs } from "@/lib/format";
import { useCountUp } from "@/lib/motion";
import { useT } from "@/lib/i18n";
import { cn } from "@/lib/cn";
import { Icon, IconTile, type IconName, type IconTone } from "@/components/ui/Icon";
import { NetworkBackdrop } from "@/components/search/SearchHome";
import { ProactiveFindings } from "./ProactiveFindings";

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
const TONE_TILE: Record<Tone, IconTone> = { good: "green", watch: "amber", bad: "red", neutral: "slate" };
const TONE_HEX: Record<Tone, string> = { good: "#22C55E", watch: "#F59E0B", bad: "#EF4444", neutral: "#94A3B8" };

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
  const downtimeH = d.kpis.downtime?.value != null ? d.kpis.downtime.value / 60 : null;
  const stats: { label: string; node: ReactNode; tone: Tone; icon: IconName }[] = [
    { label: t("home.kpi.oee"), icon: "activity", node: <CountNumber value={d.kpis.oee?.value != null ? d.kpis.oee.value * 100 : null} digits={1} suffix="%" />, tone: oeeTone(d.kpis.oee?.value) },
    { label: t("home.kpi.downtime"), icon: "pause", node: <CountNumber value={downtimeH} digits={0} />, tone: "watch" },
    { label: t("home.kpi.late"), icon: "receipt", node: <CountNumber value={d.late_orders?.count ?? d.late_orders?.items.length ?? 0} />, tone: (d.late_orders?.count ?? 0) > 0 ? "watch" : "good" },
    { label: t("home.kpi.lowstock"), icon: "warehouse", node: <CountNumber value={d.inventory_below_safety_stock?.items.length ?? 0} />, tone: (d.inventory_below_safety_stock?.items.length ?? 0) > 0 ? "bad" : "good" },
  ];
  return (
    <section className="nx-hero nx-anim relative mx-4 mt-5 overflow-hidden p-6 md:mx-6 md:p-8" aria-label={t("home.hello")}>
      <div className="nx-hero-glow" aria-hidden />
      <div className="nx-hero-net" aria-hidden><NetworkBackdrop /></div>
      <div className="relative max-w-2xl">
        <p className="inline-flex items-center gap-2 rounded-full border border-white/10 bg-white/5 px-3 py-1 text-[13px] font-semibold text-[#93C5FD]">
          <span className="nx-live-dot" aria-hidden /> {t("home.live")} · {d.as_of ? formatTs(d.as_of) : ""}
        </p>
        <h1 className="mt-4 text-[36px] font-semibold leading-[44px] tracking-[-0.03em] text-white">{t("home.hello")}</h1>
        <p className="mt-2 text-[16px] leading-7 text-[var(--nx-navy-text)]">{t("home.sub")}</p>
      </div>
      <div className="relative mt-8 grid grid-cols-2 gap-3 lg:grid-cols-4">
        {stats.map((s, i) => (
          <div key={s.label} className="nx-hero-stat nx-anim group p-4 transition-colors hover:bg-white/[0.08]" style={{ "--i": i + 1 } as CSSProperties}>
            <div className="flex items-center justify-between">
              <p className="text-[13.5px] text-[var(--nx-navy-text)]">{s.label}</p>
              <span className="flex size-8 items-center justify-center rounded-xl" style={{ background: `${TONE_HEX[s.tone]}26`, color: TONE_HEX[s.tone] }}>
                <Icon name={s.icon} size={16} strokeWidth={1.9} />
              </span>
            </div>
            <p className="mt-2 text-[34px] font-semibold leading-10 tracking-[-0.02em] text-white tnum">{s.node}</p>
            <span className="mt-3 block h-1 overflow-hidden rounded-full bg-white/10">
              <span className="nx-grow block h-full w-1/3 rounded-full" style={{ background: TONE_HEX[s.tone], "--i": i } as CSSProperties} />
            </span>
          </div>
        ))}
      </div>
    </section>
  );
}

function AttentionCard({ i, tone, icon, eyebrow, big, children, action }: { i: number; tone: Tone; icon: IconName; eyebrow: string; big: ReactNode; children: ReactNode; action?: ReactNode }) {
  return (
    <section className="nx-card nx-anim nx-lift group relative flex flex-col overflow-hidden p-5" style={{ "--i": i } as CSSProperties}>
      <span aria-hidden className="absolute inset-x-0 top-0 h-1 opacity-80" style={{ background: `linear-gradient(90deg, ${TONE_HEX[tone]}, transparent)` }} />
      <div className="flex items-center gap-3">
        <IconTile name={icon} tone={TONE_TILE[tone]} size={40} />
        <span className="text-[14px] font-semibold text-secondary">{eyebrow}</span>
      </div>
      <div className="mt-4 text-[30px] font-semibold leading-9 tracking-[-0.02em] text-primary tnum">{big}</div>
      <div className="mt-1.5 text-[14.5px] leading-6 text-secondary">{children}</div>
      {action && <div className="mt-auto pt-5">{action}</div>}
    </section>
  );
}

function ActionLink({ href, children }: { href: string; children: ReactNode }) {
  return (
    <Link href={href} className="group/a inline-flex w-full items-center justify-between gap-2 rounded-xl bg-accent-subtle px-4 py-2.5 text-[14px] font-semibold text-accent-fg transition-all hover:bg-accent-fill hover:text-accent-on hover:shadow-[0_8px_20px_rgba(37,99,235,0.3)]">
      <span className="inline-flex items-center gap-2"><Icon name="sparkle" size={15} />{children}</span>
      <Icon name="arrowRight" size={16} className="transition-transform group-hover/a:translate-x-1" />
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
    <div className="grid grid-cols-[6.5rem_1fr_2.75rem] items-center gap-2 text-[13px]">
      <span className="text-secondary">{label}</span>
      <span className="h-1.5 overflow-hidden rounded-full bg-sunken">
        <span className="nx-grow block h-full rounded-full bg-gradient-to-r from-[#3B82F6] to-[#6366F1]" style={{ width: `${Math.max(0, Math.min(1, value ?? 0)) * 100}%`, "--i": i } as CSSProperties} />
      </span>
      <span className="text-right font-semibold tnum text-primary">{pct(value, 0)}</span>
    </div>
  );
}

function SectionTitle({ title, sub, icon }: { title: string; sub?: string; icon: IconName }) {
  return (
    <div className="nx-anim mx-4 mt-11 flex items-start gap-3 md:mx-6">
      <IconTile name={icon} tone="blue" size={38} className="mt-0.5" />
      <div>
        <h2 className="text-[20px] font-semibold tracking-[-0.02em] text-primary">{title}</h2>
        {sub && <p className="mt-0.5 text-[14.5px] text-secondary">{sub}</p>}
      </div>
    </div>
  );
}

/** OEE as an animated ring. */
function Ring({ value, tone }: { value: number | null; tone: Tone }) {
  const v = useCountUp(value == null ? null : value * 100, 1100);
  const r = 26;
  const c = 2 * Math.PI * r;
  const p = Math.max(0, Math.min(100, v ?? 0)) / 100;
  return (
    <div className="relative size-[72px] shrink-0">
      <svg viewBox="0 0 64 64" className="size-full -rotate-90">
        <circle cx="32" cy="32" r={r} fill="none" stroke="var(--nx-bg-sunken)" strokeWidth="6" />
        <circle cx="32" cy="32" r={r} fill="none" stroke={TONE_HEX[tone]} strokeWidth="6" strokeLinecap="round" strokeDasharray={c} strokeDashoffset={c * (1 - p)} />
      </svg>
      <span className="absolute inset-0 flex items-center justify-center text-[15px] font-semibold text-primary tnum">{v == null ? "—" : `${formatNumber(v, { digits: 0 })}%`}</span>
    </div>
  );
}

/** Machines with the most stoppage as animated horizontal bars (all names readable). */
function LostTime({ items, askLink }: { items: { equipment_id: string; name?: string; line_id?: string; downtime_min: number }[]; askLink: (en: string, az: string) => string }) {
  const { t } = useT();
  const [all, setAll] = useState(false);
  const max = Math.max(...items.map((i) => i.downtime_min), 1);
  const shown = all ? items : items.slice(0, 6);
  return (
    <div className="nx-card nx-anim mx-4 mt-4 p-3 md:mx-6">
      <ul>
        {shown.map((it, i) => {
          const name = it.name ?? it.equipment_id;
          return (
            <li key={it.equipment_id}>
              <Link
                href={askLink(`Why did ${name} have so much downtime in this period?`, `${name} bu dövrdə niyə çox dayanıb?`)}
                className="group grid grid-cols-[2rem_minmax(9rem,15rem)_1fr_5.5rem] items-center gap-3 rounded-xl px-3 py-2.5 transition-colors hover:bg-hover"
              >
                <span className={cn("flex size-7 items-center justify-center rounded-lg text-[13px] font-semibold tnum", i === 0 ? "bg-[#FEE2E2] text-[#B91C1C]" : i < 3 ? "bg-[#FEF3C7] text-[#B45309]" : "bg-sunken text-secondary")}>{i + 1}</span>
                <span className="min-w-0">
                  <span className="block truncate text-[14.5px] font-semibold text-primary group-hover:text-accent-fg">{name}</span>
                  <span className="block text-[12.5px] text-muted">{it.line_id ?? it.equipment_id}</span>
                </span>
                <span className="h-2.5 overflow-hidden rounded-full bg-sunken">
                  <span
                    className="nx-grow block h-full rounded-full"
                    style={{ width: `${(it.downtime_min / max) * 100}%`, background: i === 0 ? "linear-gradient(90deg,#F97316,#EF4444)" : "linear-gradient(90deg,#3B82F6,#6366F1)", "--i": i } as CSSProperties}
                  />
                </span>
                <span className="text-right text-[14.5px] font-semibold text-primary tnum">
                  {formatNumber(it.downtime_min / 60, { digits: 1 })} <span className="text-[12.5px] font-normal text-muted">{t("home.hours")}</span>
                </span>
              </Link>
            </li>
          );
        })}
      </ul>
      {items.length > 6 && (
        <button type="button" onClick={() => setAll((a) => !a)} className="mx-3 mb-1 mt-1 inline-flex items-center gap-1 text-[14px] font-semibold text-accent-fg hover:underline">
          {all ? t("home.showLess") : t("home.showAll", { n: items.length })}
          <Icon name="chevronDown" size={15} className={cn("transition-transform", all && "rotate-180")} />
        </button>
      )}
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

  return (
    <>
      <Hero d={d} />

      <ProactiveFindings />

      <SectionTitle icon="alertCircle" title={t("home.attention")} sub={t("home.attention.sub")} />
      <div className="mx-4 mt-4 grid grid-cols-1 gap-4 md:mx-6 md:grid-cols-2 xl:grid-cols-4">
        <AttentionCard
          i={1}
          tone={biggest ? "bad" : "good"}
          icon="pause"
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
          icon="activity"
          eyebrow={t("home.card.oee")}
          big={pct(d.kpis.oee?.value)}
          action={worst ? <ActionLink href={askLink(`What drove the OEE losses of ${worst.line_id} in this period?`, `${worst.line_id} xəttində bu dövrdə OEE itkilərinə nə səbəb oldu?`)}>{t("home.whyNotHigher")}</ActionLink> : undefined}
        >
          {t("home.card.oee.text")} {worst ? t("home.card.oee.worst", { line: worst.name ?? worst.line_id, value: pct(worst.kpis.oee?.value) }) : null}
        </AttentionCard>
        <AttentionCard
          i={3}
          tone={late > 0 ? "watch" : "good"}
          icon="receipt"
          eyebrow={t("home.card.late")}
          big={formatNumber(late)}
          action={late > 0 ? <ActionLink href={askLink("Which customer orders were late in this period?", "Bu dövrdə hansı müştəri sifarişləri gecikib?")}>{t("home.whyLate")}</ActionLink> : undefined}
        >
          {t("home.card.late.text")}
        </AttentionCard>
        <AttentionCard
          i={4}
          tone={low.length ? "bad" : "good"}
          icon="warehouse"
          eyebrow={t("home.card.stock")}
          big={formatNumber(low.length)}
          action={low[0] ? <ActionLink href={askLink(`Why is ${low[0].product_id} stock below the minimum?`, `${low[0].product_name ?? low[0].product_id} ehtiyatı niyə azalıb?`)}>{t("home.atRisk")}</ActionLink> : undefined}
        >
          {low[0] ? t("home.card.stock.text", { product: low[0].product_name ?? low[0].product_id, onhand: formatNumber(low[0].on_hand_qty), min: formatNumber(low[0].safety_stock) }) : t("home.card.stock.none")}
        </AttentionCard>
      </div>

      {lines.length > 0 && (
        <>
          <SectionTitle icon="route" title={t("home.lines")} sub={t("home.lines.sub")} />
          <div className="mx-4 mt-4 grid grid-cols-1 gap-4 md:mx-6 md:grid-cols-2 xl:grid-cols-4">
            {lines.map((l, i) => (
              <Link
                key={l.line_id}
                href={askLink(`How did ${l.line_id} perform in this period and what caused its losses?`, `${l.line_id} xətti bu dövrdə necə işləyib və itkilərin səbəbi nə olub?`)}
                className="nx-card nx-anim nx-lift group block p-5"
                style={{ "--i": i + 1 } as CSSProperties}
              >
                <div className="flex items-center gap-4">
                  <Ring value={l.kpis.oee?.value ?? null} tone={oeeTone(l.kpis.oee?.value)} />
                  <div className="min-w-0">
                    {(i === 0 || i === lines.length - 1) && lines.length > 1 && (
                      <span className={cn("mb-1 inline-block rounded-full px-2 py-0.5 text-[11.5px] font-semibold", i === 0 ? "bg-[#FEF3C7] text-[#B45309]" : "bg-[#DCFCE7] text-[#15803D]")}>
                        {i === 0 ? t("home.weakest") : t("home.strongest")}
                      </span>
                    )}
                    <p className="line-clamp-2 text-[15px] font-semibold leading-5 text-primary group-hover:text-accent-fg">{l.name ?? l.line_id}</p>
                    <p className="text-[12.5px] text-muted">{l.line_id} · OEE</p>
                  </div>
                </div>
                <div className="mt-4 space-y-2">
                  <Bar i={i} label={t("home.bar.run")} value={l.kpis.availability?.value ?? null} />
                  <Bar i={i} label={t("home.bar.speed")} value={l.kpis.performance?.value ?? null} />
                  <Bar i={i} label={t("home.bar.quality")} value={l.kpis.quality_rate?.value ?? null} />
                </div>
                <div className="mt-4 flex items-center justify-between border-t border-line-subtle pt-3 text-[13px]">
                  <span className="inline-flex items-center gap-1.5 text-secondary"><Icon name="pause" size={14} />{t("home.downtime", { h: formatNumber((l.kpis.downtime?.value ?? 0) / 60, { digits: 1 }) })}</span>
                  <span className="inline-flex items-center gap-1 font-semibold text-accent-fg opacity-0 transition-opacity group-hover:opacity-100"><Icon name="sparkle" size={13} />{t("home.ask")}</span>
                </div>
              </Link>
            ))}
          </div>
        </>
      )}

      {(d.top_downtime_assets?.items ?? []).length > 0 && (
        <>
          <SectionTitle icon="clock" title={t("home.lost")} sub={t("home.lost.sub")} />
          <LostTime items={d.top_downtime_assets!.items} askLink={askLink} />
        </>
      )}

      <SectionTitle icon="table" title={t("home.details")} sub={t("home.details.sub")} />
      <Details icon="activity" title={t("home.d.kpis")}>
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
      <Details icon="pause" title={t("home.d.stops")} count={d.critical_events?.items.length ?? 0}>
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
      <Details icon="warehouse" title={t("home.d.stock")} count={low.length}>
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
      <Details icon="receipt" title={t("home.d.late")} count={late}>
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

function Details({ title, icon, count, children }: { title: string; icon: IconName; count?: number; children: ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <div className={cn("nx-card mx-4 mt-3 overflow-hidden md:mx-6", open && "shadow-[0_12px_32px_rgba(15,29,49,0.08)]")}>
      <button type="button" onClick={() => setOpen((o) => !o)} aria-expanded={open} className="flex w-full items-center gap-3 px-5 py-3.5 text-left transition-colors hover:bg-hover">
        <IconTile name={icon} tone="slate" size={34} />
        <span className="flex-1 text-[15px] font-semibold text-primary">{title}</span>
        {count !== undefined && <span className="rounded-full bg-sunken px-2.5 py-0.5 text-[13px] font-semibold text-secondary tnum">{count}</span>}
        <Icon name="chevronDown" size={18} className={cn("text-muted transition-transform duration-300", open && "rotate-180")} />
      </button>
      <div className={cn("grid transition-[grid-template-rows] duration-300 ease-out", open ? "grid-rows-[1fr]" : "grid-rows-[0fr]")}>
        <div className="min-h-0 overflow-hidden">
          <div className="border-t border-line-subtle">{children}</div>
        </div>
      </div>
    </div>
  );
}
