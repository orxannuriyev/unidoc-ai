/**
 * Global time window expressions (DESIGN §7.2): PI-style relative expressions operators know.
 *   t          today 00:00          y          yesterday 00:00          *          now
 *   *-8h       now minus 8 hours    t-7d       today minus 7 days       y+6h       yesterday 06:00
 *   2026-11-29 / 2026-11-29T14:20 (ISO, local time unless it carries a zone)
 * A window is "<start>..<end>" (e.g. "y..t", "*-8h..*"). The URL stores the raw expression (?win=).
 */
export interface ResolvedWindow {
  expr: string;
  start: Date;
  end: Date;
}

const UNIT_MS: Record<string, number> = { s: 1e3, m: 6e4, h: 36e5, d: 864e5, w: 6048e5 };

export function parseTimeExpr(expr: string, now: Date = new Date()): Date | null {
  const e = expr.trim();
  if (!e) return null;
  const m = /^(\*|t|y)\s*(?:([+-])\s*(\d+(?:\.\d+)?)\s*([smhdw]))?$/i.exec(e);
  if (m) {
    const base = new Date(now);
    const anchor = m[1]!.toLowerCase();
    if (anchor !== "*") {
      base.setHours(0, 0, 0, 0);
      if (anchor === "y") base.setDate(base.getDate() - 1);
    }
    if (m[2] && m[3] && m[4]) {
      const delta = Number(m[3]) * UNIT_MS[m[4].toLowerCase()]!;
      base.setTime(base.getTime() + (m[2] === "-" ? -delta : delta));
    }
    return base;
  }
  if (/^\d{4}-\d{2}-\d{2}/.test(e)) {
    const d = new Date(e.length === 10 ? `${e}T00:00:00` : e);
    return Number.isNaN(d.getTime()) ? null : d;
  }
  return null;
}

export function parseWindow(expr: string, now: Date = new Date()): ResolvedWindow | { error: string } {
  const parts = expr.split("..");
  if (parts.length !== 2) return { error: 'Use "start..end", for example "y..t" or "*-8h..*".' };
  const start = parseTimeExpr(parts[0]!, now);
  const end = parseTimeExpr(parts[1]!, now);
  if (!start) return { error: `"${parts[0]}" is not a time. Try t, y, *-8h, t-7d or an ISO date.` };
  if (!end) return { error: `"${parts[1]}" is not a time. Try t, y, *-8h, t-7d or an ISO date.` };
  if (end <= start) return { error: "The end must be after the start." };
  return { expr, start, end };
}

export const WINDOW_PRESETS: { expr: string; label: string }[] = [
  { expr: "*-8h..*", label: "Last 8 hours" },
  { expr: "y..t", label: "Yesterday" },
  { expr: "t-7d..*", label: "Last 7 days" },
  { expr: "t-30d..*", label: "Last 30 days" },
  { expr: "t-90d..*", label: "Last 90 days" },
];

export const DEFAULT_WINDOW = "t-30d..*";

const PRESET_AZ: Record<string, string> = {
  "Last 8 hours": "Son 8 saat", Yesterday: "Dünən", "Last 7 days": "Son 7 gün", "Last 30 days": "Son 30 gün", "Last 90 days": "Son 90 gün",
};
/** Preset label in the UI language (falls back to the raw expression). */
export function presetLabel(expr: string, lang: "en" | "az"): string {
  const p = WINDOW_PRESETS.find((x) => x.expr === expr);
  if (!p) return expr;
  return lang === "az" ? PRESET_AZ[p.label] ?? p.label : p.label;
}
