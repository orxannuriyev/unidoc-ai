"use client";

/**
 * Adaptive answer visuals. The backend chooses which presentation fits the question and the shape of the
 * analytical results (`Answer.visuals`, at most one "primary"); this file only renders them. Every number and
 * row comes from the answer itself (charts / timeline / impact chain / evidence), and every element opens its
 * source record or evidence item on click.
 */
import "@xyflow/react/dist/style.css";
import { useMemo, useState, type CSSProperties } from "react";
import { Background, Handle, MarkerType, Position, ReactFlow, type Edge, type Node, type NodeProps } from "@xyflow/react";
import type { Answer, EvidenceRef, ImpactStep, TimelineEvent, Visual } from "@/lib/api/types";
import { ChartFrame } from "@/components/charts/ChartFrame";
import { useEvidence } from "@/components/evidence/EvidenceContext";
import { Icon, IconTile, type IconName, type IconTone } from "@/components/ui/Icon";
import { formatCell, formatNumber, formatTs } from "@/lib/format";
import { useTx } from "@/lib/i18n";
import { cn } from "@/lib/cn";

type Tx = (en: string, az: string) => string;

const KIND_META: Record<Visual["kind"], { icon: IconName; tone: IconTone; en: string; az: string }> = {
  timeline: { icon: "clock", tone: "amber", en: "Timeline of events", az: "Hadisələrin zaman xətti" },
  impact_chain: { icon: "link", tone: "violet", en: "Impact chain", az: "Təsir zənciri" },
  line: { icon: "trendUp", tone: "blue", en: "Trend over time", az: "Zamana görə dəyişmə" },
  bar: { icon: "activity", tone: "blue", en: "Comparison", az: "Müqayisə" },
  waterfall: { icon: "layers", tone: "indigo", en: "Loss breakdown", az: "İtkinin bölgüsü" },
  gantt: { icon: "clock", tone: "cyan", en: "Events on a time axis", az: "Hadisələr zaman oxunda" },
  graph: { icon: "graph", tone: "indigo", en: "Connections", az: "Əlaqələr" },
  table: { icon: "table", tone: "green", en: "Records", az: "Qeydlər" },
};

function reasonText(v: Visual, answer: Answer, tx: Tx): string {
  const n =
    v.kind === "timeline" ? answer.timeline.length
    : v.kind === "impact_chain" ? answer.impact_chain.length
    : v.kind === "graph" ? ((v.data.nodes as unknown[]) ?? []).length
    : v.kind === "table" ? ((v.data.rows as unknown[]) ?? []).length
    : v.chart_index != null ? answer.charts[v.chart_index]?.data.length ?? 0 : 0;
  switch (v.kind) {
    case "timeline": return tx(`${n} dated events in order`, `${n} hadisə zaman ardıcıllığı ilə`);
    case "impact_chain": return tx("From the machine to production, stock, orders, customers and money", "Avadanlıqdan istehsala, anbara, sifarişlərə, müştərilərə və pula qədər");
    case "line": return tx(`${n} periods`, `${n} dövr`);
    case "bar": return tx(`${n} items compared`, `${n} element müqayisə olunur`);
    case "waterfall": return tx("How the loss adds up, step by step", "İtki addım-addım necə yaranır");
    case "gantt": return tx(`${n} events`, `${n} hadisə`);
    case "graph": return tx(`${n} connected objects`, `${n} əlaqəli obyekt`);
    case "table": return tx(`${n} source records — click a row to open it`, `${n} mənbə qeydi — açmaq üçün sətrə klikləyin`);
  }
}

function useOpenIds(answer: Answer) {
  const ev = useEvidence();
  const byId = useMemo(() => new Map(answer.evidence.map((e) => [e.id, e] as const)), [answer.evidence]);
  return (ids: string[] | undefined) => {
    const ref = (ids ?? []).map((i) => byId.get(i)).find(Boolean) as EvidenceRef | undefined;
    if (ref) ev.openRef(ref, answer.evidence, answer.answer_id ?? null);
  };
}

/* ------------------------------------------------------------------ timeline */

