/**
 * Status glyphs — the redundant shape channel of DESIGN §6.1 (hue + shape + text, never colour alone).
 * Severity: critical ◆, high ▲, medium ■, low ○ (normal = no glyph).
 * Evidence: verified ● filled disc, inferred ◐ half disc, insufficient ○ hollow ring.
 * Glyphs are drawn in SVG so forced-colors mode keeps their shapes.
 */
import type { FindingStatus, Severity } from "@/lib/api/types";

interface GlyphBase {
  size?: number;
  /** Accessible label; omit only when adjacent text already states the status. */
  label?: string;
  className?: string;
}

const SEV_COLOR: Record<Severity, string> = {
  critical: "var(--nx-severity-critical-glyph)",
  high: "var(--nx-severity-high-glyph)",
  medium: "var(--nx-severity-medium-glyph)",
  low: "var(--nx-severity-low-glyph)",
};

export function SeverityGlyph({ severity, size = 12, label, className }: GlyphBase & { severity: Severity }) {
  const c = SEV_COLOR[severity];
  const a11y = label ? { role: "img" as const, "aria-label": label } : { "aria-hidden": true as const };
  return (
    <svg width={size} height={size} viewBox="0 0 12 12" className={className} {...a11y} style={{ flex: "none" }}>
      {severity === "critical" && <path d="M6 0.8 11.2 6 6 11.2 0.8 6z" fill={c} />}
      {severity === "high" && <path d="M6 1 11.4 10.8H0.6z" fill={c} />}
      {severity === "medium" && <rect x="1.5" y="1.5" width="9" height="9" fill={c} />}
      {severity === "low" && <circle cx="6" cy="6" r="4.2" fill="none" stroke={c} strokeWidth="1.6" />}
    </svg>
  );
}

const EV_COLOR: Record<FindingStatus, string> = {
  verified: "var(--nx-evidence-verified-glyph)",
  inferred: "var(--nx-evidence-inferred-glyph)",
  insufficient_evidence: "var(--nx-evidence-insufficient-glyph)",
};

export function EvidenceGlyph({ status, size = 12, label, className }: GlyphBase & { status: FindingStatus }) {
  const c = EV_COLOR[status];
  const a11y = label ? { role: "img" as const, "aria-label": label } : { "aria-hidden": true as const };
  return (
    <svg width={size} height={size} viewBox="0 0 12 12" className={className} {...a11y} style={{ flex: "none" }}>
      {status === "verified" && <circle cx="6" cy="6" r="5" fill={c} />}
      {status === "inferred" && (
        <>
          <circle cx="6" cy="6" r="4.4" fill="none" stroke={c} strokeWidth="1.4" />
          <path d="M6 1.6a4.4 4.4 0 0 0 0 8.8z" fill={c} />
        </>
      )}
      {status === "insufficient_evidence" && <circle cx="6" cy="6" r="4.4" fill="none" stroke={c} strokeWidth="1.4" strokeDasharray="1.2 1.6" />}
    </svg>
  );
}

/** Line-grammar stroke sample (used in legends): solid / dashed / dotted. */
export function StrokeSample({ status, width = 24 }: { status: FindingStatus; width?: number }) {
  const dash = status === "verified" ? undefined : status === "inferred" ? "5 3" : "1 3";
  return (
    <svg width={width} height="8" viewBox={`0 0 ${width} 8`} aria-hidden style={{ flex: "none" }}>
      <line x1="0" y1="4" x2={width} y2="4" stroke={EV_COLOR[status]} strokeWidth="2" strokeDasharray={dash} strokeLinecap={status === "insufficient_evidence" ? "round" : "butt"} />
    </svg>
  );
}
