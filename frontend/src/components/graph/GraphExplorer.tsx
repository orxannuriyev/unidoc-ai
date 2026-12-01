"use client";

import { useT, useTx } from "@/lib/i18n";

import "@xyflow/react/dist/style.css";
import Link from "next/link";
import { useMemo, useState } from "react";
import { Background, Controls, Handle, MiniMap, Position, ReactFlow, type Edge, type Node, type NodeProps } from "@xyflow/react";
import { useGraphNode, useGraphOverview, useGraphSearch, useGraphTimeline, useNeighborhood, usePropagation } from "@/lib/api/hooks";
import { useEvidence } from "@/components/evidence/EvidenceContext";
import { PageHeader } from "@/components/shell/PageHeader";
import { Pane } from "@/components/ui/Pane";
import { Field, Input, Segmented, Select } from "@/components/ui/Field";
import { EmptyState, ErrorState, InlineLoading } from "@/components/ui/States";
import { Tag } from "@/components/ui/Badge";
import { formatTs } from "@/lib/format";
import { cn } from "@/lib/cn";

type Mode = "flow" | "neighborhood" | "propagation";
type UiNode = { id: string; position: { x: number; y: number }; data: { label: string; cls: string; entity_id?: string; seed?: boolean; record_ids?: string[]; props?: Record<string, unknown> } };
type UiEdge = { id: string; source: string; target: string; label?: string; data?: { rel?: string; derived?: boolean; verified?: boolean; record_ids?: string[] } };
type Ui = { nodes: UiNode[]; edges: UiEdge[]; truncated?: boolean; meta?: Record<string, unknown> };

const CLASS_TONE: Record<string, string> = {
  Equipment: "border-[var(--nx-viz-cat-1)]",
  ProductionLine: "border-[var(--nx-viz-cat-2)]",
  Site: "border-[var(--nx-viz-cat-2)]",
  DowntimeEvent: "border-[var(--nx-severity-high-glyph)]",
  Failure: "border-[var(--nx-severity-critical-glyph)]",
  MaintenanceWorkOrder: "border-[var(--nx-viz-cat-3)]",
  Product: "border-[var(--nx-viz-cat-4)]",
  InventoryPosition: "border-[var(--nx-viz-cat-5)]",
  SalesOrder: "border-[var(--nx-viz-cat-6)]",
  Customer: "border-[var(--nx-viz-cat-7)]",
  Sensor: "border-[var(--nx-viz-cat-8)]",
};

function EntityNode({ data, selected }: NodeProps<Node<UiNode["data"]>>) {
  return (
    <div className={cn("min-w-[9rem] max-w-[13rem] border-2 bg-surface px-2 py-1 text-left", CLASS_TONE[data.cls] ?? "border-line-strong", selected && "outline outline-2 outline-[var(--nx-focus-ring,currentColor)]", data.seed && "bg-accent-subtle")}>
      <Handle type="target" position={Position.Left} className="!h-1.5 !w-1.5 !bg-[var(--nx-border-strong)]" />
      <p className="text-meta text-muted">{data.cls}</p>
      <p className="truncate text-dense text-primary" title={data.label}>{data.label}</p>
      {data.entity_id && <p className="truncate font-mono text-locator text-secondary">{data.entity_id}</p>}
      <Handle type="source" position={Position.Right} className="!h-1.5 !w-1.5 !bg-[var(--nx-border-strong)]" />
    </div>
  );
}
const nodeTypes = { entity: EntityNode };

function toFlow(ui: Ui | undefined, maxNodes = 220): { nodes: Node[]; edges: Edge[]; capped: boolean } {
  if (!ui) return { nodes: [], edges: [], capped: false };
  const nodes = ui.nodes.slice(0, maxNodes);
  const keep = new Set(nodes.map((n) => n.id));
  return {
    capped: ui.nodes.length > maxNodes,
    nodes: nodes.map((n) => ({ id: n.id, type: "entity", position: n.position, data: n.data })),
    edges: ui.edges
      .filter((e) => keep.has(e.source) && keep.has(e.target))
      .map((e) => ({
        id: e.id,
        source: e.source,
        target: e.target,
        label: e.data?.rel ?? e.label,
        style: { strokeDasharray: e.data?.derived ? "6 4" : undefined, strokeWidth: 1.5 },
        labelStyle: { fontSize: 10 },
      })),
  };
}

