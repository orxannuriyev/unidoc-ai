"use client";

import { useT, useTx } from "@/lib/i18n";

import "@xyflow/react/dist/style.css";
import Link from "next/link";
import { useMemo, useState } from "react";
import { Background, Controls, Handle, MarkerType, MiniMap, Position, ReactFlow, type Edge, type Node, type NodeProps } from "@xyflow/react";
import { useGraphNode, useGraphOverview, useGraphSearch, useGraphTimeline, useNeighborhood, usePropagation, useTableRows } from "@/lib/api/hooks";
import { useEvidence } from "@/components/evidence/EvidenceContext";
import { PageHeader } from "@/components/shell/PageHeader";
import { Input, Select } from "@/components/ui/Field";
import { EmptyState, ErrorState, InlineLoading } from "@/components/ui/States";
import { Tag } from "@/components/ui/Badge";
import { Icon, IconTile, type IconName } from "@/components/ui/Icon";
import { formatNumber, formatTs } from "@/lib/format";
import { cn } from "@/lib/cn";
import { ImpactRipple, type Layer } from "./ImpactRipple";

type Mode = "flow" | "neighborhood" | "propagation";
type UiNode = { id: string; position: { x: number; y: number }; data: { label: string; cls: string; entity_id?: string; seed?: boolean; record_ids?: string[]; props?: Record<string, unknown> } };
type UiEdge = { id: string; source: string; target: string; label?: string; data?: { rel?: string; derived?: boolean; verified?: boolean; record_ids?: string[] } };
type Ui = { nodes: UiNode[]; edges: UiEdge[]; truncated?: boolean; meta?: Record<string, unknown> };

const LANE_COLORS = ["#2563EB", "#7C3AED", "#0891B2", "#DB2777", "#059669", "#EA580C"];
const CLASS_COLOR: Record<string, string> = {
  Equipment: "#2563EB", ProductionLine: "#7C3AED", Site: "#7C3AED", DowntimeEvent: "#EA580C", Failure: "#DC2626",
  MaintenanceWorkOrder: "#0891B2", Product: "#059669", InventoryPosition: "#65A30D", SalesOrder: "#DB2777",
  Customer: "#9333EA", Sensor: "#0EA5E9", Component: "#64748B", Document: "#475569", DocumentChunk: "#475569",
};

/** Generic icon by equipment type / class keywords (no dataset-specific ids). */
function iconFor(data: UiNode["data"]): IconName {
  const t = `${String(data.props?.equipment_type ?? "")} ${data.label}`.toLowerCase();
  const rules: [RegExp, IconName][] = [
    [/compress|air/, "wind"], [/chill|cool|refrig|bath/, "snowflake"], [/fill/, "bottle"], [/blow|mould|mold/, "flask"], [/cap/, "cpu"],
    [/label/, "tag"], [/pallet|pack/, "box"], [/extrud/, "cog"], [/dry|heat|oven|boil/, "flame"], [/cut|saw/, "scissors"],
    [/pump/, "droplet"], [/conveyor/, "arrowRight"], [/sensor/, "sensor"],
  ];
  for (const [re, ic] of rules) if (re.test(t)) return ic;
  return ({ Failure: "alertCircle", DowntimeEvent: "pause", MaintenanceWorkOrder: "wrench", Product: "bottle", SalesOrder: "receipt", Customer: "user", InventoryPosition: "warehouse", ProductionLine: "route", Site: "factory", Document: "fileText", DocumentChunk: "fileText", Sensor: "sensor", Component: "cpu" } as Record<string, IconName>)[data.cls] ?? "cog";
}

type Heat = { stops: number; minutes: number; last: string };
type NodeData = UiNode["data"] & { accent?: string; dim?: boolean; heat?: Heat | null; recent?: boolean; maxMin?: number };

const heatColor = (m: number, max: number) => (m <= 0 ? "#22C55E" : m / Math.max(max, 1) > 0.5 ? "#EF4444" : m / Math.max(max, 1) > 0.15 ? "#F59E0B" : "#84CC16");

