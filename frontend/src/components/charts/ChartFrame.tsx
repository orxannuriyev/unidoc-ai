"use client";
/**
 * ChartFrame (DESIGN §9, §10): renders a backend ChartSpec with tree-shaken ECharts (dynamic import, client only).
 * - Title + evidence chips (E#) under it; clicking a point opens the evidence behind it (spec.point_evidence).
 * - `t` (or the toggle button) switches chart ↔ table; the table doubles as the screen-reader alternative.
 * - Re-themes on data-theme / prefers-color-scheme change; resizes with its container.
 * - `group` connects charts (shared crosshair / time cursor, echarts.connect).
 */
import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import type { ChartType } from "@/lib/api/types";
import { cn } from "@/lib/cn";
import type { ChartSpec } from "@/lib/api/types";
import { DataTable, inferColumns } from "@/components/ui/DataTable";
import { IconButton } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/States";
import { CitationList } from "@/components/evidence/CitationChip";
import { useEvidence, useEvidenceScope, useEvidenceScopeAnswerId } from "@/components/evidence/EvidenceContext";
import { readChartTheme } from "./chart-theme";
import { specToOption } from "./spec-to-option";

type EChartsInstance = import("echarts/core").EChartsType;

function useThemeVersion() {
  const [v, setV] = useState(0);
  useEffect(() => {
    const bump = () => setV((n) => n + 1);
    const mo = new MutationObserver(bump);
    mo.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    mq.addEventListener("change", bump);
    return () => {
      mo.disconnect();
      mq.removeEventListener("change", bump);
    };
  }, []);
  return v;
}

export interface ChartFrameProps {
  spec: ChartSpec;
  height?: number;
  /** echarts.connect group id: charts in the same group share crosshair / cursor */
  group?: string;
  /** start in table view */
  defaultView?: "chart" | "table";
  /** hide the title row (when the surrounding pane already titles the chart) */
  bare?: boolean;
  className?: string;
  /** called with the row index and its evidence ids when a point is clicked; default opens the evidence drawer */
  onPointClick?: (rowIndex: number, evidenceIds: string[]) => void;
}

