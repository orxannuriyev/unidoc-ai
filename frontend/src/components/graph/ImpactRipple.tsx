"use client";

/**
 * "What would a stop affect?" as an animated ripple: the real propagation layers returned by the knowledge graph
 * (source → dependent machines → lines → production runs → products → stock → orders → customers) appear wave by
 * wave. Counts and names are exactly what the graph traversal found; every item can be opened.
 */
import { useEffect, useState, type CSSProperties } from "react";
import { Icon, IconTile, type IconName, type IconTone } from "@/components/ui/Icon";
import { useTx } from "@/lib/i18n";
import { cn } from "@/lib/cn";

type LayerNode = { node_id: string; cls: string; id: string; label?: string; props?: Record<string, unknown> };
export type Layer = { layer: number; name: string; count: number; nodes: LayerNode[]; evidence_id?: string };

const LAYER: Record<string, { en: string; az: string; icon: IconName; tone: IconTone }> = {
  source: { en: "Stopped machine", az: "Dayanan avadanlıq", icon: "pause", tone: "red" },
  dependent_equipment: { en: "Machines that depend on it", az: "Ondan asılı avadanlıqlar", icon: "cog", tone: "amber" },
  production_lines: { en: "Production lines", az: "İstehsal xətləri", icon: "route", tone: "violet" },
  production_runs: { en: "Production runs", az: "İstehsal partiyaları", icon: "layers", tone: "blue" },
  products: { en: "Products", az: "Məhsullar", icon: "bottle", tone: "green" },
  inventory_positions: { en: "Stock positions", az: "Anbar mövqeləri", icon: "warehouse", tone: "cyan" },
  sales_orders: { en: "Customer orders", az: "Müştəri sifarişləri", icon: "receipt", tone: "indigo" },
  customers: { en: "Customers", az: "Müştərilər", icon: "users", tone: "violet" },
};

export function ImpactRipple({ layers, onPick, seedLabel }: { layers: Layer[]; onPick: (nodeId: string) => void; seedLabel: string }) {
  const tx = useTx();
  const [shown, setShown] = useState(0);
  const [run, setRun] = useState(0);
  useEffect(() => {
    const ts: ReturnType<typeof setTimeout>[] = [];
    layers.forEach((_, i) => ts.push(setTimeout(() => setShown(i + 1), 200 + i * 520)));
    return () => ts.forEach(clearTimeout);
  }, [layers, run]);
  const total = layers.slice(1).reduce((a, l) => a + l.count, 0);
  return (
    <div className="flex h-full flex-col overflow-hidden">
      <div className="flex flex-wrap items-center gap-3 border-b border-line-subtle px-5 py-3">
        <IconTile name="zap" tone="red" size={34} />
        <p className="min-w-0 flex-1 text-[14.5px] text-primary">
          {tx("If ", "Əgər ")}<strong>{seedLabel}</strong>{tx(" stops, the plant structure links it to ", " dayansa, zavod strukturu onu ")}
          <strong className="tnum">{total}</strong>{tx(" items downstream.", " əlaqəli elementə bağlayır.")}
          <span className="block text-[12.5px] text-muted">{tx("Structural exposure from recorded links — not by itself a measured loss.", "Qeydə alınmış əlaqələrdən gələn struktur təsir — özlüyündə ölçülmüş itki deyil.")}</span>
        </p>
        <button type="button" onClick={() => { setShown(0); setRun((r) => r + 1); }} className="inline-flex h-9 items-center gap-1.5 rounded-full border border-line-subtle px-3 text-[13px] text-secondary hover:bg-hover">
          <Icon name="refresh" size={14} />{tx("Replay", "Yenidən")}
        </button>
      </div>
      <div className="min-h-0 flex-1 overflow-auto p-5">
        <ol className="relative flex min-w-max items-stretch gap-0">
          {layers.map((l, i) => {
            const m = LAYER[l.name] ?? { en: l.name, az: l.name, icon: "link" as IconName, tone: "slate" as IconTone };
            const vis = i < shown;
            const items = l.nodes.filter((n) => !(i > 0 && n.node_id === layers[0]?.nodes[0]?.node_id)).slice(0, 6);
            return (
              <li key={l.layer} className="flex items-stretch">
                {i > 0 && (
                  <span aria-hidden className="relative mx-1 mt-16 h-0.5 w-10 shrink-0 overflow-hidden rounded bg-line">
                    {vis && <span className="nx-flow-dot absolute inset-y-0 w-3 rounded bg-[#EF4444]" style={{ animationDelay: `${i * 120}ms` }} />}
                  </span>
                )}
                <div
                  className={cn(
                    "w-[13.5rem] shrink-0 rounded-2xl border bg-surface p-4 transition-all duration-500",
                    vis ? "translate-y-0 opacity-100" : "pointer-events-none translate-y-3 opacity-0",
                    i === 0 ? "border-[#FECACA] shadow-[0_0_0_6px_rgba(239,68,68,0.08)]" : "border-line-subtle shadow-[0_6px_18px_rgba(15,29,49,0.06)]",
                  )}
                >
                  <div className="flex items-center gap-2">
                    <IconTile name={m.icon} tone={m.tone} size={30} />
                    <span className="text-[12.5px] font-semibold leading-4 text-secondary">{tx(m.en, m.az)}</span>
                  </div>
                  <p className="mt-3 text-[28px] font-semibold leading-8 tracking-[-0.02em] text-primary tnum">{l.count}</p>
                  <ul className="mt-2 space-y-1">
                    {items.map((n, j) => (
                      <li key={n.node_id} className="nx-anim" style={{ "--i": j } as CSSProperties}>
                        <button type="button" onClick={() => onPick(n.node_id)} className="w-full truncate rounded-lg px-2 py-1 text-left text-[12.5px] text-primary hover:bg-accent-subtle hover:text-accent-fg" title={n.label ?? n.id}>
                          {n.label ?? n.id}
                        </button>
                      </li>
                    ))}
                    {l.count > items.length && <li className="px-2 text-[12px] text-muted">+{l.count - items.length} {tx("more", "daha")}</li>}
                  </ul>
                </div>
              </li>
            );
          })}
        </ol>
      </div>
    </div>
  );
}
