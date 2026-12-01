/**
 * NexusFactory mark: an industrial hex nut (the factory) holding a small connected-data network (the nexus),
 * with a spark for AI. Pure SVG, scales cleanly, works on light and dark backgrounds.
 */
import { useId } from "react";

export function LogoMark({ size = 36, className }: { size?: number; className?: string }) {
  const id = useId().replace(/:/g, "");
  return (
    <svg width={size} height={size} viewBox="0 0 48 48" role="img" aria-label="NexusFactory" className={className}>
      <defs>
        <linearGradient id={`g${id}`} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#3B82F6" />
          <stop offset="1" stopColor="#6366F1" />
        </linearGradient>
      </defs>
      <rect x="1" y="1" width="46" height="46" rx="13" fill={`url(#g${id})`} />
      {/* hex nut */}
      <path d="M24 9.5 36.6 16.75v14.5L24 38.5 11.4 31.25v-14.5Z" fill="none" stroke="#fff" strokeWidth="2.6" strokeLinejoin="round" />
      {/* data network */}
      <g stroke="#fff" strokeWidth="2" strokeLinecap="round" opacity="0.95">
        <path d="M24 24 18 20.5M24 24l6-3.5M24 24v7" />
      </g>
      <circle cx="24" cy="24" r="3.4" fill="#fff" />
      <circle cx="18" cy="20.5" r="2.1" fill="#fff" />
      <circle cx="30" cy="20.5" r="2.1" fill="#fff" />
      <circle cx="24" cy="31" r="2.1" fill="#fff" />
      {/* AI spark */}
      <path d="M38.5 6.5l1.1 2.6 2.6 1.1-2.6 1.1-1.1 2.6-1.1-2.6-2.6-1.1 2.6-1.1Z" fill="#A5F3FC" />
    </svg>
  );
}

export function Wordmark({ className }: { className?: string }) {
  return (
    <span className={className}>
      Nexus<span className="font-extrabold">Factory</span>
      <span className="ml-0.5 bg-gradient-to-r from-[#2563EB] to-[#6366F1] bg-clip-text text-transparent">AI</span>
    </span>
  );
}
