/** Reads viz tokens from CSS custom properties so charts follow the active theme (DESIGN §14). */
export interface ChartTheme {
  cat: string[];
  neutral: string;
  grid: string;
  axis: string;
  cursor: string;
  band: string;
  text: string;
  textSecondary: string;
  textMuted: string;
  surface: string;
  raised: string;
  border: string;
  fontSans: string;
  severity: Record<"critical" | "high" | "medium" | "low", string>;
  evidence: Record<"verified" | "inferred" | "insufficient_evidence", string>;
}

export function readChartTheme(el: Element = document.documentElement): ChartTheme {
  const cs = getComputedStyle(el);
  const v = (name: string) => cs.getPropertyValue(name).trim();
  return {
    cat: [1, 2, 3, 4, 5, 6, 7, 8].map((i) => v(`--nx-viz-cat-${i}`)),
    neutral: v("--nx-viz-neutral"),
    grid: v("--nx-viz-grid"),
    axis: v("--nx-viz-axis"),
    cursor: v("--nx-viz-cursor"),
    band: v("--nx-viz-band"),
    text: v("--nx-text-primary"),
    textSecondary: v("--nx-text-secondary"),
    textMuted: v("--nx-text-muted"),
    surface: v("--nx-bg-surface"),
    raised: v("--nx-bg-raised"),
    border: v("--nx-border-default"),
    fontSans: v("--nx-font-sans") || "sans-serif",
    severity: {
      critical: v("--nx-severity-critical-glyph"),
      high: v("--nx-severity-high-glyph"),
      medium: v("--nx-severity-medium-glyph"),
      low: v("--nx-severity-low-glyph"),
    },
    evidence: {
      verified: v("--nx-evidence-verified-glyph"),
      inferred: v("--nx-evidence-inferred-glyph"),
      insufficient_evidence: v("--nx-evidence-insufficient-glyph"),
    },
  };
}