function EntityNode({ data, selected }: NodeProps<Node<NodeData>>) {
  const crit = String(data.props?.criticality ?? "");
  const accent = data.accent ?? CLASS_COLOR[data.cls] ?? "#64748B";
  return (
    <div
      className={cn(
        "relative w-[220px] rounded-2xl border bg-surface px-3.5 py-3 text-left shadow-[0_4px_14px_rgba(15,29,49,0.08)] transition-all duration-200",
        selected ? "border-[var(--nx-accent-fill)] ring-4 ring-[rgba(37,99,235,0.18)]" : "border-line-subtle hover:-translate-y-0.5 hover:shadow-[0_10px_24px_rgba(15,29,49,0.14)]",
        data.seed && "ring-4 ring-[rgba(37,99,235,0.25)]",
        data.dim && "opacity-35",
      )}
      style={{ borderLeft: `5px solid ${accent}` }}
    >
      <Handle type="target" position={Position.Left} className="!h-2 !w-2 !border-0 !bg-transparent" />
      <div className="flex items-start gap-2.5">
        <span aria-hidden className="flex size-9 shrink-0 items-center justify-center rounded-xl" style={{ background: `${accent}14`, color: accent }}><Icon name={iconFor(data)} size={18} strokeWidth={1.7} /></span>
        <div className="min-w-0">
          <p className="truncate text-[14px] font-semibold leading-5 text-primary" title={data.label}>{data.label}</p>
          <p className="flex items-center gap-1.5 truncate text-[11px] text-muted">
            <span className="font-mono">{data.entity_id ?? data.cls}</span>
            {crit && <span className={cn("rounded px-1 font-semibold", crit === "A" ? "bg-[#FEE2E2] text-[#B91C1C]" : crit === "B" ? "bg-[#FEF3C7] text-[#B45309]" : "bg-sunken text-secondary")}>{crit}</span>}
          </p>
        </div>
      </div>
      {data.heat !== undefined && (
        <div className="mt-2.5 border-t border-line-subtle pt-2">
          <div className="flex items-center justify-between text-[11px]">
            <span className="text-muted">{data.heat ? `${formatNumber(data.heat.minutes / 60, { digits: 1 })} h · ${data.heat.stops}×` : "0"}</span>
            <span className="font-semibold" style={{ color: heatColor(data.heat?.minutes ?? 0, data.maxMin ?? 1) }}>{data.heat ? "30d" : "✓ 30d"}</span>
          </div>
          <span className="mt-1 block h-1 overflow-hidden rounded-full bg-sunken">
            <span className="nx-grow block h-full rounded-full" style={{ width: `${Math.max(4, ((data.heat?.minutes ?? 0) / Math.max(data.maxMin ?? 1, 1)) * 100)}%`, background: heatColor(data.heat?.minutes ?? 0, data.maxMin ?? 1) }} />
          </span>
        </div>
      )}
      {data.recent && <span aria-hidden className="pointer-events-none absolute -inset-1 animate-ping rounded-2xl border-2 border-[#EF4444]/40 [animation-duration:2.2s]" />}
      <Handle type="source" position={Position.Right} className="!h-2 !w-2 !border-0 !bg-transparent" />
    </div>
  );
}

function LaneNode({ data }: NodeProps<Node<{ title: string; sub?: string; accent: string }>>) {
  return (
    <div className="pointer-events-none w-[200px] text-right">
      <p className="text-[15px] font-semibold leading-5" style={{ color: data.accent }}>{data.title}</p>
      {data.sub && <p className="text-[12px] text-muted">{data.sub}</p>}
    </div>
  );
}
const nodeTypes = { entity: EntityNode, lane: LaneNode };

type LineInfo = { id: string; label?: string };

