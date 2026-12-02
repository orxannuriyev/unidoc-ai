"use client";

/**
 * Step-by-step architecture picture for "How it works". ``stage`` (0..8) reveals the flow one step at a time:
 * 0 sources · 1 reading/matching · 2 quality · 3 one model + graph · 4 question · 5 understanding · 6 calculation ·
 * 7 evidence check · 8 answer. Earlier parts stay visible (dimmed), the current part moves, later parts are hidden.
 */
import { cn } from "@/lib/cn";

const SOURCES = ["Excel / CSV", "PDF", "1C", "SAP", "SQL", "API"];
const COLORS = ["#16a34a", "#dc2626", "#f59e0b", "#2563eb", "#7c3aed", "#0891b2"];

export type HeroLabels = {
  gates: [string, string]; core: [string, string]; question: string; answer: string;
  understand: [string, string, string]; compute: string; verify: string;
};

export function FlowHero({ stage, labels }: { stage: number; labels: HeroLabels }) {
  const ys = SOURCES.map((_, i) => 62 + i * 56);
  const gy = (y: number) => 200 + (y - 200) * 0.55;
  const toGate = (y: number) => `M196 ${y} C 250 ${y}, 270 ${gy(y)}, 300 ${gy(y)}`;
  const toCore = (y: number) => `M334 ${gy(y)} C 370 ${gy(y)}, 380 200, 418 200`;
  const qPath = "M790 112 C 700 112, 660 170, 580 182";
  const aPath = "M580 218 C 660 230, 700 290, 790 290";
  const seen = (n: number) => stage >= n;
  const now = (n: number) => stage === n;
  const show = (n: number) => cn("transition-opacity duration-700 ease-out", seen(n) ? "opacity-100" : "opacity-0");
  const dim = (n: number, until: number) => (seen(n) && stage > until ? "opacity-40" : "");

  return (
    <div className="nx-how-hero relative overflow-hidden rounded-[22px] border border-line-subtle bg-surface text-primary">
      <div aria-hidden className="nx-how-grid pointer-events-none absolute inset-0" />
      <svg viewBox="0 0 1000 400" className="relative block h-auto w-full" role="img" aria-label="UniDocAI data flow, step by step">
        <defs>
          <linearGradient id="hw-line" x1="0" x2="1">
            <stop offset="0%" stopColor="var(--nx-accent-fill)" stopOpacity="0.2" />
            <stop offset="100%" stopColor="var(--nx-accent-fill)" stopOpacity="0.85" />
          </linearGradient>
          <linearGradient id="hw-ans" x1="0" x2="1">
            <stop offset="0%" stopColor="#22c55e" stopOpacity="0.9" />
            <stop offset="100%" stopColor="#22c55e" stopOpacity="0.3" />
          </linearGradient>
          <radialGradient id="hw-core" cx="50%" cy="45%" r="60%">
            <stop offset="0%" stopColor="#60a5fa" />
            <stop offset="70%" stopColor="var(--nx-accent-fill)" />
            <stop offset="100%" stopColor="#1e3a8a" />
          </radialGradient>
          <filter id="hw-glow" x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur stdDeviation="6" /></filter>
          {ys.map((y, i) => <path key={`g${i}`} id={`hw-g${i}`} d={toGate(y)} />)}
          {ys.map((y, i) => <path key={`c${i}`} id={`hw-c${i}`} d={toCore(y)} />)}
          <path id="hw-q" d={qPath} />
          <path id="hw-a" d={aPath} />
        </defs>

        {/* 0 · sources appear one by one */}
        {SOURCES.map((s, i) => (
          <g key={s} transform={`translate(46 ${ys[i]! - 18})`}>
            <g className={cn(show(0), dim(0, 2))} style={{ transitionDelay: now(0) ? `${i * 180}ms` : "0ms" }}>
              <rect width="150" height="36" rx="12" fill="var(--nx-bg-surface, #fff)" stroke={now(0) ? COLORS[i] : "rgba(100,116,139,0.35)"} strokeWidth={now(0) ? 2 : 1} />
              <circle cx="20" cy="18" r="5" fill={COLORS[i]}>
                {now(0) && <animate attributeName="r" values="4;7;4" dur="1.4s" begin={`${i * 0.16}s`} repeatCount="indefinite" />}
              </circle>
              <text x="34" y="23" fontSize="14" fontWeight="600" fill="currentColor">{s}</text>
            </g>
          </g>
        ))}

        {/* 1 · reading & matching: streams into the gate */}
        <g className={cn(show(1), dim(1, 2))}>
          {ys.map((y, i) => (
            <g key={i}>
              <path d={toGate(y)} fill="none" stroke="url(#hw-line)" strokeWidth={now(1) ? 3 : 2} className={now(1) ? "nx-how-dash" : ""} />
              {now(1) && (
                <circle r="5" fill={COLORS[i]}>
                  <animateMotion dur="1.6s" begin={`${i * 0.2}s`} repeatCount="indefinite"><mpath href={`#hw-g${i}`} /></animateMotion>
                </circle>
              )}
            </g>
          ))}
        </g>
        <g className={show(1)}>
          <rect x="300" y="70" width="34" height="260" rx="17" fill="var(--nx-accent-fill)" opacity={now(1) || now(2) ? 0.16 : 0.07} />
          <rect x="300" y="70" width="34" height="260" rx="17" fill="none" stroke="var(--nx-accent-fill)" strokeOpacity="0.5" strokeDasharray="4 6" className={now(1) || now(2) ? "nx-how-dash-slow" : ""} />
          <text x="317" y="56" textAnchor="middle" fontSize="12.5" fontWeight="700" fill="currentColor" opacity={now(1) ? 1 : 0.55}>{labels.gates[0]}</text>
        </g>

        {/* 2 · quality: scanning bar; clean records continue, a bad one is held back */}
        <g className={show(2)}>
          {now(2) && (
            <rect x="300" y="70" width="34" height="44" rx="17" fill="#f59e0b" opacity="0.45">
              <animate attributeName="y" values="70;286;70" dur="2.2s" repeatCount="indefinite" />
            </rect>
          )}
          <text x="317" y="352" textAnchor="middle" fontSize="12.5" fontWeight="700" fill="currentColor" opacity={now(2) ? 1 : 0.55}>{labels.gates[1]}</text>
          {ys.map((y, i) => (
            <g key={i} className={dim(2, 3)}>
              <path d={toCore(y)} fill="none" stroke="url(#hw-line)" strokeWidth={now(2) ? 3 : 2} className={now(2) ? "nx-how-dash" : ""} />
              {now(2) && i !== 1 && (
                <circle r="4.5" fill="#22d3ee">
                  <animateMotion dur="1.4s" begin={`${i * 0.18}s`} repeatCount="indefinite"><mpath href={`#hw-c${i}`} /></animateMotion>
                </circle>
              )}
            </g>
          ))}
          {now(2) && (
            <g transform={`translate(354 ${gy(ys[1]!)})`}>
              <circle r="8" fill="#dc2626"><animate attributeName="opacity" values="1;0.35;1" dur="1s" repeatCount="indefinite" /></circle>
              <path d="M-4 -4l8 8m0-8l-8 8" stroke="white" strokeWidth="2" strokeLinecap="round" />
            </g>
          )}
        </g>

        {/* 3 · one model + knowledge graph */}
        <g transform="translate(500 200)" className={show(3)}>
          <circle r="104" fill="var(--nx-accent-fill)" opacity={now(3) || now(6) ? 0.24 : 0.1} filter="url(#hw-glow)">
            {(now(3) || now(6)) && <animate attributeName="r" values="94;112;94" dur="1.8s" repeatCount="indefinite" />}
          </circle>
          <g>
            <circle r="92" fill="none" stroke="var(--nx-accent-fill)" strokeOpacity="0.35" strokeDasharray="3 9" />
            <animateTransform attributeName="transform" type="rotate" from="0" to="360" dur={now(6) ? "3s" : "28s"} repeatCount="indefinite" />
          </g>
          <g>
            <circle r="74" fill="none" stroke="#22d3ee" strokeOpacity="0.55" strokeWidth="2" strokeDasharray="40 30" />
            <animateTransform attributeName="transform" type="rotate" from="360" to="0" dur={now(6) ? "2s" : "16s"} repeatCount="indefinite" />
          </g>
          <g>
            {[0, 60, 120, 180, 240, 300].map((a, i) => {
              const x = Math.cos((a * Math.PI) / 180) * 92;
              const y = Math.sin((a * Math.PI) / 180) * 92;
              const nx = Math.cos(((a + 60) * Math.PI) / 180) * 92;
              const ny = Math.sin(((a + 60) * Math.PI) / 180) * 92;
              return (
                <g key={a} className="transition-opacity duration-700" style={{ transitionDelay: now(3) ? `${300 + i * 200}ms` : "0ms", opacity: seen(3) ? 1 : 0 }}>
                  <line x1={x} y1={y} x2={nx} y2={ny} stroke="var(--nx-accent-fill)" strokeOpacity="0.3" />
                  <line x1={x} y1={y} x2="0" y2="0" stroke="var(--nx-accent-fill)" strokeOpacity="0.15" />
                  <circle cx={x} cy={y} r={i % 2 ? 6 : 8} fill={i % 2 ? "#22d3ee" : "var(--nx-accent-fill)"} stroke="white" strokeWidth="2" />
                </g>
              );
            })}
            <animateTransform attributeName="transform" type="rotate" from="0" to="360" dur="40s" repeatCount="indefinite" />
          </g>
          <circle r="54" fill="url(#hw-core)" />
          {now(7) && (
            <circle r="62" fill="none" stroke="#22c55e" strokeWidth="4" strokeDasharray="390" strokeLinecap="round" transform="rotate(-90)">
              <animate attributeName="stroke-dashoffset" values="390;0;0" keyTimes="0;0.7;1" dur="1.8s" repeatCount="indefinite" />
            </circle>
          )}
          <text y="-4" textAnchor="middle" fontSize="14.5" fontWeight="700" fill="white">
            {now(5) ? labels.understand[0] : now(6) ? labels.compute : now(7) ? labels.verify : labels.core[0]}
          </text>
          <text y="15" textAnchor="middle" fontSize="11" fill="white" opacity="0.9">{labels.core[1]}</text>
        </g>

        {/* 5 · understanding: the question becomes a precise request (metric, period, filters) */}
        <g className={cn("transition-opacity duration-300", now(5) ? "opacity-100" : "opacity-0")}>
          {labels.understand.map((t, i) => (
            <g key={t} transform={`translate(${[445, 570, 695][i]} ${356})`}>
              <rect x="-62" y="-14" width="124" height="28" rx="14" fill="var(--nx-bg-surface, #fff)" stroke="var(--nx-accent-fill)" strokeWidth="1.5" />
              <text textAnchor="middle" y="5" fontSize="12" fontWeight="600" fill="currentColor">{t}</text>
            </g>
          ))}
        </g>

        {/* 6 · calculation */}
        <g className={cn("transition-opacity duration-500", now(6) ? "opacity-100" : "opacity-0")}>
          {["SQL", "KPI", "Σ"].map((t, i) => (
            <g key={t} transform={`translate(${[392, 608, 500][i]} ${[96, 96, 360][i]})`}>
              <circle r="18" fill="#7c3aed" opacity="0.14">
                {now(6) && <animate attributeName="r" values="14;21;14" dur="1s" begin={`${i * 0.25}s`} repeatCount="indefinite" />}
              </circle>
              <text textAnchor="middle" y="5" fontSize="13" fontWeight="800" fill="#7c3aed">{t}</text>
            </g>
          ))}
        </g>

        {/* 4 · question in */}
        <g className={cn(show(4), dim(4, 5))}>
          <path d={qPath} fill="none" stroke="url(#hw-line)" strokeWidth={now(4) ? 3 : 2} className={now(4) ? "nx-how-dash" : ""} />
          {now(4) && (
            <circle r="6" fill="var(--nx-accent-fill)">
              <animateMotion dur="1.6s" repeatCount="indefinite"><mpath href="#hw-q" /></animateMotion>
            </circle>
          )}
          <g transform="translate(790 88)">
            <rect width="196" height="48" rx="16" fill="var(--nx-bg-surface, #fff)" stroke={now(4) ? "var(--nx-accent-fill)" : "rgba(100,116,139,0.35)"} strokeWidth={now(4) ? 2 : 1} />
            <circle cx="24" cy="24" r="11" fill="var(--nx-accent-fill)" opacity="0.15" />
            <path d="M20 22a4 4 0 1 1 6 3.4l-1 .6v1.5M25 30.5v.5" stroke="var(--nx-accent-fill)" strokeWidth="2" fill="none" strokeLinecap="round" transform="translate(-1 -3)" />
            <text x="44" y="29" fontSize="13.5" fontWeight="600" fill="currentColor">{labels.question}</text>
          </g>
        </g>

        {/* 8 · verified answer out */}
        <g className={show(8)}>
          <path d={aPath} fill="none" stroke="url(#hw-ans)" strokeWidth={now(8) ? 3 : 2} className={now(8) ? "nx-how-dash" : ""} />
          {now(8) && (
            <circle r="6" fill="#22c55e">
              <animateMotion dur="1.6s" repeatCount="indefinite"><mpath href="#hw-a" /></animateMotion>
            </circle>
          )}
          <g transform="translate(790 262)">
            <rect width="196" height="56" rx="16" fill="var(--nx-bg-surface, #fff)" stroke={now(8) ? "#22c55e" : "rgba(100,116,139,0.35)"} strokeWidth={now(8) ? 2 : 1} />
            <circle cx="26" cy="28" r="13" fill="#22c55e" opacity="0.15" />
            <path d="M20 28l4.5 4.5L32 24" stroke="#16a34a" strokeWidth="2.6" fill="none" strokeLinecap="round" strokeLinejoin="round" />
            <text x="48" y="25" fontSize="13" fontWeight="600" fill="currentColor">{labels.answer}</text>
            <rect x="48" y="33" width="120" height="5" rx="2.5" fill="#22c55e" opacity="0.25" />
            <rect x="48" y="33" width="120" height="5" rx="2.5" fill="#22c55e">
              {now(8) && <animate attributeName="width" values="10;120;120" keyTimes="0;0.7;1" dur="1.8s" repeatCount="indefinite" />}
            </rect>
          </g>
        </g>
      </svg>
    </div>
  );
}
