"use client";

import { useRouter } from "next/navigation";
import { useState, type CSSProperties } from "react";
import type { CopilotMode } from "@/lib/api/types";
import { useT, useTx } from "@/lib/i18n";
import { Icon } from "@/components/ui/Icon";
import { SearchBox } from "./SearchBox";
import { useTopics } from "./topics";

/** Search home: night-sky hero with a frosted search card; example questions come only from the loaded data. */
export function SearchHome() {
  const { lang } = useT();
  const tx = useTx();
  const router = useRouter();
  const topics = useTopics(lang);
  const [mode, setMode] = useState<CopilotMode>("offline");
  const go = (q: string) => router.push(`/copilot?q=${encodeURIComponent(q)}&run=1&mode=${mode}`);
  return (
    <div className="nx-sky flex min-h-[calc(100dvh-77px)] flex-col">
      <div className="nx-sky-stars" aria-hidden />
      <div className="nx-sky-beams" aria-hidden />
      <div className="nx-sky-horizon" aria-hidden />
      <section className="relative mx-auto flex w-full max-w-4xl flex-1 flex-col items-center px-4 pb-[24vh] pt-[7vh] text-center">
        <span className="nx-anim nx-glass-pill inline-flex items-center gap-2 py-1 pl-1 pr-3 text-[14px]">
          <span className="rounded-full bg-white px-2.5 py-0.5 text-[12px] font-semibold text-[#1D4ED8]">{tx("NEW", "YENİ")}</span>
          {tx("Every answer is checked against the source records", "Hər cavab mənbə qeydləri ilə yoxlanılır")}
          <Icon name="arrowRight" size={14} />
        </span>
        <h1 className="nx-anim mt-7 text-[40px] font-medium leading-[1.05] tracking-[-0.035em] text-white sm:text-[64px]" style={{ "--i": 1 } as CSSProperties}>
          {tx("Your factory's data,", "Zavodunuzun datası,")}
          <br />
          <em className="font-medium italic">{tx("finally answering back.", "nəhayət cavab verir.")}</em>
        </h1>
        <p className="nx-anim mt-5 max-w-2xl text-[18px] leading-7 text-[rgba(232,238,255,0.82)] sm:text-[20px]" style={{ "--i": 2 } as CSSProperties}>
          {tx(
            "Ask about stops, losses, quality, stock and orders — get the answer and the exact records behind it.",
            "Dayanmalar, itkilər, keyfiyyət, anbar və sifarişlər haqqında soruşun — cavabı və onun arxasındakı dəqiq qeydləri alın.",
          )}
        </p>
        <div className="nx-anim mt-9 w-full max-w-[640px]" style={{ "--i": 3 } as CSSProperties}>
          <SearchBox onSearch={go} mode={mode} onModeChange={setMode} autoFocus variant="hero" />
        </div>
        <ul className="mt-6 flex max-w-3xl flex-wrap justify-center gap-2" aria-label={tx("Suggested topics", "Təklif olunan mövzular")}>
          {topics.map((t, i) => (
            <li key={t.label} className="nx-anim" style={{ "--i": i + 4 } as CSSProperties}>
              <button type="button" onClick={() => go(t.question)} title={t.question} className="nx-glass-pill h-9 px-4 text-[14px]">
                {t.label}
              </button>
            </li>
          ))}
        </ul>
      </section>
    </div>
  );
}
