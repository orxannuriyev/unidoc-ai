/**
 * ChartSpec (backend) → ECharts option, following DESIGN §10.1:
 * one y-axis, y gridlines only, 2 px lines, categorical slots in fixed order (≤ 8, then "Other"),
 * thresholds/bands in viz chrome, anomalies as severity glyph shapes, time cursor in ink,
 * forecasts dashed. Text is never drawn in series colour.
 *
 * Data conventions per type (documented for tool authors in frontend/README.md):
 *   line / area / bar / stacked_bar / scatter : rows[x] on the x axis, one series per key in y[]
 *   waterfall : rows[x] = step label, rows[y[0]] = signed delta; a row with total=true (or kind="total") is an absolute bar
 *   gantt     : rows[x] = lane (entity), rows[y[0]] = start ISO, rows[y[1]] = end ISO, optional label / severity / status
 */
import type { ChartAnnotation, ChartSpec, Severity } from "@/lib/api/types";
import type { ChartTheme } from "./chart-theme";

type Opt = Record<string, unknown>;
type Row = Record<string, unknown>;

const SEV_SYMBOL: Record<Severity, string> = {
  critical: "diamond",
  high: "triangle",
  medium: "rect",
  low: "emptyCircle",
};

const ISO_RE = /^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?$/;

export function isTimeAxis(spec: ChartSpec): boolean {
  if (!spec.x) return false;
  const sample = spec.data.slice(0, 5).map((r) => r[spec.x!]);
  return sample.length > 0 && sample.every((v) => typeof v === "string" && ISO_RE.test(v));
}

function num(v: unknown): number | null {
  if (typeof v === "number" && Number.isFinite(v)) return v;
  if (typeof v === "string" && v.trim() !== "" && Number.isFinite(Number(v))) return Number(v);
  return null;
}

function baseOption(spec: ChartSpec, t: ChartTheme, seriesCount: number): Opt {
  const textStyle = { fontFamily: t.fontSans, color: t.textSecondary, fontSize: 11 };
  return {
    animation: false, // motion only answers actions (DESIGN §6.6)
    textStyle,
    aria: { enabled: true, decal: { show: false } },
    grid: { left: 8, right: 16, top: seriesCount >= 2 ? 32 : 16, bottom: 8, containLabel: true },
    legend:
      seriesCount >= 2
        ? { top: 0, left: 0, icon: "rect", itemWidth: 10, itemHeight: 10, textStyle: { color: t.text, fontFamily: t.fontSans, fontSize: 12 } }
        : undefined,
    tooltip: {
      trigger: "axis",
      backgroundColor: t.raised,
      borderColor: t.border,
      borderWidth: 1,
      padding: [6, 8],
      textStyle: { color: t.text, fontFamily: t.fontSans, fontSize: 12 },
      axisPointer: { type: "line", lineStyle: { color: t.cursor, width: 1 } },
      valueFormatter: (v: unknown) => (typeof v === "number" ? `${v.toLocaleString()}${spec.unit ? ` ${spec.unit}` : ""}` : String(v ?? "")),
    },
    color: t.cat,
  };
}

function axes(spec: ChartSpec, t: ChartTheme, opts: { xValue?: boolean } = {}): Opt {
  const time = isTimeAxis(spec);
  const axisLabel = { color: t.textSecondary, fontFamily: t.fontSans, fontSize: 11, hideOverlap: true };
  return {
    xAxis: {
      type: opts.xValue ? "value" : time ? "time" : "category",
      axisLine: { lineStyle: { color: t.axis } },
      axisTick: { lineStyle: { color: t.axis } },
      axisLabel,
      splitLine: { show: false },
      name: opts.xValue ? spec.x ?? undefined : undefined,
      nameTextStyle: { color: t.textSecondary },
    },
    yAxis: {
      type: "value",
      name: spec.unit ?? (spec.y.length === 1 ? spec.y[0] : undefined),
      nameTextStyle: { color: t.textSecondary, fontFamily: t.fontSans, fontSize: 11, align: "left" },
      axisLine: { show: false },
      axisLabel,
      splitLine: { lineStyle: { color: t.grid, width: 1 } },
    },
  };
}