/** Lay out the production flow: one horizontal lane per production line (FEEDS chains in process order), utilities on top. */
function layoutFlow(ui: Ui, eqLine: Map<string, string>, lines: Map<string, LineInfo>, utilityLabel: string): { nodes: Node[]; edges: Edge[] } {
  const feeds = ui.edges.filter((e) => e.data?.rel === "FEEDS");
  const inFeeds = new Set(feeds.flatMap((e) => [e.source, e.target]));
  const lane = new Map<string, string>();
  for (const n of ui.nodes) lane.set(n.id, eqLine.get(n.data.entity_id ?? "") ?? (inFeeds.has(n.id) ? "_flow" : "_util"));
  // utilities: equipment that only supplies others (not part of a FEEDS chain)
  const utilities = ui.nodes.filter((n) => !inFeeds.has(n.id));
  const laneIds = Array.from(new Set(ui.nodes.filter((n) => inFeeds.has(n.id)).map((n) => lane.get(n.id)!))).sort();
  const nodes: Node[] = [];
  const W = 290, H = 150, X0 = 240;
  utilities.forEach((n, i) => {
    nodes.push({ id: n.id, type: "entity", position: { x: X0 + i * W, y: 0 }, data: { ...n.data, accent: "#F59E0B" } });
  });
  if (utilities.length) nodes.push({ id: "lane:_util", type: "lane", position: { x: X0 - 230, y: 18 }, data: { title: utilityLabel, accent: "#D97706" }, draggable: false, selectable: false });
  laneIds.forEach((lid, li) => {
    const accent = LANE_COLORS[li % LANE_COLORS.length]!;
    const y = (utilities.length ? 190 : 0) + li * H;
    const members = ui.nodes.filter((n) => inFeeds.has(n.id) && lane.get(n.id) === lid)
      .sort((a, b) => Number(a.data.props?.process_step ?? 99) - Number(b.data.props?.process_step ?? 99) || a.position.x - b.position.x);
    members.forEach((n, i) => nodes.push({ id: n.id, type: "entity", position: { x: X0 + i * W, y }, data: { ...n.data, accent } }));
    const info = lines.get(lid);
    nodes.push({ id: `lane:${lid}`, type: "lane", position: { x: X0 - 230, y: y + 14 }, data: { title: info?.label ?? lid, sub: info?.label ? lid : undefined, accent }, draggable: false, selectable: false });
  });
  return { nodes, edges: styleEdges(ui.edges, new Set(nodes.map((n) => n.id))) };
}

function styleEdges(edges: UiEdge[], keep: Set<string>, hovered: string | null = null): Edge[] {
  return edges
    .filter((e) => keep.has(e.source) && keep.has(e.target))
    .map((e) => {
      const util = e.data?.rel === "SUPPLIES_UTILITY";
      const feeds = e.data?.rel === "FEEDS";
      const touch = hovered != null && (e.source === hovered || e.target === hovered);
      const color = util ? "#F59E0B" : feeds ? "#2563EB" : "#94A3B8";
      return {
        id: e.id,
        source: e.source,
        target: e.target,
        type: feeds ? "smoothstep" : "default",
        animated: feeds,
        markerEnd: { type: MarkerType.ArrowClosed, color, width: 16, height: 16 },
        style: {
          stroke: color,
          strokeWidth: touch ? 3 : feeds ? 2.2 : 1.6,
          strokeDasharray: util || e.data?.derived ? "6 5" : undefined,
          opacity: hovered == null ? (util ? 0.35 : 0.9) : touch ? 1 : 0.12,
        },
      } as Edge;
    });
}

function toFlow(ui: Ui | undefined, maxNodes = 220): { nodes: Node[]; edges: Edge[]; capped: boolean } {
  if (!ui) return { nodes: [], edges: [], capped: false };
  const nodes = ui.nodes.slice(0, maxNodes);
  const keep = new Set(nodes.map((n) => n.id));
  return {
    capped: ui.nodes.length > maxNodes,
    nodes: nodes.map((n) => ({ id: n.id, type: "entity", position: { x: n.position.x * 1.15, y: n.position.y * 1.6 }, data: n.data })),
    edges: styleEdges(ui.edges, keep),
  };
}

const EVENT_KIND: Record<string, { en: string; az: string; color: string }> = {
  MaintenanceWorkOrder: { en: "Maintenance order", az: "Təmir sifarişi", color: "#0891B2" },
  DowntimeEvent: { en: "Stop", az: "Dayanma", color: "#EA580C" },
  Failure: { en: "Failure", az: "Nasazlıq", color: "#DC2626" },
  ProductionRun: { en: "Production run", az: "İstehsal", color: "#2563EB" },
  QualityInspection: { en: "Quality check", az: "Keyfiyyət yoxlaması", color: "#059669" },
  DocumentChunk: { en: "Document", az: "Sənəd", color: "#475569" },
};
const PROP_AZ: Record<string, string> = { equipment_type: "Növ", criticality: "Kritiklik", process_step: "Proses addımı", manufacturer: "İstehsalçı", model: "Model", install_date: "Quraşdırılma" };