export function ChartFrame({ spec, height = 260, group, defaultView, bare = false, className, onPointClick }: ChartFrameProps) {
  const [view, setView] = useState<"chart" | "table">(defaultView ?? (spec.type === "table" ? "table" : "chart"));
  const [loadError, setLoadError] = useState<string | null>(null);
  const host = useRef<HTMLDivElement>(null);
  const chart = useRef<EChartsInstance | null>(null);
  const themeVersion = useThemeVersion();
  const scope = useEvidenceScope();
  const answerId = useEvidenceScopeAnswerId();
  const { openRef } = useEvidence();
  const empty = spec.data.length === 0;
  const [warnings, setWarnings] = useState<string[]>([]);

  // keep latest click handler without re-initialising the chart
  const clickRef = useRef<(i: number) => void>(() => {});
  useEffect(() => {
    clickRef.current = (i: number) => {
      const ids = spec.point_evidence[String(i)] ?? [];
      if (onPointClick) return onPointClick(i, ids);
      const ref = scope.find((e) => e.id === ids[0]);
      if (ref) openRef(ref, scope, answerId);
    };
  }, [spec.point_evidence, onPointClick, scope, openRef, answerId]);

  useEffect(() => {
    if (view !== "chart" || empty || spec.type === "table") return;
    let disposed = false;
    let ro: ResizeObserver | null = null;
    (async () => {
      try {
        const { echarts } = await import("./echarts-setup");
        if (disposed || !host.current) return;
        const inst = echarts.getInstanceByDom(host.current) ?? echarts.init(host.current, undefined, { renderer: "canvas" });
        chart.current = inst;
        const { option, warnings: w } = specToOption(spec, readChartTheme());
        setWarnings(w);
        inst.setOption(option, { notMerge: true });
        inst.off("click");
        inst.on("click", (p: { dataIndex?: number; seriesName?: string }) => {
          if (typeof p.dataIndex === "number" && p.seriesName !== "_base") clickRef.current(p.dataIndex);
        });
        if (group) {
          inst.group = group;
          echarts.connect(group);
        }
        ro = new ResizeObserver(() => inst.resize());
        ro.observe(host.current);
      } catch (e) {
        if (!disposed) setLoadError(e instanceof Error ? e.message : String(e));
      }
    })();
    return () => {
      disposed = true;
      ro?.disconnect();
      chart.current?.dispose();
      chart.current = null;
    };
  }, [spec, view, themeVersion, group, empty]);

  const columns = useMemo(() => inferColumns(spec.data as Record<string, unknown>[], spec.x ? [spec.x, ...spec.y] : undefined), [spec]);
  const canChart = spec.type !== "table";

  const onKey = (e: KeyboardEvent) => {
    if (e.key === "t" && canChart && !e.metaKey && !e.ctrlKey && !(e.target as HTMLElement).matches("input,textarea,select")) {
      e.preventDefault();
      setView((v) => (v === "chart" ? "table" : "chart"));
    }
  };

  return (
    <figure className={cn("flex flex-col min-w-0 bg-surface", className)} onKeyDown={onKey} tabIndex={-1} aria-label={spec.title}>
      {!bare ? (
        <figcaption className="flex items-start justify-between gap-2 px-3 pt-2">
          <div className="min-w-0">
            <p className="text-title-pane text-primary">{spec.title}</p>
            <div className="flex flex-wrap items-center gap-2 mt-0.5">
              {spec.unit ? <span className="text-meta text-muted">Unit: {spec.unit}</span> : null}
              <CitationList ids={spec.evidence_ids} />
            </div>
          </div>
          {canChart ? (
            <IconButton
              icon={view === "chart" ? "table" : "chart"}
              size="sm"
              label={view === "chart" ? "Show as table (t)" : "Show as chart (t)"}
              onClick={() => setView((v) => (v === "chart" ? "table" : "chart"))}
            />
          ) : null}
        </figcaption>
      ) : null}
      {empty ? (
        <EmptyState title="No data for this chart">The tool returned no rows for the selected scope and time window.</EmptyState>
      ) : view === "table" || !canChart ? (
        <DataTable caption={`${spec.title} data`} columns={columns} rows={spec.data as Record<string, unknown>[]} rowKey={(_, i) => String(i)} pageSize={20} maxHeight={`${Math.max(height, 200)}px`} />
      ) : loadError ? (
        <p className="p-3 text-body text-sev-high-fg">The chart could not be drawn ({loadError}). Switch to the table view to read the values.</p>
      ) : (
        <div ref={host} style={{ height }} className="w-full" role="img" aria-label={`${spec.title}. Press t for a data table.`} />
      )}
      {warnings.length ? <p className="px-3 pb-2 text-meta text-muted">{warnings.join(" ")}</p> : null}
    </figure>
  );
}

/* Convenience wrappers: same frame, fixed type (spec memoised so the chart is not re-initialised every render). */
type Typed = Omit<ChartFrameProps, "spec"> & { spec: Omit<ChartSpec, "type"> };
function typed(type: ChartType, displayName: string) {
  function TypedChart(p: Typed) {
    const spec = useMemo(() => ({ ...p.spec, type }), [p.spec]);
    return <ChartFrame {...p} spec={spec} />;
  }
  TypedChart.displayName = displayName;
  return TypedChart;
}
export const LineChart = typed("line", "LineChart");
export const AreaChart = typed("area", "AreaChart");
export const BarChart = typed("bar", "BarChart");
export const StackedBarChart = typed("stacked_bar", "StackedBarChart");
export const WaterfallChart = typed("waterfall", "WaterfallChart");
export const GanttTimeline = typed("gantt", "GanttTimeline");