const EVENT_ICON: Record<string, IconName> = {
  downtime: "pause", failure: "alertCircle", work_order: "wrench", anomaly: "activity", sensor_exceedance: "sensor",
  document: "fileText", order: "receipt", production: "layers", quality: "flask", inventory: "warehouse",
};
const SEV_COLOR: Record<string, string> = { critical: "#DC2626", high: "#EA580C", medium: "#D97706", low: "#64748B" };

function VisualTimeline({ answer }: { answer: Answer }) {
  const tx = useTx();
  const open = useOpenIds(answer);
  const [all, setAll] = useState(false);
  const events = useMemo(() => [...answer.timeline].sort((a, b) => a.ts.localeCompare(b.ts)), [answer.timeline]);
  const shown = all ? events : events.slice(0, 8);
  return (
    <div>
      <ol className="relative ml-3 border-l-2 border-dashed border-line pl-6">
        {shown.map((e: TimelineEvent, i) => {
          const color = SEV_COLOR[e.severity ?? ""] ?? (e.status === "verified" ? "#2563EB" : "#94A3B8");
          return (
            <li key={e.id} className="nx-anim relative pb-4 last:pb-0" style={{ "--i": i } as CSSProperties}>
              <span className="absolute -left-[38px] top-0.5 flex size-[26px] items-center justify-center rounded-full border-2 bg-surface" style={{ borderColor: color, color }}>
                <Icon name={EVENT_ICON[e.kind] ?? "clock"} size={13} strokeWidth={2} />
              </span>
              <button
                type="button"
                onClick={() => open(e.evidence_ids)}
                disabled={!e.evidence_ids.length}
                className="group w-full rounded-xl px-3 py-2 text-left transition-colors hover:bg-hover disabled:cursor-default"
              >
                <span className="flex flex-wrap items-center gap-2 text-[12.5px] text-muted">
                  <span className="font-semibold text-secondary tnum">{formatTs(e.ts)}</span>
                  {e.end_ts && <span className="tnum">→ {formatTs(e.end_ts)}</span>}
                  <span className="rounded-full bg-sunken px-2 py-px">{e.kind.replace(/_/g, " ")}</span>
                  {e.status !== "verified" && <span className="rounded-full bg-[#FEF3C7] px-2 py-px text-[#B45309]">{tx("inferred", "ehtimal")}</span>}
                </span>
                <span className="mt-0.5 block text-[14.5px] leading-6 text-primary group-hover:text-accent-fg">{e.label}</span>
              </button>
            </li>
          );
        })}
      </ol>
      {events.length > 8 && (
        <button type="button" onClick={() => setAll((a) => !a)} className="ml-9 mt-1 text-[13.5px] font-semibold text-accent-fg hover:underline">
          {all ? tx("Show less", "Az göstər") : tx(`Show all ${events.length}`, `Hamısını göstər (${events.length})`)}
        </button>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ impact chain */

const STAGE: Record<string, { en: string; az: string; icon: IconName }> = {
  equipment: { en: "Machine stopped", az: "Avadanlıq dayandı", icon: "cog" },
  line: { en: "Line could not run", az: "Xətt işləmədi", icon: "route" },
  run: { en: "Production lost", az: "İtirilən istehsal", icon: "layers" },
  production: { en: "Production lost", az: "İtirilən istehsal", icon: "layers" },
  product: { en: "Product affected", az: "Təsirlənən məhsul", icon: "bottle" },
  inventory: { en: "Stock", az: "Anbar", icon: "warehouse" },
  order: { en: "Customer orders", az: "Müştəri sifarişləri", icon: "receipt" },
  customer: { en: "Customers", az: "Müştərilər", icon: "users" },
};
const FINANCE: Record<string, [string, string]> = {
  downtime_cost: ["Downtime cost", "Dayanma xərci"],
  lost_contribution_margin: ["Lost margin", "İtirilmiş marja"],
  revenue_at_risk_delayed_orders: ["Revenue at risk (late orders)", "Risk altında gəlir (gecikən sifarişlər)"],
  revenue_at_risk_upcoming_orders: ["Revenue at risk (upcoming orders)", "Risk altında gəlir (gələcək sifarişlər)"],
  penalty_exposure: ["Possible penalties", "Mümkün cərimələr"],
};

function qty(s: ImpactStep, lang: Tx): string {
  if (s.quantity == null) return "?";
  const u = (s.unit ?? "").trim();
  const n = formatNumber(s.quantity, { digits: Math.abs(s.quantity) >= 100 ? 0 : 1 });
  const map: Record<string, [string, string]> = {
    min: ["min", "dəq"], units: ["units", "ədəd"], "good units": ["good units", "keyfiyyətli ədəd"], "units on hand": ["in stock", "anbarda"],
    "orders late": ["orders late", "sifariş gecikib"], "orders at risk": ["orders at risk", "sifariş risk altında"], customers: ["customers", "müştəri"],
  };
  return `${n} ${map[u] ? lang(map[u][0], map[u][1]) : u}`;
}

function ImpactFlow({ answer }: { answer: Answer }) {
  const tx = useTx();
  const open = useOpenIds(answer);
  const steps = answer.impact_chain;
  const flow = steps.filter((s) => s.stage !== "finance" && s.unit !== "entities");
  const money = steps.filter((s) => s.stage === "finance");
  const reach = steps.filter((s) => s.unit === "entities" && s.quantity != null);
  const node = (s: ImpactStep, i: number) => {
    const m = STAGE[s.stage] ?? { en: s.stage, az: s.stage, icon: "link" as IconName };
    return (
      <button
        key={s.id}
        type="button"
        onClick={() => open(s.evidence_ids)}
        className={cn(
          "nx-anim group relative w-[11.5rem] shrink-0 rounded-2xl border-2 bg-surface p-3 text-left transition-all hover:-translate-y-0.5 hover:shadow-[0_10px_24px_rgba(15,29,49,0.1)]",
          s.realized ? "border-[#BFDBFE]" : "border-dashed border-[#FCD34D]",
        )}
        style={{ "--i": i } as CSSProperties}
        title={s.basis ?? undefined}
      >
        <span className="flex items-center gap-2">
          <IconTile name={m.icon} tone={s.realized ? "blue" : "amber"} size={28} />
          <span className="text-[12.5px] font-semibold leading-4 text-secondary">{tx(m.en, m.az)}</span>
        </span>
        <span className="mt-2 block text-[17px] font-semibold leading-6 text-primary tnum">{qty(s, tx)}</span>
        {s.entity_id && <span className="block truncate text-[12px] text-muted">{s.entity_id.replace(/^[A-Za-z]+:/, "")}</span>}
        {!s.realized && <span className="mt-1 inline-block rounded-full bg-[#FEF3C7] px-2 py-px text-[11px] font-semibold text-[#B45309]">{tx("possible", "mümkün")}</span>}
      </button>
    );
  };
  return (
    <div className="space-y-5">
      {flow.length > 0 && (
        <div className="-mx-1 flex items-stretch gap-0 overflow-x-auto px-1 pb-2">
          {flow.map((s, i) => (
            <div key={s.id} className="flex items-center">
              {i > 0 && (
                <span aria-hidden className="relative mx-1 h-0.5 w-8 shrink-0 overflow-hidden rounded bg-line">
                  <span className="nx-flow-dot absolute inset-y-0 w-3 rounded bg-[#3B82F6]" style={{ animationDelay: `${i * 180}ms` }} />
                </span>
              )}
              {node(s, i)}
            </div>
          ))}
        </div>
      )}
      {money.length > 0 && (
        <div>
          <p className="mb-2 flex items-center gap-2 text-[13px] font-semibold text-secondary">
            <Icon name="coins" size={15} /> {tx("Money (each estimate separately — they are not added up)", "Pul ifadəsində (hər qiymətləndirmə ayrıca — toplanmır)")}
          </p>
          <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 lg:grid-cols-3">
            {money.map((s, i) => {
              const lab = FINANCE[s.entity_id ?? ""] ?? [String(s.entity_id ?? "cost"), String(s.entity_id ?? "xərc")];
              return (
                <button
                  key={s.id}
                  type="button"
                  onClick={() => open(s.evidence_ids)}
                  title={s.basis ?? undefined}
                  className={cn("nx-anim rounded-2xl border bg-surface px-4 py-3 text-left transition-all hover:-translate-y-0.5 hover:shadow-[0_8px_20px_rgba(15,29,49,0.08)]", s.realized ? "border-line-subtle" : "border-dashed border-[#FCD34D]")}
                  style={{ "--i": i + flow.length } as CSSProperties}
                >
                  <span className="block text-[12.5px] text-secondary">{tx(lab[0], lab[1])}</span>
                  <span className="mt-0.5 block text-[19px] font-semibold text-primary tnum">{formatNumber(s.quantity ?? null, { digits: 0 })} <span className="text-[13px] font-normal text-muted">{s.unit}</span></span>
                  <span className={cn("mt-1 inline-block rounded-full px-2 py-px text-[11px] font-semibold", s.realized ? "bg-[#FEE2E2] text-[#B91C1C]" : "bg-[#FEF3C7] text-[#B45309]")}>
                    {s.realized ? tx("already lost", "artıq itirilib") : tx("at risk", "risk altında")}
                  </span>
                </button>
              );
            })}
          </div>
        </div>
      )}
      {reach.length > 0 && (
        <div className="rounded-2xl bg-sunken px-4 py-3">
          <p className="text-[13px] font-semibold text-secondary">{tx("Reach through the plant structure", "Zavod strukturu üzrə təsir dairəsi")}</p>
          <div className="mt-2 flex flex-wrap gap-2">
            {reach.map((s) => {
              const m = STAGE[s.stage] ?? { en: s.stage, az: s.stage, icon: "link" as IconName };
              return (
                <button key={s.id} type="button" onClick={() => open(s.evidence_ids)} className="inline-flex items-center gap-1.5 rounded-full border border-line-subtle bg-surface px-3 py-1 text-[13px] text-primary hover:border-[var(--nx-accent-fill)]">
                  <Icon name={m.icon} size={13} /> <span className="font-semibold tnum">{formatNumber(s.quantity ?? null)}</span> {tx(m.en, m.az).toLowerCase()}
                </button>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ knowledge graph */

const CLS_COLOR: Record<string, string> = {
  Equipment: "#2563EB", ProductionLine: "#7C3AED", Site: "#7C3AED", DowntimeEvent: "#EA580C", Failure: "#DC2626",
  MaintenanceWorkOrder: "#0891B2", Product: "#059669", InventoryPosition: "#65A30D", SalesOrder: "#DB2777", Customer: "#9333EA",
  Sensor: "#0EA5E9", Component: "#64748B", Document: "#475569", DocumentChunk: "#475569",
};
const CLS_ICON: Record<string, IconName> = {
  Equipment: "cog", ProductionLine: "route", Site: "factory", DowntimeEvent: "pause", Failure: "alertCircle", MaintenanceWorkOrder: "wrench",
  Product: "bottle", InventoryPosition: "warehouse", SalesOrder: "receipt", Customer: "user", Sensor: "sensor", Component: "cpu", Document: "fileText",
};
type GNode = { id: string; label: string; cls: string; focus: boolean };
type GEdge = { src: string; rel: string; dst: string; evidence_id?: string; record_ids?: string[]; derived?: boolean };

function GraphNodeView({ data }: NodeProps<Node<GNode & { dim?: boolean }>>) {
  const c = CLS_COLOR[data.cls] ?? "#64748B";
  return (
    <div
      className={cn("flex max-w-[190px] items-center gap-2 rounded-2xl border bg-surface px-3 py-2 shadow-[0_4px_14px_rgba(15,29,49,0.1)] transition-opacity", data.focus && "ring-4 ring-[rgba(37,99,235,0.18)]", data.dim && "opacity-35")}
      style={{ borderColor: data.focus ? "#2563EB" : `${c}55` }}
    >
      <Handle type="target" position={Position.Left} className="!size-1.5 !border-0 !bg-transparent" />
      <span className="flex size-7 shrink-0 items-center justify-center rounded-lg" style={{ background: `${c}18`, color: c }}>
        <Icon name={CLS_ICON[data.cls] ?? "link"} size={15} strokeWidth={1.9} />
      </span>
      <span className="min-w-0">
        <span className="block truncate text-[12.5px] font-semibold text-primary">{data.label}</span>
        <span className="block truncate text-[11px] text-muted">{data.id.split(":", 2)[1]}</span>
      </span>
      <Handle type="source" position={Position.Right} className="!size-1.5 !border-0 !bg-transparent" />
    </div>
  );
}
const NODE_TYPES = { g: GraphNodeView };

function MiniGraph({ v }: { v: Visual }) {
  const tx = useTx();
  const ev = useEvidence();
  const [hover, setHover] = useState<string | null>(null);
  const gnodes = useMemo(() => (v.data.nodes as GNode[]) ?? [], [v.data.nodes]);
  const gedges = useMemo(() => (v.data.edges as GEdge[]) ?? [], [v.data.edges]);
  const { nodes, edges } = useMemo(() => {
    // radial layout: focus entities in the centre, their neighbours on rings by graph distance
    const focus = gnodes.filter((n) => n.focus).map((n) => n.id);
    const start = focus.length ? focus : [gnodes[0]?.id].filter(Boolean) as string[];
    const adj = new Map<string, string[]>();
    for (const e of gedges) {
      adj.set(e.src, [...(adj.get(e.src) ?? []), e.dst]);
      adj.set(e.dst, [...(adj.get(e.dst) ?? []), e.src]);
    }
    const depth = new Map<string, number>(start.map((s) => [s, 0]));
    const queue = [...start];
    while (queue.length) {
      const cur = queue.shift()!;
      for (const nb of adj.get(cur) ?? []) if (!depth.has(nb)) { depth.set(nb, depth.get(cur)! + 1); queue.push(nb); }
    }
    const rings = new Map<number, string[]>();
    for (const n of gnodes) { const d = depth.get(n.id) ?? 3; rings.set(d, [...(rings.get(d) ?? []), n.id]); }
    const pos = new Map<string, { x: number; y: number }>();
    for (const [d, ids] of rings) {
      ids.forEach((id, i) => {
        if (d === 0 && ids.length === 1) return pos.set(id, { x: 0, y: 0 });
        const r = d === 0 ? 70 : d * 150;
        const a = (2 * Math.PI * i) / ids.length - Math.PI / 2 + d * 0.35;
        pos.set(id, { x: Math.cos(a) * r * 1.7, y: Math.sin(a) * r });
      });
    }
    const near = hover ? new Set([hover, ...(adj.get(hover) ?? [])]) : null;
    const nodes: Node<GNode & { dim?: boolean }>[] = gnodes.map((n) => ({
      id: n.id, type: "g", position: { x: (pos.get(n.id)?.x ?? 0) - 90, y: (pos.get(n.id)?.y ?? 0) - 22 }, data: { ...n, dim: near ? !near.has(n.id) : false },
    }));
    const edges: Edge[] = gedges.map((e, i) => {
      const lit = !near || (near.has(e.src) && near.has(e.dst));
      return {
        id: `e${i}`, source: e.src, target: e.dst, label: e.rel.replace(/_/g, " ").toLowerCase(), animated: lit,
        style: { stroke: e.derived ? "#A78BFA" : "#60A5FA", strokeWidth: 1.6, strokeDasharray: e.derived ? "5 4" : undefined, opacity: lit ? 1 : 0.2 },
        labelStyle: { fontSize: 10, fill: "#64748B" }, labelBgStyle: { fill: "var(--nx-bg-surface)" }, labelBgPadding: [4, 2] as [number, number],
        markerEnd: { type: MarkerType.ArrowClosed, color: e.derived ? "#A78BFA" : "#60A5FA", width: 14, height: 14 },
        data: e,
      };
    });
    return { nodes, edges };
  }, [gnodes, gedges, hover]);
  return (
    <div>
      <div className="h-[380px] overflow-hidden rounded-2xl border border-line-subtle bg-sunken/40">
        <ReactFlow
          nodes={nodes}
          edges={edges}
          nodeTypes={NODE_TYPES}
          fitView
          fitViewOptions={{ padding: 0.12, maxZoom: 1.15 }}
          minZoom={0.3}
          zoomOnScroll={false}
          preventScrolling={false}
          zoomOnPinch
          proOptions={{ hideAttribution: true }}
          nodesDraggable
          onNodeMouseEnter={(_, n) => setHover(n.id)}
          onNodeMouseLeave={() => setHover(null)}
          onEdgeClick={(_, e) => {
            const d = e.data as GEdge | undefined;
            if (d?.record_ids?.length) ev.openRecords(d.record_ids, `${d.src} → ${d.dst}`);
          }}
        >
          <Background gap={22} size={1} color="#CBD5E1" />
        </ReactFlow>
      </div>
      <p className="mt-2 text-[12.5px] text-muted">{tx("Hover a node to highlight its links; click a link to open the record that proves it. Dashed = derived link.", "Əlaqələrini görmək üçün obyektin üzərinə gəlin; sübut qeydini açmaq üçün xəttə klikləyin. Qırıq xətt = törəmə əlaqə.")}</p>
    </div>
  );
}

/* ------------------------------------------------------------------ interactive table */

type TRow = { cells: Record<string, unknown>; record_id?: string | null };

function RecordTable({ v }: { v: Visual }) {
  const tx = useTx();
  const ev = useEvidence();
  const cols = (v.data.columns as string[]) ?? [];
  const rows = useMemo(() => (v.data.rows as TRow[]) ?? [], [v.data.rows]);
  const [sort, setSort] = useState<{ c: string; dir: 1 | -1 } | null>(null);
  const [q, setQ] = useState("");
  const view = useMemo(() => {
    const f = q.trim().toLowerCase();
    let r = f ? rows.filter((x) => Object.values(x.cells).some((c) => String(c ?? "").toLowerCase().includes(f))) : rows;
    if (sort) {
      r = [...r].sort((a, b) => {
        const x = a.cells[sort.c], y = b.cells[sort.c];
        if (typeof x === "number" && typeof y === "number") return (x - y) * sort.dir;
        return String(x ?? "").localeCompare(String(y ?? "")) * sort.dir;
      });
    }
    return r;
  }, [rows, q, sort]);
  return (
    <div>
      {rows.length > 6 && (
        <div className="mb-2 flex items-center gap-2 rounded-xl border border-line-subtle bg-surface px-3">
          <Icon name="search" size={15} className="text-muted" />
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder={tx("Filter rows…", "Sətirləri süz…")} aria-label={tx("Filter rows", "Sətirləri süz")} className="h-9 flex-1 bg-transparent text-[14px] text-primary outline-none placeholder:text-muted" />
        </div>
      )}
      <div className="max-h-[420px] overflow-auto rounded-2xl border border-line-subtle">
        <table className="w-full text-[13.5px]">
          <thead className="sticky top-0 z-[1] bg-sunken">
            <tr>
              {cols.map((c) => (
                <th key={c} scope="col" className="whitespace-nowrap px-3 py-2 text-left font-semibold text-secondary">
                  <button type="button" onClick={() => setSort((s) => (s?.c === c ? { c, dir: (s.dir * -1) as 1 | -1 } : { c, dir: 1 }))} className="inline-flex items-center gap-1 hover:text-primary">
                    {c.replace(/_/g, " ")}
                    <Icon name={sort?.c === c ? (sort.dir === 1 ? "sortAsc" : "sortDesc") : "sort"} size={12} className="text-muted" />
                  </button>
                </th>
              ))}
              <th className="w-10" />
            </tr>
          </thead>
          <tbody>
            {view.map((r, i) => (
              <tr
                key={i}
                onClick={() => r.record_id && ev.openRecords([r.record_id])}
                className={cn("nx-anim border-t border-line-subtle", r.record_id && "cursor-pointer hover:bg-accent-subtle")}
                style={{ "--i": Math.min(i, 12) } as CSSProperties}
              >
                {cols.map((c) => {
                  const val = r.cells[c];
                  return (
                    <td key={c} className={cn("whitespace-nowrap px-3 py-2 text-primary", typeof val === "number" && "text-right tnum")}>
                      {typeof val === "number" ? formatNumber(val) : formatCell(val)}
                    </td>
                  );
                })}
                <td className="px-2 text-accent-fg">{r.record_id && <Icon name="arrowRight" size={14} />}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {typeof v.data.row_count === "number" && v.data.row_count > rows.length && (
        <p className="mt-2 text-[12.5px] text-muted">{tx(`Showing ${rows.length} of ${v.data.row_count} records.`, `${v.data.row_count} qeyddən ${rows.length}-i göstərilir.`)}</p>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ dispatcher */

function VisualBody({ v, answer }: { v: Visual; answer: Answer }) {
  const spec = v.chart_index != null ? answer.charts[v.chart_index] : undefined;
  switch (v.kind) {
    case "timeline": return <VisualTimeline answer={answer} />;
    case "impact_chain": return <ImpactFlow answer={answer} />;
    case "graph": return <MiniGraph v={v} />;
    case "table": return <RecordTable v={v} />;
    default:
      return spec ? <ChartFrame spec={spec} height={v.kind === "gantt" ? 300 : 320} group="visual" bare /> : null;
  }
}

function VisualHeader({ v, answer, primary }: { v: Visual; answer: Answer; primary?: boolean }) {
  const tx = useTx();
  const m = KIND_META[v.kind];
  const spec = v.chart_index != null ? answer.charts[v.chart_index] : undefined;
  return (
    <div className="mb-4 flex flex-wrap items-center gap-3">
      <IconTile name={m.icon} tone={m.tone} size={36} />
      <div className="min-w-0 flex-1">
        <p className="text-[16px] font-semibold text-primary">{tx(m.en, m.az)}{spec?.title ? <span className="font-normal text-muted"> · {spec.title}</span> : null}</p>
        <p className="text-[13px] text-secondary">{reasonText(v, answer, tx)}</p>
      </div>
      {primary && <span className="rounded-full bg-accent-subtle px-2.5 py-0.5 text-[12px] font-semibold text-accent-fg">{tx("Best view for this question", "Bu sual üçün ən uyğun görünüş")}</span>}
    </div>
  );
}

export function PrimaryVisual({ answer }: { answer: Answer }) {
  const v = (answer.visuals ?? []).find((x) => x.role === "primary");
  if (!v || answer.abstained) return null;
  return (
    <section className="nx-anim mt-5 rounded-2xl border border-line-subtle bg-surface p-5 shadow-[0_1px_2px_rgba(15,29,49,0.04),0_8px_24px_rgba(15,29,49,0.05)]" aria-label="Primary visual">
      <VisualHeader v={v} answer={answer} primary />
      <VisualBody v={v} answer={answer} />
    </section>
  );
}

export function SecondaryVisuals({ answer }: { answer: Answer }) {
  const tx = useTx();
  const list = (answer.visuals ?? []).filter((x) => x.role !== "primary");
  const [open, setOpen] = useState(false);
  const [sel, setSel] = useState(0);
  if (!list.length || answer.abstained) return null;
  const v = list[Math.min(sel, list.length - 1)]!;
  return (
    <section className="mt-4 overflow-hidden rounded-2xl border border-line-subtle bg-surface">
      <button type="button" onClick={() => setOpen((o) => !o)} aria-expanded={open} className="flex w-full items-center gap-3 px-5 py-3.5 text-left hover:bg-hover">
        <IconTile name="layers" tone="slate" size={32} />
        <span className="flex-1 text-[15px] font-semibold text-primary">{tx("Other views of this answer", "Bu cavabın digər görünüşləri")}</span>
        <span className="rounded-full bg-sunken px-2.5 py-0.5 text-[13px] font-semibold text-secondary tnum">{list.length}</span>
        <Icon name="chevronDown" size={18} className={cn("text-muted transition-transform duration-300", open && "rotate-180")} />
      </button>
      <div className={cn("grid transition-[grid-template-rows] duration-300 ease-out", open ? "grid-rows-[1fr]" : "grid-rows-[0fr]")}>
        <div className="min-h-0 overflow-hidden">
          <div className="border-t border-line-subtle p-5">
            <div className="mb-4 flex flex-wrap gap-2">
              {list.map((x, i) => {
                const m = KIND_META[x.kind];
                return (
                  <button
                    key={x.id}
                    type="button"
                    onClick={() => setSel(i)}
                    aria-pressed={sel === i}
                    className={cn("inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-[13.5px] font-medium transition-colors", sel === i ? "border-[var(--nx-accent-fill)] bg-accent-subtle text-accent-fg" : "border-line-subtle text-secondary hover:text-primary")}
                  >
                    <Icon name={m.icon} size={14} /> {tx(m.en, m.az)}
                  </button>
                );
              })}
            </div>
            {open && (
              <div key={v.id} className="nx-anim">
                <VisualHeader v={v} answer={answer} />
                <VisualBody v={v} answer={answer} />
              </div>
            )}
          </div>
        </div>
      </div>
    </section>
  );
}
