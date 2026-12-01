"use client";

import { useTx } from "@/lib/i18n";
/**
 * Readout / ReadoutStrip (DESIGN §7.4-1, §9): one continuous strip of KPI numbers separated by rules —
 * not KPI cards. Each readout: value + unit, delta in words, coverage tick, and a disclosure with the
 * formula, inputs and coverage ("every number has a way down"). Missing inputs → "Not computable", never an estimate.
 */
import type { ReactNode } from "react";
import { cn } from "@/lib/cn";
import { formatNumber } from "@/lib/format";
import { Popover } from "./Popover";
import { FormulaBlock } from "./CodeBlock";

export interface ReadoutCoverage {
  /** 0..1 share of the scope/time that had the required inputs */
  ratio?: number | null;
  /** plain-language description from the backend, e.g. "18 of 21 lines have ideal cycle time" */
  note?: string | null;
}

export interface ReadoutProps {
  label: string;
  value: number | null | undefined;
  unit?: string | null;
  digits?: number;
  /** delta vs the previous window, already computed by the backend */
  delta?: { value: number; unit?: string | null; text?: string; better?: "up" | "down" | null } | null;
  formula?: string | null;
  inputs?: Record<string, unknown> | null;
  coverage?: ReadoutCoverage | null;
  /** inputs that are missing → not computable */
  missingInputs?: string[] | null;
  /** evidence chips (rendered by caller, e.g. <CitationChip/>) */
  evidence?: ReactNode;
  sparkline?: ReactNode;
  hero?: boolean;
  className?: string;
}

function CoverageTick({ ratio }: { ratio: number }) {
  const pct = Math.max(0, Math.min(1, ratio));
  const partial = pct < 0.999;
  return (
    <span className="inline-flex items-center gap-1 text-meta text-muted" title={`Coverage ${Math.round(pct * 100)} %`}>
      <svg width="24" height="6" viewBox="0 0 24 6" aria-hidden>
        <rect x="0" y="1" width="24" height="4" fill="var(--nx-viz-band)" />
        <rect x="0" y="1" width={24 * pct} height="4" fill={partial ? "var(--nx-severity-medium-glyph)" : "var(--nx-viz-neutral)"} />
      </svg>
      <span className="tnum">{Math.round(pct * 100)}&thinsp;%</span>
      <span className="sr-only">coverage{partial ? ", partial" : ""}</span>
    </span>
  );
}

export function Readout({ label, value, unit, digits, delta, formula, inputs, coverage, missingInputs, evidence, sparkline, hero, className }: ReadoutProps) {
  const tx = useTx();
  const notComputable = (missingInputs && missingInputs.length > 0) || value === null || value === undefined;
  const hasDetail = !!(formula || (inputs && Object.keys(inputs).length) || coverage?.note || missingInputs?.length);

  return (
    <div className={cn("flex flex-col gap-1 min-w-0 px-4 py-3 bg-surface", className)}>
      <div className="flex items-center gap-2 text-label text-secondary">
        <span className="truncate">{label}</span>
        {hasDetail ? (
          <Popover
            label={`How ${label} is calculated`}
            hover
            trigger={(p) => (
              <button type="button" {...p} className="text-meta text-accent-fg underline decoration-dotted underline-offset-2 hover:decoration-solid">
                {tx("Formula", "Düstur")}
              </button>
            )}
          >
            <div className="flex flex-col gap-2">
              <p className="text-label text-secondary">{label}</p>
              {formula ? <FormulaBlock formula={formula} /> : null}
              {inputs && Object.keys(inputs).length ? (
                <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 type-dense">
                  {Object.entries(inputs).map(([k, v]) => (
                    <div key={k} className="contents">
                      <dt className="text-secondary font-mono text-locator">{k}</dt>
                      <dd className="text-right tnum">{typeof v === "number" ? formatNumber(v) : String(v)}</dd>
                    </div>
                  ))}
                </dl>
              ) : null}
              {coverage?.note ? <p className="text-meta text-muted">{coverage.note}</p> : null}
              {missingInputs?.length ? <p className="text-meta text-sev-medium-fg">Missing inputs: {missingInputs.join(", ")}</p> : null}
            </div>
          </Popover>
        ) : null}
      </div>
      {notComputable ? (
        <p className="text-body text-secondary min-h-10 flex items-center">
          {tx("Not computable", "Hesablana bilmir")}{missingInputs?.length ? <>: {tx("needs", "lazımdır")}&nbsp;<em>{missingInputs.join(", ")}</em></> : null}
        </p>
      ) : (
        <p className={cn(hero ? "type-readout-xl" : "type-readout", "text-primary whitespace-nowrap")}>
          {formatNumber(value, { digits })}
          {unit ? <span className="text-secondary font-normal" style={{ fontSize: "0.5em" }}>&thinsp;{unit}</span> : null}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 min-h-4">
        {delta && !notComputable ? (
          <span className="text-meta text-secondary tnum">
            <span aria-hidden>{delta.value > 0 ? "▴" : delta.value < 0 ? "▾" : "–"}</span>{" "}
            {delta.text ?? `${delta.value > 0 ? "+" : ""}${formatNumber(delta.value, { unit: delta.unit ?? undefined })} vs prior window`}
          </span>
        ) : null}
        {coverage?.ratio !== undefined && coverage?.ratio !== null ? <CoverageTick ratio={coverage.ratio} /> : null}
        {evidence}
      </div>
      {sparkline}
    </div>
  );
}

/** Continuous strip: readouts separated by 1 px rules; scrolls horizontally inside itself on narrow screens. */
export function ReadoutStrip({ children, className, label = "Key figures" }: { children: ReactNode; className?: string; label?: string }) {
  return (
    <div role="group" aria-label={label} className={cn("grid grid-cols-2 md:flex md:overflow-x-auto gap-px bg-line border-b border-line", className)}>
      {children}
    </div>
  );
}

/** Neutral sparkline (viz-neutral), abnormal points get the severity glyph colour. Pure SVG. */
export function Sparkline({ values, width = 120, height = 24, abnormal = [] }: { values: (number | null)[]; width?: number; height?: number; abnormal?: number[] }) {
  const nums = values.filter((v): v is number => v !== null);
  if (nums.length < 2) return <span className="text-meta text-muted">No trend data</span>;
  const min = Math.min(...nums);
  const max = Math.max(...nums);
  const span = max - min || 1;
  const x = (i: number) => (i / (values.length - 1)) * (width - 2) + 1;
  const y = (v: number) => height - 2 - ((v - min) / span) * (height - 4);
  let d = "";
  values.forEach((v, i) => {
    if (v === null) return;
    d += `${d && values[i - 1] !== null ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`;
  });
  return (
    <svg width={width} height={height} viewBox={`0 0 ${width} ${height}`} aria-hidden className="block">
      <path d={d} fill="none" stroke="var(--nx-viz-neutral)" strokeWidth="1.5" />
      {abnormal.map((i) => {
        const v = values[i];
        if (v === null || v === undefined) return null;
        return <path key={i} d={`M${x(i)},${y(v) - 3.5}L${x(i) + 3.5},${y(v)}L${x(i)},${y(v) + 3.5}L${x(i) - 3.5},${y(v)}Z`} fill="var(--nx-severity-critical-glyph)" />;
      })}
    </svg>
  );
}