function NodeInspector({ nodeId, from, to, onFocus }: { nodeId: string; from?: string; to?: string; onFocus: (mode: Mode, id: string) => void }) {
  const tx = useTx();
  const { lang } = useT();
  const node = useGraphNode(nodeId);
  const tl = useGraphTimeline({ node: nodeId, from, to });
  const ev = useEvidence();
  const n = (node.data ?? {}) as Record<string, unknown>;
  const info = ((n.node as Record<string, unknown>) ?? n) as Record<string, unknown>;
  const recs = (info.record_ids as string[] | undefined) ?? [];
  const events = (((tl.data as { data?: { events?: Record<string, unknown>[] } } | undefined)?.data?.events) ?? []) as Record<string, unknown>[];
  const label = String(info.label ?? nodeId);
  const props = (info.props as Record<string, unknown> | undefined) ?? {};
  const data = { label, cls: String(info.cls ?? ""), props } as UiNode["data"];
  const askQ = lang === "az" ? `${label} ilə son vaxtlar nə baş verib və nəyə təsir edib?` : `What happened to ${label} recently and what did it affect?`;
  return (
    <div className="space-y-5 pr-6">
      <div className="flex items-start gap-3">
        <IconTile name={iconFor(data)} size={48} />
        <div className="min-w-0">
          <h3 className="text-[19px] font-semibold leading-6 text-primary">{label}</h3>
          <p className="mt-0.5 font-mono text-[12px] text-muted">{String(info.id ?? nodeId.replace(/^[A-Za-z]+:/, ""))}</p>
        </div>
      </div>
      {node.isPending && <InlineLoading />}
      {node.isError && <ErrorState error={node.error} />}
      {Object.keys(props).length > 0 && (
        <div className="flex flex-wrap gap-2">
          {Object.entries(props).map(([k, v]) => (
            <span key={k} className="rounded-xl bg-sunken px-3 py-1.5 text-[13px]">
              <span className="text-muted">{lang === "az" ? PROP_AZ[k] ?? k.replace(/_/g, " ") : k.replace(/_/g, " ")}: </span>
              <strong className="text-primary">{typeof v === "object" ? JSON.stringify(v) : String(v).replace(/_/g, " ")}</strong>
            </span>
          ))}
        </div>
      )}
      <div className="grid grid-cols-1 gap-2">
        <button type="button" onClick={() => onFocus("propagation", nodeId)} className="h-10 rounded-xl bg-accent-fill text-[14px] font-semibold text-accent-on hover:bg-accent-hover">
          <span className="inline-flex items-center justify-center gap-2"><Icon name="zap" size={16} /> {tx("What would a stop affect?", "Dayansa nəyə təsir edər?")}</span>
        </button>
        <div className="grid grid-cols-2 gap-2">
          <button type="button" onClick={() => onFocus("neighborhood", nodeId)} className="h-10 rounded-xl border border-line text-[14px] font-medium text-primary hover:bg-hover">{tx("Neighbours", "Bağlı obyektlər")}</button>
          <Link href={`/copilot?q=${encodeURIComponent(askQ)}&run=1`} className="inline-flex h-10 items-center justify-center rounded-xl border border-line text-[14px] font-medium text-primary hover:bg-hover">{tx("Ask AI", "AI-dan soruş")}</Link>
        </div>
        {recs.length > 0 && (
          <button type="button" onClick={() => ev.openRecords(recs)} className="text-left text-[13px] text-accent-fg underline">
            {tx("Show source record", "Mənbə qeydini göstər")} ({recs.length})
          </button>
        )}
      </div>
      <section>
        <h4 className="flex items-center gap-2 text-[15px] font-semibold text-primary">{tx("Recent events", "Son hadisələr")} {from || to ? <Tag>{tx("filtered", "filtrlənib")}</Tag> : null}</h4>
        {tl.isPending ? (
          <InlineLoading />
        ) : events.length ? (
          <ol className="relative mt-3 space-y-3 border-l-2 border-line-subtle pl-4">
            {events.slice(-25).reverse().map((e, i) => {
              const k = EVENT_KIND[String(e.cls ?? e.kind ?? "")];
              return (
                <li key={i} className="relative">
                  <span aria-hidden className="absolute -left-[23px] top-1.5 size-3 rounded-full border-2 border-surface" style={{ background: k?.color ?? "#94A3B8" }} />
                  <p className="text-[12px] text-muted">{formatTs(String(e.ts ?? e.start ?? ""))}</p>
                  <p className="text-[14px] text-primary">
                    <span className="font-semibold" style={{ color: k?.color }}>{k ? tx(k.en, k.az) : String(e.kind ?? e.cls ?? "")}</span>{" "}
                    <span className="text-secondary">{String(e.label ?? "").replace(/^(MaintenanceWorkOrder|DowntimeEvent|Failure)\s*/, "")}</span>
                  </p>
                </li>
              );
            })}
          </ol>
        ) : (
          <p className="mt-2 text-[14px] text-muted">{tx("No dated events in this period.", "Bu dövrdə tarixli hadisə yoxdur.")}</p>
        )}
      </section>
    </div>
  );
}