/** Annotation → markLine / markArea / markPoint entries attached to the first series. */
function annotationMarks(spec: ChartSpec, t: ChartTheme) {
  const lines: Opt[] = [];
  const areas: Opt[][] = [];
  const points: Opt[] = [];
  const dashedSeries = new Set<string>();
  const x = spec.x ?? "";

  for (const a of spec.annotations as ChartAnnotation[]) {
    const label = typeof a.label === "string" ? a.label : undefined;
    switch (a.kind) {
      case "threshold": {
        const value = num(a.value ?? a.y);
        if (value !== null)
          lines.push({ yAxis: value, name: label, lineStyle: { color: t.axis, type: [4, 3], width: 1 }, label: { formatter: label ?? String(value), color: t.textSecondary, position: "insideEndTop" } });
        break;
      }
      case "band": {
        const y0 = num(a.from ?? a.y0 ?? a.min);
        const y1 = num(a.to ?? a.y1 ?? a.max);
        const x0 = a.x0 ?? a.start;
        const x1 = a.x1 ?? a.end;
        if (y0 !== null && y1 !== null) areas.push([{ yAxis: y0, name: label, itemStyle: { color: t.band, opacity: 0.6 } }, { yAxis: y1 }]);
        else if (x0 !== undefined && x1 !== undefined) areas.push([{ xAxis: x0, name: label, itemStyle: { color: t.band, opacity: 0.6 } }, { xAxis: x1 }]);
        break;
      }
      case "cursor": {
        const at = a.x ?? a.at ?? a.ts;
        if (at !== undefined) lines.push({ xAxis: at, name: label ?? "Cursor", lineStyle: { color: t.cursor, type: "solid", width: 1.5 }, label: { show: !!label, formatter: label, color: t.text } });
        break;
      }
      case "anomaly": {
        const sev = (typeof a.severity === "string" ? a.severity : "high") as Severity;
        const idx = num(a.index);
        const row = idx !== null ? spec.data[idx] : undefined;
        const xv = a.x ?? (row ? row[x] : undefined);
        const series = typeof a.series === "string" ? a.series : spec.y[0];
        const yv = num(a.y ?? (row && series ? row[series] : undefined));
        if (xv !== undefined && yv !== null)
          points.push({
            coord: [xv, yv],
            name: label ?? `Anomaly (${sev})`,
            symbol: SEV_SYMBOL[sev] ?? "diamond",
            symbolSize: 11,
            itemStyle: { color: sev === "low" ? t.surface : t.severity[sev], borderColor: sev === "low" ? t.severity.low : t.surface, borderWidth: 2 },
            label: { show: false },
          });
        break;
      }
      case "forecast": {
        if (typeof a.series === "string") dashedSeries.add(a.series);
        break;
      }
    }
  }
  return { lines, areas, points, dashedSeries };
}

