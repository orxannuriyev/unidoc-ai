/**
 * UniDocAI mark — "Disconnected data. Connected intelligence.": a gradient "U" (unified) holding a glowing
 * cyan core (the intelligence), with scattered data points dropping into it. Pure SVG, light and dark.
 */
import { useId } from "react";

export const BRAND = "UniDocAI";
export const SLOGAN = "Disconnected data. Connected intelligence.";

export function LogoMark({ size = 36, className, animated = false }: { size?: number; className?: string; animated?: boolean }) {
  const id = useId().replace(/:/g, "");
  return (
    <svg width={size} height={size} viewBox="0 0 48 48" role="img" aria-label={BRAND} className={`${animated ? "nx-logo-live " : ""}${className ?? ""}`} overflow="visible">
      <defs>
        <linearGradient id={`u${id}`} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#3B82F6" />
          <stop offset=".55" stopColor="#4F46E5" />
          <stop offset="1" stopColor="#8B5CF6" />
        </linearGradient>
        <radialGradient id={`g${id}`}>
          <stop offset="0" stopColor="#22D3EE" stopOpacity=".55" />
          <stop offset="1" stopColor="#22D3EE" stopOpacity="0" />
        </radialGradient>
      </defs>
      <path d="M13.5 14v12.5a10.5 10.5 0 0 0 21 0V14" fill="none" stroke={`url(#u${id})`} strokeWidth="9" strokeLinecap="round" />
      <path d="M11 14v12.2" fill="none" stroke="#fff" strokeOpacity=".28" strokeWidth="1.6" strokeLinecap="round" />
      <circle className="nx-logo-glow" cx="24" cy="16" r="7.5" fill={`url(#g${id})`} />
      <circle className="nx-logo-core" cx="24" cy="16" r="3.6" fill="#22D3EE" />
      <circle cx="24" cy="16" r="1.5" fill="#fff" />
      <circle className="nx-logo-drop nx-d1" cx="19.5" cy="5.5" r="1.4" fill="#6366F1" opacity=".45" />
      <circle className="nx-logo-drop nx-d2" cx="28.5" cy="6.5" r="1.1" fill="#3B82F6" opacity=".45" />
      <circle className="nx-logo-drop nx-d3" cx="24" cy="8.6" r="1.6" fill="#22D3EE" opacity=".75" />
    </svg>
  );
}

export function Wordmark({ className }: { className?: string }) {
  return (
    <span className={className}>
      UniDoc
      <span className="ml-0.5 bg-gradient-to-r from-[#3B82F6] to-[#8B5CF6] bg-clip-text text-transparent">AI</span>
    </span>
  );
}
