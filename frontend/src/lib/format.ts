/**
 * Number / time formatting. DESIGN §6.5: tabular numbers, units after a thin space,
 * never silently round away precision (callers pass `digits` explicitly when they want rounding).
 */
const THIN = " ";

export function formatNumber(value: number | null | undefined, opts: { digits?: number; unit?: string | null; locale?: string } = {}): string {
  if (value === null || value === undefined || Number.isNaN(value)) return "—";
  const { digits, unit, locale = "en" } = opts;
  const s = new Intl.NumberFormat(locale, digits === undefined ? { maximumFractionDigits: 20 } : { minimumFractionDigits: digits, maximumFractionDigits: digits }).format(value);
  if (!unit) return s;
  if (unit === "%") return `${s}${THIN}%`;
  return `${s}${THIN}${unit}`;
}

/** Format a value of unknown type for table cells. */
export function formatCell(v: unknown): string {
  if (v === null || v === undefined) return "";
  if (typeof v === "number") return formatNumber(v);
  if (typeof v === "boolean") return v ? "true" : "false";
  if (typeof v === "string") return v;
  try {
    return JSON.stringify(v);
  } catch {
    return String(v);
  }
}

export function formatTs(iso: string | null | undefined, opts: { withSeconds?: boolean; utc?: boolean } = {}): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return new Intl.DateTimeFormat("en-GB", {
    year: "numeric",
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: opts.withSeconds ? "2-digit" : undefined,
    timeZone: opts.utc ? "UTC" : undefined,
    hour12: false,
  }).format(d);
}

export function formatDuration(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return "—";
  if (ms < 1000) return `${Math.round(ms)}${THIN}ms`;
  return `${(ms / 1000).toFixed(ms < 10_000 ? 1 : 0)}${THIN}s`;
}

export function truncateMiddle(s: string, max = 16): string {
  if (s.length <= max) return s;
  const half = Math.floor((max - 1) / 2);
  return `${s.slice(0, half)}…${s.slice(-half)}`;
}