function NodeInspector({ nodeId, from, to, onFocus }: { nodeId: string; from?: string; to?: string; onFocus: (mode: Mode, id: string) => void }) {
  const tx = useTx();
  const node = useGraphNode(nodeId);
  const tl = useGraphTimeline({ node: nodeId, from, to });
  const ev = useEvidence();
  const n = (node.data ?? {}) as Record<string, unknown>;
  const info = ((n.node as Record<string, unknown>) ?? n) as Record<string, unknown>;
  const recs = (info.record_ids as string[] | undefined) ?? [];
  const events = (((tl.data as { data?: { events?: Record<string, unknown>[] } } | undefined)?.data?.events) ?? []) as Record<string, unknown>[];
  const label = String(info.label ?? nodeId);
  return (
    <div className="space-y-3">
      <div>
        <p className="text-meta text-muted">{String(info.cls ?? "")}</p>
        <h3 className="text-title-pane text-primary">{label}</h3>
        <p className="font-mono text-locator text-secondary">{nodeId}</p>
      </div>
      {node.isPending && <InlineLoading />}
      {node.isError && <ErrorState error={node.error} />}
      {info.props != null && (
        <dl className="grid grid-cols-[8rem_1fr] gap-x-2 gap-y-0.5 text-dense">
          {Object.entries(info.props as Record<string, unknown>).map(([k, v]) => (
            <div key={k} className="contents">
              <dt className="text-muted">{k.replace(/_/g, " ")}</dt>
              <dd className="truncate">{typeof v === "object" ? JSON.stringify(v) : String(v)}</dd>
            </div>
          ))}
        </dl>
      )}
      {recs.length > 0 && (
        <p className="text-meta">
          {tx("Source", "Mənbə")}:{" "}
          <button className="text-accent-fg underline" onClick={() => ev.openRecords(recs)}>
            {recs.length} {tx("record(s)", "qeyd")}
          </button>
        </p>
      )}
      <div className="flex flex-wrap gap-2 text-meta">
        <button className="underline" onClick={() => onFocus("neighborhood", nodeId)}>{tx("Neighbours", "Qonşular")}</button>
        <button className="underline" onClick={() => onFocus("propagation", nodeId)}>{tx("What a failure would affect", "Nasazlığın təsir edəcəyi")}</button>
        <Link className="underline" href={`/copilot?q=${encodeURIComponent(`What happened to ${label} recently and what did it affect?`)}&run=1`}>{tx("Ask AI", "AI-dan soruş")}</Link>
      </div>
      <section>
        <h4 className="text-label text-secondary">{tx("Timeline", "Zaman xətti")} {from || to ? <Tag>{tx("filtered", "süzülüb")}</Tag> : null}</h4>
        {tl.isPending ? (
          <InlineLoading />
        ) : events.length ? (
          <ol className="mt-1 max-h-72 space-y-1 overflow-auto">
            {events.slice(0, 60).map((e, i) => (
              <li key={i} className="text-dense">
                <span className="font-mono text-locator text-secondary">{formatTs(String(e.ts ?? e.start ?? ""))}</span>{" "}
                <span className="text-muted">{String(e.kind ?? e.cls ?? "")}</span> {String(e.label ?? "")}
              </li>
            ))}
          </ol>
        ) : (
          <p className="text-meta text-muted">{tx("No dated events in this period.", "Bu dövrdə tarixli hadisə yoxdur.")}</p>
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
  const overview = useGraphOverview();
  const neigh = useNeighborhood(mode === "neighborhood" && seed ? { node: seed, depth: Number(depth) || 1, from: from || undefined, to: to || undefined } : null);
  const prop = usePropagation(mode === "propagation" && seed ? { node: seed, from: from || undefined, to: to || undefined } : null);

  const active = mode === "flow" ? overview : mode === "neighborhood" ? neigh : prop;
  const ui = (mode === "flow" ? (overview.data as { flow?: Ui } | undefined)?.flow : (active.data as { ui?: Ui } | undefined)?.ui) as Ui | undefined;
  const summary = mode === "flow" ? null : ((active.data as { summary?: string } | undefined)?.summary ?? null);
  const flow = useMemo(() => toFlow(ui), [ui]);
  const items = ((search.data as { items?: { node_id: string; cls: string; label: string }[] } | undefined)?.items ?? []).slice(0, 12);

  const focus = (m: Mode, id: string) => {
    setMode(m);
    setSeed(id);
    setSelected(id);
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <PageHeader
        title={t("page.graph.title")}
        description={t("page.graph.desc")}
      />
      <div className="mx-4 mt-5 grid min-h-0 flex-1 grid-cols-1 gap-4 md:mx-6 lg:grid-cols-[19rem_minmax(0,1fr)_22rem]">
        <aside className="nx-card nx-anim space-y-4 self-start p-5">
          <Segmented<Mode>
            label={tx("View", "Görünüş")}
            value={mode}
            onChange={(m) => setMode(m)}
            options={[
              { value: "flow", label: tx("Production flow", "İstehsal axını") },
              { value: "neighborhood", label: tx("Neighbours", "Qonşular") },
              { value: "propagation", label: tx("Failure impact", "Nasazlıq təsiri") },
            ]}
          />
          <Field label={tx("Find", "Axtar")} htmlFor="g-q" hint={tx("Machines, lines, products, orders, customers… (other names work too)", "Avadanlıq, xətt, məhsul, sifariş, müştəri… (alternativ adlar da işləyir)")}>
            <Input id="g-q" value={q} onChange={(e) => setQ(e.target.value)} placeholder={tx("e.g. compressor, BKU-L1", "məs. kompressor, BKU-L1")} />
          </Field>
          {q.length >= 2 && (
            <ul className="max-h-56 overflow-auto border border-line">
              {search.isPending && <li className="p-2"><InlineLoading /></li>}
              {items.map((it) => (
                <li key={it.node_id}>
                  <button className="w-full px-2 py-1 text-left text-dense hover:bg-hover" onClick={() => focus(mode === "flow" ? "neighborhood" : mode, it.node_id)}>
                    <span className="text-muted">{it.cls}</span> {it.label}
                  </button>
                </li>
              ))}
              {!search.isPending && !items.length && <li className="p-2 text-meta text-muted">{tx("No match.", "Tapılmadı.")}</li>}
            </ul>
          )}
          {mode !== "flow" && (
            <>
              {mode === "neighborhood" && (
                <Field label={tx("Distance (steps)", "Məsafə (addım)")} htmlFor="g-d">
                  <Select id="g-d" value={depth} onChange={(e) => setDepth(e.target.value)}>
                    {["1", "2", "3"].map((d) => <option key={d}>{d}</option>)}
                  </Select>
                </Field>
              )}
              <Field label={tx("From", "Başlanğıc")} htmlFor="g-from" hint={tx("Only links/events in this period, e.g. 2026-11-28", "Yalnız bu dövrdəki əlaqə/hadisələr, məs. 2026-11-28")}>
                <Input id="g-from" value={from} onChange={(e) => setFrom(e.target.value)} placeholder="YYYY-MM-DD" />
              </Field>
              <Field label={tx("To", "Son")} htmlFor="g-to">
                <Input id="g-to" value={to} onChange={(e) => setTo(e.target.value)} placeholder="YYYY-MM-DD" />
              </Field>
              <p className="text-meta text-secondary">{tx("Selected", "Seçilən")}: <span className="font-mono text-locator">{seed ?? tx("pick one", "birini seçin")}</span></p>
            </>
          )}
        </aside>
        <section className="nx-card nx-anim relative min-h-[36rem] overflow-hidden" aria-label="Graph canvas">
          {summary && <p className="absolute left-2 top-2 z-10 max-w-[70%] bg-surface/90 px-2 py-1 text-meta text-secondary">{summary}</p>}
          {active.isError ? (
            <ErrorState error={active.error} onRetry={() => void active.refetch()} />
          ) : mode !== "flow" && !seed ? (
            <EmptyState title={tx("Pick something to explore", "Araşdırmaq üçün birini seçin")}>{tx("Search on the left, or click a machine in the production flow and choose an action in the panel on the right.", "Soldan axtarın və ya istehsal axınında avadanlığa klikləyib sağ paneldə əməliyyat seçin.")}</EmptyState>
          ) : active.isPending ? (
            <div className="p-4"><InlineLoading label={tx("Loading connections", "Əlaqələr yüklənir")} /></div>
          ) : (
            <ReactFlow
              nodes={flow.nodes}
              edges={flow.edges}
              nodeTypes={nodeTypes}
              fitView
              minZoom={0.1}
              nodesDraggable
              onNodeClick={(_, n) => setSelected(n.id)}
              proOptions={{ hideAttribution: true }}
            >
              <Background gap={24} />
              <Controls showInteractive={false} />
              <MiniMap pannable zoomable />
            </ReactFlow>
          )}
          {flow.capped && <p className="absolute bottom-2 left-2 bg-surface px-2 text-meta text-sev-medium-fg">{tx("Showing the first 220 items; narrow the period or distance.", "İlk 220 element göstərilir; dövrü və ya məsafəni daraldın.")}</p>}
        </section>
        <aside className="self-start [&>section]:!m-0">
          <Pane title={tx("Details", "Təfərrüatlar")}>
            {selected ? <NodeInspector nodeId={selected} from={from || undefined} to={to || undefined} onFocus={focus} /> : <EmptyState title={tx("Click an item", "Elementə klikləyin")}>{tx("Its properties, source records and timeline appear here.", "Xüsusiyyətləri, mənbə qeydləri və zaman xətti burada görünür.")}</EmptyState>}
          </Pane>
        </aside>
      </div>
    </div>
  );
}
