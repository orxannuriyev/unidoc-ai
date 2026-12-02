"use client";

/**
 * Animated architecture picture for "How it works": sources stream through reading / quality gates into one
 * model + knowledge graph, a question goes in and a verified answer comes out. Pure SVG + SMIL (no JS per frame);
 * the zone of the selected step is highlighted. Hidden for reduced motion users? — no: animation is simply paused.
 */
import { cn } from "@/lib/cn";

type Zone = "sources" | "gates" | "core" | "question" | "answer";

const ZONE_OF: Record<string, Zone> = {
  sources: "sources", read: "gates", quality: "gates", model: "core",
  question: "question", understand: "core", compute: "core", verify: "core", answer: "answer",
};

const SOURCES = ["Excel / CSV", "PDF", "1C", "SAP", "SQL", "API"];

export function FlowHero({ active, labels }: { active: string; labels: { sources: string; gates: [string, string]; core: [string, string]; question: string; answer: string } }) {
  const zone = ZONE_OF[active] ?? "core";
  const on = (z: Zone) => zone === z;
  const ys = SOURCES.map((_, i) => 62 + i * 56);
  const srcPath = (y: number) => `M196 ${y} C 290 ${y}, 330 200, 418 200`;
  const qPath = "M790 112 C 700 112, 660 170, 580 182";
  const aPath = "M580 218 C 660 230, 700 290, 806 290";

  return (
    <div className="nx-how-hero relative overflow-hidden rounded-[22px] border border-line-subtle bg-surface text-primary">
      <div aria-hidden className="nx-how-grid pointer-events-none absolute inset-0" />
      <svg viewBox="0 0 1000 400" className="relative block h-auto w-full" role="img" aria-label="UniDocAI data flow">
        <defs>
          <linearGradient id="hw-line" x1="0" x2="1">
            <stop offset="0%" stopColor="var(--nx-accent-fill)" stopOpacity="0.15" />
            <stop offset="100%" stopColor="var(--nx-accent-fill)" stopOpacity="0.75" />
          </linearGradient>
          <linearGradient id="hw-ans" x1="0" x2="1">
            <stop offset="0%" stopColor="#22c55e" stopOpacity="0.8" />
            <stop offset="100%" stopColor="#22c55e" stopOpacity="0.2" />
          </linearGradient>
          <radialGradient id="hw-core" cx="50%" cy="45%" r="60%">
            <stop offset="0%" stopColor="#60a5fa" />
            <stop offset="70%" stopColor="var(--nx-accent-fill)" />
            <stop offset="100%" stopColor="#1e3a8a" />
          </radialGradient>
          <filter id="hw-glow" x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur stdDeviation="6" /></filter>
          {ys.map((y, i) => <path key={i} id={`hw-s${i}`} d={srcPath(y)} />)}
          <path id="hw-q" d={qPath} />
          <path id="hw-a" d={aPath} />
        </defs>

        {/* source -> core streams */}
        <g className={cn("transition-opacity duration-500", on("sources") || on("gates") ? "opacity-100" : "opacity-60")}>
          {ys.map((y, i) => (
            <g key={i}>
              <path d={srcPath(y)} fill="none" stroke="url(#hw-line)" strokeWidth={on("sources") ? 3 : 2} className="nx-how-dash" />
              {[0, 1].map((k) => (
                <circle key={k} r={on("sources") || on("gates") ? 5 : 4} fill={k ? "#22d3ee" : "var(--nx-accent-fill)"}>
                  <animateMotion dur={`${2.6 + (i % 3) * 0.35}s`} begin={`${i * 0.37 + k * 1.3}s`} repeatCount="indefinite" rotate="auto">
                    <mpath href={`#hw-s${i}`} />
                  </animateMotion>
                </circle>
              ))}
            </g>
          ))}
        </g>

        {/* source chips */}
        {SOURCES.map((s, i) => (
          <g key={s} transform={`translate(46 ${ys[i]! - 18})`}><g className="nx-how-chip" style={{ animationDelay: `${i * 90}ms` }}>
            <rect width="150" height="36" rx="12" fill="var(--nx-bg-surface, #fff)" stroke={on("sources") ? "var(--nx-accent-fill)" : "rgba(100,116,139,0.35)"} strokeWidth={on("sources") ? 2 : 1} />
            <circle cx="20" cy="18" r="5" fill={["#16a34a", "#dc2626", "#f59e0b", "#2563eb", "#7c3aed", "#0891b2"][i]}>
              <animate attributeName="r" values="4;6;4" dur="2s" begin={`${i * 0.3}s`} repeatCount="indefinite" />
            </circle>
            <text x="34" y="23" fontSize="14" fontWeight="600" fill="currentColor">{s}</text>
          </g></g>
        ))}

        {/* reading + quality gates */}
        <g className={cn("transition-opacity duration-500", on("gates") ? "opacity-100" : "opacity-75")}>
          <rect x="300" y="70" width="34" height="260" rx="17" fill="var(--nx-accent-fill)" opacity={on("gates") ? 0.16 : 0.08} />
          <rect x="300" y="70" width="34" height="260" rx="17" fill="none" stroke="var(--nx-accent-fill)" strokeOpacity="0.45" strokeDasharray="4 6" className="nx-how-dash-slow" />
          <rect x="300" y="70" width="34" height="40" rx="17" fill="var(--nx-accent-fill)" opacity="0.25">
            <animate attributeName="y" values="70;290;70" dur="4s" repeatCount="indefinite" />
          </rect>
          <text x="317" y="56" textAnchor="middle" fontSize="12.5" fontWeight="600" fill="currentColor" className="opacity-80">{labels.gates[0]}</text>
          <text x="317" y="352" textAnchor="middle" fontSize="12.5" fontWeight="600" fill="currentColor" className="opacity-80">{labels.gates[1]}</text>
        </g>

        {/* core: one model + knowledge graph */}
        <g transform="translate(500 200)">
          <circle r="104" fill="var(--nx-accent-fill)" opacity={on("core") ? 0.22 : 0.1} filter="url(#hw-glow)">
            <animate attributeName="r" values="96;110;96" dur="3.2s" repeatCount="indefinite" />
          </circle>
          <g>
            <circle r="92" fill="none" stroke="var(--nx-accent-fill)" strokeOpacity="0.35" strokeDasharray="3 9" />
            <animateTransform attributeName="transform" type="rotate" from="0" to="360" dur={on("core") ? "10s" : "28s"} repeatCount="indefinite" />
          </g>
          <g>
            <circle r="74" fill="none" stroke="#22d3ee" strokeOpacity="0.5" strokeWidth="2" strokeDasharray="40 30" />
            <animateTransform attributeName="transform" type="rotate" from="360" to="0" dur={on("core") ? "6s" : "16s"} repeatCount="indefinite" />
          </g>
          {/* orbiting graph nodes */}
          <g>
            {[0, 60, 120, 180, 240, 300].map((a, i) => {
              const x = Math.cos((a * Math.PI) / 180) * 92;
              const y = Math.sin((a * Math.PI) / 180) * 92;
              const nx = Math.cos(((a + 60) * Math.PI) / 180) * 92;
              const ny = Math.sin(((a + 60) * Math.PI) / 180) * 92;
              return (
                <g key={a}>
                  <line x1={x} y1={y} x2={nx} y2={ny} stroke="var(--nx-accent-fill)" strokeOpacity="0.25" />
                  <line x1={x} y1={y} x2="0" y2="0" stroke="var(--nx-accent-fill)" strokeOpacity="0.12" />
                  <circle cx={x} cy={y} r={i % 2 ? 6 : 8} fill={i % 2 ? "#22d3ee" : "var(--nx-accent-fill)"} stroke="white" strokeWidth="2" />
                </g>
              );
            })}
            <animateTransform attributeName="transform" type="rotate" from="0" to="360" dur="40s" repeatCount="indefinite" />
          </g>
          <circle r="54" fill="url(#hw-core)" />
          <circle r="54" fill="none" stroke="white" strokeOpacity="0.35" strokeWidth="2">
            <animate attributeName="r" values="54;64;54" dur="2.4s" repeatCount="indefinite" />
            <animate attributeName="stroke-opacity" values="0.45;0;0.45" dur="2.4s" repeatCount="indefinite" />
          </circle>
          <text y="-4" textAnchor="middle" fontSize="15" fontWeight="700" fill="white">{labels.core[0]}</text>
          <text y="15" textAnchor="middle" fontSize="11" fill="white" opacity="0.9">{labels.core[1]}</text>
        </g>

        {/* question in, answer out */}
        <g className={cn("transition-opacity duration-500", on("question") ? "opacity-100" : "opacity-70")}>
          <path d={qPath} fill="none" stroke="url(#hw-line)" strokeWidth={on("question") ? 3 : 2} className="nx-how-dash" />
          <circle r="5" fill="var(--nx-accent-fill)">
            <animateMotion dur="2.2s" repeatCount="indefinite"><mpath href="#hw-q" /></animateMotion>
          </circle>
          <g transform="translate(790 88)">
            <rect width="196" height="48" rx="16" fill="var(--nx-bg-surface, #fff)" stroke={on("question") ? "var(--nx-accent-fill)" : "rgba(100,116,139,0.35)"} strokeWidth={on("question") ? 2 : 1} />
            <circle cx="24" cy="24" r="11" fill="var(--nx-accent-fill)" opacity="0.15" />
            <path d="M20 22a4 4 0 1 1 6 3.4l-1 .6v1.5M25 30.5v.5" stroke="var(--nx-accent-fill)" strokeWidth="2" fill="none" strokeLinecap="round" transform="translate(-1 -3)" />
            <text x="44" y="29" fontSize="13.5" fontWeight="600" fill="currentColor">{labels.question}</text>
          </g>
        </g>
        <g className={cn("transition-opacity duration-500", on("answer") ? "opacity-100" : "opacity-70")}>
          <path d={aPath} fill="none" stroke="url(#hw-ans)" strokeWidth={on("answer") ? 3 : 2} className="nx-how-dash" />
          <circle r="5" fill="#22c55e">
            <animateMotion dur="2.2s" begin="1.1s" repeatCount="indefinite"><mpath href="#hw-a" /></animateMotion>
          </circle>
          <g transform="translate(790 262)">
            <rect width="196" height="56" rx="16" fill="var(--nx-bg-surface, #fff)" stroke={on("answer") ? "#22c55e" : "rgba(100,116,139,0.35)"} strokeWidth={on("answer") ? 2 : 1} />
            <circle cx="26" cy="28" r="13" fill="#22c55e" opacity="0.15">
              <animate attributeName="r" values="11;15;11" dur="2s" repeatCount="indefinite" />
            </circle>
            <path d="M20 28l4.5 4.5L32 24" stroke="#16a34a" strokeWidth="2.6" fill="none" strokeLinecap="round" strokeLinejoin="round" />
            <text x="48" y="25" fontSize="13" fontWeight="600" fill="currentColor">{labels.answer}</text>
            <rect x="48" y="33" width="120" height="5" rx="2.5" fill="#22c55e" opacity="0.25" />
            <rect x="48" y="33" width="60" height="5" rx="2.5" fill="#22c55e">
              <animate attributeName="width" values="10;120;120;10" dur="3s" repeatCount="indefinite" />
            </rect>
          </g>
        </g>

        <text x="121" y="390" textAnchor="middle" fontSize="12" fontWeight="600" fill="currentColor" opacity="0.55" letterSpacing="1">{labels.sources.toUpperCase()}</text>
        <text x="500" y="390" textAnchor="middle" fontSize="12" fontWeight="600" fill="currentColor" opacity="0.55" letterSpacing="1">UNIDOCAI</text>
        <text x="890" y="390" textAnchor="middle" fontSize="12" fontWeight="600" fill="currentColor" opacity="0.55" letterSpacing="1">{labels.answer.toUpperCase()}</text>
      </svg>
    </div>
  );
}
