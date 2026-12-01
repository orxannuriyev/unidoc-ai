/**
 * UniDocAI mark — "Disconnected data. Connected intelligence.": scattered data points (top) flow into a "U"
 * whose two ends are connected nodes (unified data), with a spark for AI. Pure SVG, light and dark backgrounds.
 */
import { useId } from "react";

export const BRAND = "UniDocAI";
export const SLOGAN = "Disconnected data. Connected intelligence.";

export function LogoMark({ size = 36, className }: { size?: number; className?: string }) {
  const id = useId().replace(/:/g, "");
  return (
    <svg width={size} height={size} viewBox="0 0 48 48" role="img" aria-label={BRAND} className={className}>
      <defs>
        <linearGradient id={`g${id}`} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#3B82F6" />
          <stop offset="1" stopColor="#6366F1" />
        </linearGradient>
      </defs>
      <rect x="1" y="1" width="46" height="46" rx="13" fill={`url(#g${id})`} />
      {/* the U: two data sources joined into one */}
      <path d="M14.5 15v10.5a9.5 9.5 0 0 0 19 0V15" fill="none" stroke="#fff" strokeWidth="3.2" strokeLinecap="round" />
      <circle cx="14.5" cy="13.5" r="3.3" fill="#fff" />
      <circle cx="33.5" cy="13.5" r="3.3" fill="#fff" />
      {/* disconnected data flowing in */}
      <circle cx="24" cy="12" r="1.5" fill="#fff" opacity="0.55" />
      <circle cx="24" cy="18" r="1.9" fill="#fff" opacity="0.75" />
      <circle cx="24" cy="24.5" r="2.4" fill="#fff" />
      {/* AI spark */}
      <path d="M39.5 5.5l1 2.4 2.4 1-2.4 1-1 2.4-1-2.4-2.4-1 2.4-1Z" fill="#A5F3FC" />
    </svg>
  );
}

export function Wordmark({ className }: { className?: string }) {
  return (
    <span className={className}>
      Uni<span className="font-extrabold">Doc</span>
      <span className="ml-0.5 bg-gradient-to-r from-[#2563EB] to-[#6366F1] bg-clip-text text-transparent">AI</span>
    </span>
  );
}
