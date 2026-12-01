"use client";

import { useRouter } from "next/navigation";
import { useMemo, useState, type CSSProperties } from "react";
import type { CopilotMode } from "@/lib/api/types";
import { useT, useTx } from "@/lib/i18n";
import { useSources } from "@/lib/api/hooks";
import { useCountUp } from "@/lib/motion";
import { formatNumber } from "@/lib/format";
import { Icon, type IconName } from "@/components/ui/Icon";
import { SearchBox } from "./SearchBox";
import { LogoMark, Wordmark } from "@/components/brand/Logo";
import { useTopics } from "./topics";

/** Slowly drifting network of nodes behind the hero — "connected intelligence". Decorative only. */
export function NetworkBackdrop() {
  const nodes: [number, number][] = [
    [80, 120], [220, 60], [330, 190], [160, 300], [60, 420], [270, 470], [1130, 90], [1260, 210], [1060, 260], [1340, 380], [1180, 470], [1010, 420],
  ];
  const links: [number, number][] = [[0, 1], [1, 2], [0, 3], [2, 3], [3, 4], [3, 5], [4, 5], [6, 7], [6, 8], [7, 8], [7, 9], [8, 11], [9, 10], [10, 11]];
  return (
    <svg aria-hidden className="nx-net nx-net-drift pointer-events-none absolute inset-0 h-full w-full" viewBox="0 0 1400 560" preserveAspectRatio="xMidYMid slice">
      {links.map(([a, b], i) => (
        <line key={i} x1={nodes[a]![0]} y1={nodes[a]![1]} x2={nodes[b]![0]} y2={nodes[b]![1]} />
      ))}
      {nodes.map(([x, y], i) => (
        <circle key={i} cx={x} cy={y} r={i % 3 === 0 ? 4 : 3} />
      ))}
    </svg>
  );
}

function Stat({ icon, value, label, i }: { icon: IconName; value: number | null; label: string; i: number }) {
  const v = useCountUp(value, 1200);
  return (
    <div className="nx-anim flex items-center gap-2.5 rounded-full border border-line-subtle bg-surface/80 py-1.5 pl-1.5 pr-4 shadow-[0_1px_3px_rgba(15,29,49,0.05)] backdrop-blur" style={{ "--i": i } as CSSProperties}>
      <span className="flex size-7 items-center justify-center rounded-full bg-accent-subtle text-accent-fg"><Icon name={icon} size={15} strokeWidth={1.8} /></span>
      <span className="text-[15px] font-semibold text-primary tnum">{v == null ? "—" : formatNumber(Math.round(v))}</span>
      <span className="text-[14px] text-secondary">{label}</span>
    </div>
  );
}

export function SearchHome() {
  const { lang } = useT();
  const tx = useTx();
  const router = useRouter();
  const topics = useTopics(lang);
  const sources = useSources();
  const [mode, setMode] = useState<CopilotMode>("offline");
  const go = (q: string) => router.push(`/copilot?q=${encodeURIComponent(q)}&run=1&mode=${mode}`);

  const stats = useMemo(() => {
    const src = (sources.data?.sources ?? []) as unknown as { kind?: string; warehouse?: { rows?: number } }[];
    if (!src.length) return null;
    return {
      files: src.length,
      docs: src.filter((s) => s.kind === "document").length,
      rows: src.reduce((a, s) => a + (Number(s.warehouse?.rows) || 0), 0),
    };
  }, [sources.data]);
  const examples = useMemo(() => topics.map((t) => t.question), [topics]);

  return (
    <div className="relative flex min-h-[calc(100dvh-5rem)] flex-col overflow-hidden">
      <div className="nx-home-glow" aria-hidden />
      <div aria-hidden className="nx-blob nx-blob-a" />
      <div aria-hidden className="nx-blob nx-blob-b" />
      <div aria-hidden className="nx-blob nx-blob-c" />
      <NetworkBackdrop />

      <section className="relative mx-auto flex w-full max-w-4xl flex-1 flex-col items-center justify-center px-4 pb-20 pt-10 text-center">
        <div className="nx-anim flex items-center gap-4">
          <LogoMark size={88} animated className="drop-shadow-[0_12px_28px_rgba(79,70,229,0.35)]" />
          <Wordmark className="text-[52px] font-semibold leading-none tracking-[-0.03em] text-primary" />
        </div>
        <p className="nx-anim mt-6 text-[24px] font-semibold tracking-[-0.02em] text-primary" style={{ "--i": 1 } as CSSProperties}>
          Disconnected data. <span className="nx-shimmer-text">Connected intelligence.</span>
        </p>
        <p className="nx-anim mt-2 max-w-xl text-[17px] leading-7 text-secondary" style={{ "--i": 2 } as CSSProperties}>
          {tx("AI-powered investigation based on your factory data", "Zavod datanıza əsaslanan süni intellekt dəstəkli araşdırma")}
        </p>

        <div className="nx-anim mt-9 w-full" style={{ "--i": 3 } as CSSProperties}>
          <SearchBox onSearch={go} mode={mode} onModeChange={setMode} autoFocus examples={examples} />
        </div>

        <ul className="mt-8 flex max-w-4xl flex-wrap justify-center gap-3" aria-label={tx("Suggested topics", "Təklif olunan mövzular")}>
          {topics.map((t, i) => (
            <li key={t.label} className="nx-anim" style={{ "--i": i + 4 } as CSSProperties}>
              <button type="button" onClick={() => go(t.question)} title={t.question} className="nx-chip nx-chip-go">
                {t.label}
                <span className="nx-chip-arrow"><Icon name="arrowRight" size={16} /></span>
              </button>
            </li>
          ))}
        </ul>

        {stats && (
          <div className="mt-10 flex flex-wrap justify-center gap-3" aria-label={tx("Loaded data", "Yüklənmiş data")}>
            <Stat i={13} icon="folder" value={stats.files} label={tx("files", "fayl")} />
            <Stat i={14} icon="rows" value={stats.rows} label={tx("records", "qeyd")} />
            <Stat i={15} icon="fileText" value={stats.docs} label={tx("documents", "sənəd")} />
          </div>
        )}
        <p className="nx-anim mt-6 max-w-xl text-[14px] text-muted" style={{ "--i": 16 } as CSSProperties}>
          {tx(
            "Every statement links to the original record.",
            "Hər iddia orijinal qeydə bağlıdır.",
          )}
        </p>
      </section>
    </div>
  );
}