export function GraphExplorer() {
  const tx = useTx();
  const { t } = useT();
  const [mode, setMode] = useState<Mode>("flow");
  const [seed, setSeed] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [depth, setDepth] = useState("1");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [q, setQ] = useState("");
  const search = useGraphSearch(q, { limit: 12 });
  const [site, setSite] = useState<string | null>(null);
  const [hovered, setHovered] = useState<string | null>(null);
  const all = useGraphOverview();
  const sites = useMemo(
    () => ((all.data as { hierarchy?: { site: { id: string; label: string }; lines: { id: string; label: string }[] }[] } | undefined)?.hierarchy) ?? [],
    [all.data],
  );
  const siteId = site ?? sites[0]?.site.id ?? null;
  const scoped = useGraphOverview(siteId ? `Site:${siteId}` : undefined);
  const overview = siteId ? scoped : all;
  const heat = useMemo(() => ((overview.data as { heat?: Record<string, Heat> } | undefined)?.heat ?? {}), [overview.data]);
  const plantStats = useMemo(() => {
    const h = sites.find((x) => x.site.id === siteId) as { lines?: { equipment?: number }[] } | undefined;
    const machines = (h?.lines ?? []).reduce((a, l) => a + (l.equipment ?? 0), 0);
    const vals = Object.entries(heat);
    const stops = vals.reduce((a, [, v]) => a + v.stops, 0);
    const minutes = vals.reduce((a, [, v]) => a + v.minutes, 0);
    const top = vals.sort((a, b) => b[1].minutes - a[1].minutes)[0];
    return { lines: h?.lines?.length ?? 0, machines, stops, minutes, top };
  }, [sites, siteId, heat]);
  const eqRows = useTableRows("equipment", { limit: 500 });
  const neigh = useNeighborhood(mode === "neighborhood" && seed ? { node: seed, depth: Number(depth) || 1, from: from || undefined, to: to || undefined } : null);
  const prop = usePropagation(mode === "propagation" && seed ? { node: seed, from: from || undefined, to: to || undefined } : null);

  const active = mode === "flow" ? overview : mode === "neighborhood" ? neigh : prop;
  const ui = (mode === "flow" ? (overview.data as { flow?: Ui } | undefined)?.flow : (active.data as { ui?: Ui } | undefined)?.ui) as Ui | undefined;
  const summary = mode === "flow" ? null : ((active.data as { summary?: string } | undefined)?.summary ?? null);
  const flow = useMemo(() => {
    if (mode !== "flow" || !ui) return toFlow(ui);
    const eqLine = new Map<string, string>();
    for (const r of ((eqRows.data as { rows?: Record<string, unknown>[] } | undefined)?.rows ?? [])) eqLine.set(String(r.equipment_id), String(r.line_id ?? ""));
    const lines = new Map<string, LineInfo>();
    for (const h of sites) for (const l of h.lines ?? []) lines.set(l.id, l);
    const laid = layoutFlow(ui, eqLine, lines, tx("Utilities (air, cooling)", "Utilities (hava, soyutma)"));
    // live layer: stop minutes / count of the last 30 days on every machine (real downtime records)
    const ids = laid.nodes.filter((x) => x.type === "entity").map((x) => String((x.data as NodeData).entity_id ?? ""));
    const maxMin = Math.max(1, ...ids.map((id) => heat[id]?.minutes ?? 0));
    const lastAll = ids.map((id) => heat[id]?.last ?? "").sort().pop() ?? "";
    const recentCut = lastAll ? new Date(new Date(lastAll.replace(" ", "T")).getTime() - 3 * 86400000).toISOString().slice(0, 19).replace("T", " ") : "";
    const nodes = laid.nodes.map((x) => {
      if (x.type !== "entity") return x;
      const h = heat[String((x.data as NodeData).entity_id ?? "")] ?? null;
      return { ...x, data: { ...(x.data as NodeData), heat: h, maxMin, recent: !!(h && recentCut && h.last >= recentCut && h.minutes >= maxMin * 0.2) } };
    });
    return { nodes, edges: laid.edges, capped: false };
  }, [ui, mode, eqRows.data, sites, tx, heat]);
  const view = useMemo(() => {
    if (!hovered) return flow;
    const keep = new Set(flow.nodes.map((n) => n.id));
    const rawEdges = ui?.edges ?? [];
    const neighbours = new Set([hovered, ...rawEdges.filter((e) => e.source === hovered || e.target === hovered).flatMap((e) => [e.source, e.target])]);
    return {
      ...flow,
      nodes: flow.nodes.map((n) => (n.type === "entity" ? { ...n, data: { ...(n.data as object), dim: !neighbours.has(n.id) } } : n)),
      edges: styleEdges(rawEdges, keep, hovered),
    };
  }, [flow, hovered, ui]);
  const items = ((search.data as { items?: { node_id: string; cls: string; label: string }[] } | undefined)?.items ?? []).slice(0, 12);

  const focus = (m: Mode, id: string) => {
    setMode(m);
    setSeed(id);
    // the impact wave needs the whole canvas; the details panel opens again when an item is clicked
    setSelected(m === "propagation" ? null : id);
  };

  const modes: { value: Mode; en: string; az: string; hintEn: string; hintAz: string }[] = [
    { value: "flow", en: "Production flow", az: "İstehsal axını", hintEn: "How machines feed each other", hintAz: "Avadanlıqlar bir-birini necə qidalandırır" },
    { value: "neighborhood", en: "Neighbours", az: "Bağlı obyektlər", hintEn: "Everything directly linked to one item", hintAz: "Bir elementə birbaşa bağlı hər şey" },
    { value: "propagation", en: "Failure impact", az: "Nasazlıq təsiri", hintEn: "What a stop of a machine affects", hintAz: "Avadanlığın dayanması nəyə təsir edir" },
  ];
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <PageHeader title={t("page.graph.title")} description={t("page.graph.desc")} />

      {/* toolbar */}
      <div className="nx-card nx-anim mx-4 mt-5 flex flex-wrap items-center gap-3 p-3 md:mx-6">
        <div role="radiogroup" aria-label={tx("View", "Görünüş")} className="inline-flex rounded-xl bg-sunken p-1">
          {modes.map((m) => (
            <button key={m.value} type="button" role="radio" aria-checked={mode === m.value} title={tx(m.hintEn, m.hintAz)} onClick={() => setMode(m.value)}
              className={cn("rounded-lg px-4 py-2 text-[15px] transition-all", mode === m.value ? "bg-surface font-semibold text-accent-fg shadow-sm" : "text-secondary hover:text-primary")}>
              {tx(m.en, m.az)}
            </button>
          ))}
        </div>
        {mode === "flow" && sites.length > 4 && (
          <Select aria-label={tx("Plant", "Zavod")} value={siteId ?? ""} onChange={(e) => setSite(e.target.value)} className="!w-64">
            {sites.map((h) => <option key={h.site.id} value={h.site.id}>{h.site.label}</option>)}
          </Select>
        )}
        {mode === "flow" && sites.length > 1 && sites.length <= 4 && (
          <div role="radiogroup" aria-label={tx("Plant", "Zavod")} className="inline-flex rounded-xl bg-sunken p-1">
            {sites.map((h) => (
              <button key={h.site.id} type="button" role="radio" aria-checked={siteId === h.site.id} onClick={() => setSite(h.site.id)}
                className={cn("rounded-lg px-4 py-2 text-[15px] transition-all", siteId === h.site.id ? "bg-accent-fill font-semibold text-accent-on shadow-sm" : "text-secondary hover:text-primary")}>
                <span className="inline-flex items-center gap-2"><Icon name="factory" size={16} />{h.site.label}</span>
              </button>
            ))}
          </div>
        )}
        <div className="relative ml-auto w-full max-w-sm">
          <input
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder={tx("Find a machine, line, product, order…", "Avadanlıq, xətt, məhsul, sifariş axtar…")}
            aria-label={tx("Find", "Axtar")}
            className="h-11 w-full rounded-xl border border-line bg-surface pl-10 pr-3 text-[15px] text-primary placeholder:text-muted"
          />
          <Icon name="search" size={16} className="pointer-events-none absolute left-3.5 top-1/2 -translate-y-1/2 text-muted" />
          {q.length >= 2 && (
            <ul className="nx-card absolute left-0 right-0 top-full z-30 mt-2 max-h-72 overflow-auto py-1">
              {search.isPending && <li className="px-4 py-2"><InlineLoading /></li>}
              {items.map((it) => (
                <li key={it.node_id}>
                  <button className="flex w-full items-center gap-2 px-4 py-2 text-left text-[15px] hover:bg-hover" onClick={() => { focus(mode === "flow" ? "neighborhood" : mode, it.node_id); setQ(""); }}>
                    <span className="rounded-md bg-sunken px-1.5 text-meta text-muted">{it.cls}</span> {it.label}
                  </button>
                </li>
              ))}
              {!search.isPending && !items.length && <li className="px-4 py-2 text-meta text-muted">{tx("No match.", "Tapılmadı.")}</li>}
            </ul>
          )}
        </div>
        {mode !== "flow" && (
          <div className="flex w-full flex-wrap items-center gap-3 border-t border-line-subtle pt-3 text-[14px]">
            <span className="text-secondary">{tx("Selected", "Seçilən")}: <strong className="text-primary">{seed ?? tx("search above or click a machine", "yuxarıda axtarın və ya avadanlığa klikləyin")}</strong></span>
            {mode === "neighborhood" && (
              <label className="flex items-center gap-2 text-secondary">{tx("Distance", "Məsafə")}
                <Select value={depth} onChange={(e) => setDepth(e.target.value)} className="!w-20">
                  {["1", "2", "3"].map((d) => <option key={d}>{d}</option>)}
                </Select>
              </label>
            )}
            <label className="flex items-center gap-2 text-secondary">{tx("From", "Başlanğıc")}
              <Input value={from} onChange={(e) => setFrom(e.target.value)} placeholder="2026-11-28" className="!w-36" />
            </label>
            <label className="flex items-center gap-2 text-secondary">{tx("To", "Son")}
              <Input value={to} onChange={(e) => setTo(e.target.value)} placeholder="2026-11-30" className="!w-36" />
            </label>
          </div>
        )}
      </div>

      {mode === "flow" && plantStats.lines > 0 && (
        <div className="mx-4 mt-4 grid grid-cols-2 gap-3 md:mx-6 lg:grid-cols-4">
          {[
            { icon: "route" as IconName, label: tx("Production lines", "İstehsal xətləri"), value: formatNumber(plantStats.lines) },
            { icon: "cog" as IconName, label: tx("Machines", "Avadanlıqlar"), value: formatNumber(plantStats.machines) },
            { icon: "pause" as IconName, label: tx("Stops, last 30 days", "Dayanmalar, son 30 gün"), value: `${formatNumber(plantStats.stops)} · ${formatNumber(plantStats.minutes / 60, { digits: 0 })} h` },
            { icon: "alertCircle" as IconName, label: tx("Most stopped", "Ən çox dayanan"), value: plantStats.top ? plantStats.top[0] : "—", sub: plantStats.top ? `${formatNumber(plantStats.top[1].minutes / 60, { digits: 1 })} h` : "" },
          ].map((c, i) => (
            <div key={c.label} className="nx-card nx-anim flex items-center gap-3 px-4 py-3" style={{ "--i": i } as React.CSSProperties}>
              <IconTile name={c.icon} tone={i === 3 ? "red" : "blue"} size={38} />
              <div className="min-w-0">
                <p className="text-[12.5px] text-secondary">{c.label}</p>
                <p className="truncate text-[17px] font-semibold text-primary tnum">{c.value}{"sub" in c && c.sub ? <span className="ml-1.5 text-[12.5px] font-normal text-muted">{c.sub}</span> : null}</p>
              </div>
            </div>
          ))}
        </div>
      )}

      {/* canvas + details */}
      <section className="nx-card nx-anim relative mx-4 mt-4 h-[calc(100dvh-20rem)] min-h-[34rem] overflow-hidden md:mx-6" aria-label="Graph canvas">
          <div className="absolute left-4 top-4 z-10 flex flex-wrap items-center gap-2">
            {summary && mode !== "propagation" && <p className="max-w-[60ch] rounded-xl bg-surface/95 px-3 py-1.5 text-meta text-secondary shadow-sm">{summary}</p>}
          </div>
          <div className={cn("absolute bottom-4 right-4 z-10 rounded-xl border border-line-subtle bg-surface/95 px-4 py-3 text-[13px] shadow-sm", mode === "propagation" && "hidden")}>
            <p className="flex items-center gap-2 text-secondary"><span className="inline-block h-0.5 w-7 bg-[#2563EB]" />{tx("Product flow", "Məhsul axını")}</p>
            <p className="mt-1.5 flex items-center gap-2 text-secondary"><span className="inline-block w-7 border-t-2 border-dashed border-[#F59E0B]" />{tx("Utility supply", "Utilities")}</p>
            {mode === "flow" && (
              <p className="mt-1.5 flex items-center gap-2 text-secondary">
                <span className="inline-flex h-1.5 w-7 overflow-hidden rounded-full"><span className="w-1/3 bg-[#22C55E]" /><span className="w-1/3 bg-[#F59E0B]" /><span className="w-1/3 bg-[#EF4444]" /></span>
                {tx("Stop time, last 30 days", "Dayanma vaxtı, son 30 gün")}
              </p>
            )}
            <p className="mt-1.5 text-[12px] text-muted">{tx("Hover a machine to highlight its links", "Əlaqələri görmək üçün avadanlığın üzərinə gəlin")}</p>
          </div>
          {active.isError ? (
            <ErrorState error={active.error} onRetry={() => void active.refetch()} />
          ) : mode !== "flow" && !seed ? (
            <EmptyState title={tx("Pick something to explore", "Araşdırmaq üçün birini seçin")}>{tx("Search on the left, or click a machine in the production flow and choose an action in the panel on the right.", "Soldan axtarın və ya istehsal axınında avadanlığa klikləyib sağ paneldə əməliyyat seçin.")}</EmptyState>
          ) : active.isPending ? (
            <div className="p-6 pt-20"><InlineLoading label={tx("Loading connections", "Əlaqələr yüklənir")} /></div>
          ) : mode === "propagation" && ((active.data as { data?: { layers?: Layer[] } } | undefined)?.data?.layers ?? []).length > 0 ? (
            <ImpactRipple
              key={seed ?? ""}
              layers={(active.data as { data: { layers: Layer[] } }).data.layers}
              seedLabel={(active.data as { data: { layers: Layer[] } }).data.layers[0]?.nodes[0]?.label ?? seed ?? ""}
              onPick={(id) => setSelected(id)}
            />
          ) : (
            <ReactFlow
              key={`${mode}-${siteId}-${seed}`}
              nodes={view.nodes}
              edges={view.edges}
              nodeTypes={nodeTypes}
              fitView
              fitViewOptions={{ padding: 0.18 }}
              minZoom={0.2}
              maxZoom={1.6}
              nodesDraggable
              onNodeClick={(_, n) => n.type === "entity" && setSelected(n.id)}
              onNodeMouseEnter={(_, n) => n.type === "entity" && setHovered(n.id)}
              onNodeMouseLeave={() => setHovered(null)}
              proOptions={{ hideAttribution: true }}
            >
              <Background gap={22} size={1.2} color="#CBD5E1" />
              <Controls showInteractive={false} position="bottom-left" />
              <MiniMap pannable zoomable position="top-right" className="!rounded-xl !border !border-line-subtle !bg-surface/90" nodeColor={(n) => ((n.data as NodeData)?.heat ? heatColor((n.data as NodeData).heat!.minutes, (n.data as NodeData).maxMin ?? 1) : "#93C5FD")} maskColor="rgba(241,245,249,0.6)" />
            </ReactFlow>
          )}
          {flow.capped && mode !== "propagation" && <p className="absolute bottom-4 left-16 rounded-lg bg-surface px-2 text-meta text-sev-medium-fg">{tx("Showing the first 220 items; narrow the period or distance.", "İlk 220 element göstərilir; dövrü və ya məsafəni daraldın.")}</p>}
          {selected && (
            <aside className="nx-anim absolute bottom-4 right-4 top-4 z-20 w-[min(380px,90%)] overflow-y-auto rounded-2xl border border-line-subtle bg-surface p-5 shadow-[0_20px_50px_rgba(15,29,49,0.18)]">
              <button type="button" onClick={() => setSelected(null)} aria-label={tx("Close", "Bağla")} className="absolute right-3 top-3 inline-flex size-8 items-center justify-center rounded-full text-secondary hover:bg-hover"><Icon name="close" size={16} /></button>
              <NodeInspector nodeId={selected} from={from || undefined} to={to || undefined} onFocus={focus} />
            </aside>
          )}
        </section>
    </div>
  );
}