/** Fold series beyond 8 into "Other" is the caller's job server-side; here we cap colours and warn. */
export function specToOption(spec: ChartSpec, t: ChartTheme): { option: Opt; warnings: string[] } {
  const warnings: string[] = [];
  const x = spec.x ?? "";
  const rows = spec.data as Row[];
  if (spec.y.length > 8) warnings.push(`Only the first 8 of ${spec.y.length} series are drawn; fold the rest into "Other" server-side.`);
  const ys = spec.y.slice(0, 8);
  const marks = annotationMarks(spec, t);
  const time = isTimeAxis(spec);

  const attachMarks = (s: Opt, i: number): Opt =>
    i === 0
      ? {
          ...s,
          markLine: marks.lines.length ? { symbol: "none", silent: true, data: marks.lines } : undefined,
          markArea: marks.areas.length ? { silent: true, data: marks.areas, label: { color: t.textSecondary } } : undefined,
          markPoint: marks.points.length ? { data: marks.points } : undefined,
        }
      : s;

  const pairs = (key: string) => rows.map((r) => (time ? [r[x], num(r[key])] : num(r[key])));
  const categories = time ? undefined : rows.map((r) => String(r[x] ?? ""));

  switch (spec.type) {
    case "line":
    case "area": {
      const stackArea = spec.type === "area" && ys.length > 1;
      const series = ys.map((key, i) =>
        attachMarks(
          {
            type: "line",
            name: key,
            data: pairs(key),
            showSymbol: rows.length <= 40,
            symbolSize: 8,
            sampling: rows.length > 2000 ? "lttb" : undefined,
            lineStyle: { width: 2, type: marks.dashedSeries.has(key) ? [5, 3] : "solid" },
            areaStyle: spec.type === "area" ? { opacity: stackArea ? 0.55 : 0.18 } : undefined,
            stack: stackArea ? "total" : undefined,
            connectNulls: false,
          },
          i,
        ),
      );
      const ax = axes(spec, t);
      if (categories) (ax.xAxis as Opt).data = categories;
      (ax.xAxis as Opt).boundaryGap = false;
      return { option: { ...baseOption(spec, t, ys.length), ...ax, series }, warnings };
    }
    case "bar":
    case "stacked_bar": {
      const series = ys.map((key, i) =>
        attachMarks(
          {
            type: "bar",
            name: key,
            data: pairs(key),
            stack: spec.type === "stacked_bar" ? "total" : undefined,
            barMaxWidth: 32,
            // 2 px surface gap between adjacent bars / segments; 2 px rounded data end (DESIGN §10.1)
            itemStyle: { borderColor: t.surface, borderWidth: spec.type === "stacked_bar" ? 1 : 0, borderRadius: spec.type === "stacked_bar" ? 0 : [2, 2, 0, 0] },
          },
          i,
        ),
      );
      const ax = axes(spec, t);
      if (categories) (ax.xAxis as Opt).data = categories;
      return { option: { ...baseOption(spec, t, ys.length), ...ax, series }, warnings };
    }
    case "scatter": {
      const series = ys.map((key, i) =>
        attachMarks(
          {
            type: "scatter",
            name: key,
            data: rows.map((r) => [num(r[x]) ?? r[x], num(r[key])]),
            symbolSize: 8,
            itemStyle: { borderColor: t.surface, borderWidth: 2 },
          },
          i,
        ),
      );
      if (ys.length > 3) warnings.push("Scatter colours stay distinguishable for at most 3 series (DESIGN §6.4).");
      const xNumeric = rows.every((r) => num(r[x]) !== null);
      const ax = axes(spec, t, { xValue: xNumeric });
      if (!xNumeric && categories) (ax.xAxis as Opt).data = categories;
      return { option: { ...baseOption(spec, t, ys.length), ...ax, tooltip: { ...(baseOption(spec, t, 1).tooltip as Opt), trigger: "item" }, series }, warnings };
    }
    case "waterfall": {
      const key = ys[0] ?? "value";
      let running = 0;
      const base: (number | string)[] = [];
      const up: (number | string)[] = [];
      const down: (number | string)[] = [];
      const total: (number | string)[] = [];
      for (const r of rows) {
        const v = num(r[key]) ?? 0;
        const isTotal = r.total === true || r.kind === "total";
        if (isTotal) {
          running = v;
          base.push(0);
          total.push(v);
          up.push("-");
          down.push("-");
        } else if (v >= 0) {
          base.push(running);
          up.push(v);
          down.push("-");
          total.push("-");
          running += v;
        } else {
          running += v;
          base.push(running);
          down.push(-v);
          up.push("-");
          total.push("-");
        }
      }
      const ax = axes(spec, t);
      (ax.xAxis as Opt).data = rows.map((r) => String(r[x] ?? ""));
      const bar = (name: string, data: (number | string)[], color: string) => ({
        type: "bar",
        name,
        stack: "wf",
        data,
        barMaxWidth: 40,
        itemStyle: { color, borderRadius: [2, 2, 0, 0] },
      });
      return {
        option: {
          ...baseOption(spec, t, 3),
          ...ax,
          tooltip: { ...(baseOption(spec, t, 1).tooltip as Opt), trigger: "item" },
          series: [
            { type: "bar", stack: "wf", data: base, itemStyle: { color: "transparent" }, emphasis: { disabled: true }, tooltip: { show: false }, silent: true, name: "_base" },
            bar("Total", total, t.neutral),
            bar("Increase", up, t.cat[0]!),
            bar("Decrease", down, t.cat[2]!),
          ],
          legend: { top: 0, left: 0, data: ["Total", "Increase", "Decrease"], icon: "rect", itemWidth: 10, itemHeight: 10, textStyle: { color: t.text, fontFamily: t.fontSans, fontSize: 12 } },
        },
        warnings,
      };
    }
    case "gantt": {
      const laneKey = x || "lane";
      const startKey = ys[0] ?? "start";
      const endKey = ys[1] ?? "end";
      const lanes = Array.from(new Set(rows.map((r) => String(r[laneKey] ?? ""))));
      const data = rows.map((r, i) => {
        const sev = r.severity as Severity | undefined;
        const status = r.status as keyof ChartTheme["evidence"] | undefined;
        return {
          value: [lanes.indexOf(String(r[laneKey] ?? "")), r[startKey], r[endKey] ?? r[startKey], i],
          name: String(r.label ?? r[laneKey] ?? ""),
          itemStyle: { color: sev ? t.severity[sev] : t.neutral, borderType: status === "inferred" ? "dashed" : status === "insufficient_evidence" ? "dotted" : "solid" },
        };
      });
      return {
        option: {
          ...baseOption(spec, t, 1),
          tooltip: {
            ...(baseOption(spec, t, 1).tooltip as Opt),
            trigger: "item",
            formatter: (p: { name: string; value: unknown[] }) => `${p.name}<br/>${String(p.value[1])} – ${String(p.value[2])}`,
          },
          grid: { left: 8, right: 16, top: 8, bottom: 8, containLabel: true },
          xAxis: { type: "time", axisLine: { lineStyle: { color: t.axis } }, axisLabel: { color: t.textSecondary, fontSize: 11, hideOverlap: true }, splitLine: { show: true, lineStyle: { color: t.grid } } },
          yAxis: { type: "category", data: lanes, inverse: true, axisLine: { lineStyle: { color: t.axis } }, axisLabel: { color: t.text, fontSize: 12 }, splitLine: { show: false } },
          series: [
            {
              type: "custom",
              name: spec.title,
              encode: { x: [1, 2], y: 0 },
              data,
              renderItem: (_params: unknown, api: GanttApi) => {
                const lane = api.value(0);
                const [sx = 0, sy = 0] = api.coord([api.value(1), lane]);
                const [ex = 0] = api.coord([api.value(2), lane]);
                const h = Math.min(14, (api.size([0, 1])[1] ?? 20) * 0.5);
                const w = Math.max(ex - sx, 3); // point events stay visible
                return {
                  type: "rect",
                  shape: { x: sx, y: sy - h / 2, width: w, height: h, r: 2 },
                  style: api.style(),
                };
              },
            },
          ],
        },
        warnings,
      };
    }
    case "table":
    default:
      return { option: {}, warnings };
  }
}

interface GanttApi {
  value: (dim: number) => number | string;
  coord: (v: (number | string)[]) => number[];
  size: (v: number[]) => number[];
  style: () => Record<string, unknown>;
}
