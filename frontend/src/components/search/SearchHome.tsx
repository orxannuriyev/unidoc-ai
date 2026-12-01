"use client";

import { useRouter } from "next/navigation";
import { useState, type CSSProperties } from "react";
import type { CopilotMode } from "@/lib/api/types";
import { useT, useTx } from "@/lib/i18n";
import { SearchBox } from "./SearchBox";
import { LogoMark, Wordmark } from "@/components/brand/Logo";
import { useTopics } from "./topics";

export function SearchHome() {
  const { lang } = useT();
  const tx = useTx();
  const router = useRouter();
  const topics = useTopics(lang);
  const [mode, setMode] = useState<CopilotMode>("offline");
  const go = (q: string) => router.push(`/copilot?q=${encodeURIComponent(q)}&run=1&mode=${mode}`);
  return (
    <div className="relative flex min-h-[calc(100dvh-5rem)] flex-col">
      <div className="nx-home-glow" aria-hidden />
      <section className="relative mx-auto flex w-full max-w-4xl flex-1 flex-col items-center justify-center px-4 pb-24 pt-10 text-center">
        <div className="nx-anim flex items-center gap-4">
          <LogoMark size={84} className="nx-float drop-shadow-[0_10px_24px_rgba(37,99,235,0.35)]" />
          <Wordmark className="text-[48px] font-semibold leading-none tracking-tight text-primary" />
        </div>
        <p className="nx-anim mt-5 text-[22px] font-semibold tracking-tight text-primary" style={{ "--i": 1 } as CSSProperties}>
          Disconnected data. <span className="bg-gradient-to-r from-[#2563EB] to-[#6366F1] bg-clip-text text-transparent">Connected intelligence.</span>
        </p>
        <p className="nx-anim mt-2 max-w-xl text-[17px] leading-7 text-secondary" style={{ "--i": 1 } as CSSProperties}>
          {tx("AI-powered investigation based on your factory data", "Zavod datanıza əsaslanan süni intellekt dəstəkli araşdırma")}
        </p>
        <div className="nx-anim mt-9 w-full" style={{ "--i": 2 } as CSSProperties}>
          <SearchBox onSearch={go} mode={mode} onModeChange={setMode} autoFocus />
        </div>
        <ul className="mt-8 flex max-w-4xl flex-wrap justify-center gap-3" aria-label={tx("Suggested topics", "Təklif olunan mövzular")}>
          {topics.map((t, i) => (
            <li key={t.label} className="nx-anim" style={{ "--i": i + 3 } as CSSProperties}>
              <button type="button" onClick={() => go(t.question)} title={t.question} className="nx-chip">
                {t.label}
              </button>
            </li>
          ))}
        </ul>
        <p className="nx-anim mt-10 max-w-xl text-[14px] text-muted" style={{ "--i": 12 } as CSSProperties}>
          {tx(
            "Answers are built from production, maintenance, quality, stock, order and document data. Every statement links to the original record.",
            "Cavablar istehsal, təmir, keyfiyyət, anbar, sifariş və sənəd datasından qurulur. Hər iddia orijinal qeydə bağlıdır.",
          )}
        </p>
      </section>
    </div>
  );
}
