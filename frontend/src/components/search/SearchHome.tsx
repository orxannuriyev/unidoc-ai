"use client";

import { useRouter } from "next/navigation";
import { useState, type CSSProperties } from "react";
import type { CopilotMode } from "@/lib/api/types";
import { useT, useTx } from "@/lib/i18n";
import { SearchBox } from "./SearchBox";
import { useTopics } from "./topics";

export function SearchHome() {
  const { lang } = useT();
  const tx = useTx();
  const router = useRouter();
  const topics = useTopics(lang);
  const [mode, setMode] = useState<CopilotMode>("offline");
  const go = (q: string) => router.push(`/copilot?q=${encodeURIComponent(q)}&run=1&mode=${mode}`);
  return (
    <div className="relative flex min-h-full flex-col">
      <div className="nx-home-glow" aria-hidden />
      <section className="relative mx-auto flex w-full max-w-3xl flex-1 flex-col items-center justify-center px-4 py-16 text-center">
        <div className="nx-anim flex items-center gap-3">
          <span aria-hidden className="nx-brand-mark nx-float inline-flex size-14 items-center justify-center rounded-2xl text-[22px] font-bold">NF</span>
          <span className="text-[34px] font-bold tracking-tight text-primary">
            NEXUSFACTORY<span className="text-accent-fg">.AI</span>
          </span>
        </div>
        <p className="nx-anim mt-4 max-w-md text-body-long text-secondary" style={{ "--i": 1 } as CSSProperties}>
          {tx("AI-powered investigation based on your factory data", "Zavod datanıza əsaslanan süni intellekt dəstəkli araşdırma")}
        </p>
        <div className="nx-anim mt-9 w-full" style={{ "--i": 2 } as CSSProperties}>
          <SearchBox onSearch={go} mode={mode} onModeChange={setMode} autoFocus />
        </div>
        <ul className="mt-7 flex flex-wrap justify-center gap-2.5" aria-label={tx("Suggested topics", "Təklif olunan mövzular")}>
          {topics.map((t, i) => (
            <li key={t.label} className="nx-anim" style={{ "--i": i + 3 } as CSSProperties}>
              <button type="button" onClick={() => go(t.question)} title={t.question} className="nx-chip">
                {t.label}
              </button>
            </li>
          ))}
        </ul>
        <p className="nx-anim mt-10 max-w-xl text-meta text-muted" style={{ "--i": 12 } as CSSProperties}>
          {tx(
            "Answers are built from production, maintenance, quality, stock, order and document data. Every statement links to the original record.",
            "Cavablar istehsal, təmir, keyfiyyət, anbar, sifariş və sənəd datasından qurulur. Hər iddia orijinal qeydə bağlıdır.",
          )}
        </p>
      </section>
    </div>
  );
}
