"use client";

/**
 * The flow as a chain: nine links in one line. The current link comes to the centre, grows and plays its own
 * picture; the others stay small (icon + name). The chain slides from link to link; minimal text.
 */
import { useLayoutEffect, useRef, useState } from "react";
import { Icon, IconTile } from "@/components/ui/Icon";
import { cn } from "@/lib/cn";
import { PICTURES, STORY } from "./StepStory";

export function ChainFlow({ index, onIndex, playing, onPlaying, lang, real }: {
  index: number; onIndex: (i: number) => void; playing: boolean; onPlaying: (p: boolean) => void; lang: 0 | 1;
  real?: Record<string, { label: string; value: string }[]> | null;
}) {
  const view = useRef<HTMLDivElement>(null);
    const [shift, setShift] = useState(0);
  const T = (en: string, az: string) => (lang ? az : en);

  // keep the current link in the centre: positions computed from the known sizes (not measured mid-transition)
  useLayoutEffect(() => {
    const place = () => {
      const v = view.current;
      if (!v) return;
      const vw = window.innerWidth;
      const active = Math.min(520, vw * 0.82);
      const link = (vw >= 768 ? 56 : 40) + 8;         // connector width + its margins
      const small = 112;
      const left = index * small + index * link;        // links before the active one are small
      setShift(v.clientWidth / 2 - (left + active / 2));
    };
    place();
    const ro = new ResizeObserver(place);
    if (view.current) ro.observe(view.current);
    return () => ro.disconnect();
  }, [index]);

  const go = (i: number) => { onPlaying(false); onIndex(Math.max(0, Math.min(STORY.length - 1, i))); };
  const s = STORY[index]!;
  const r = real?.[s.id]?.[0];

  return (
    <section className="nx-card relative overflow-hidden">
      <div aria-hidden className="nx-how-grid pointer-events-none absolute inset-0" />
      {/* group strip */}
      <div className="relative flex items-center justify-center gap-2 pt-4 text-[12px] font-semibold uppercase tracking-wide">
        <span className={cn("rounded-full px-3 py-1 transition-colors", s.group === 0 ? "bg-accent-fill text-accent-on" : "text-muted")}>{T("Data preparation", "Data hazırlığı")}</span>
        <Icon name="arrowRight" size={14} className="text-muted" />
        <span className={cn("rounded-full px-3 py-1 transition-colors", s.group === 1 ? "bg-accent-fill text-accent-on" : "text-muted")}>{T("Question → answer", "Sual → cavab")}</span>
      </div>

      <div ref={view} className="relative h-[460px] overflow-hidden md:h-[430px]">
        <div className="absolute left-0 top-1/2 flex items-center transition-transform duration-700 ease-[cubic-bezier(.2,.8,.2,1)]"
          style={{ transform: `translate(${shift}px, -50%)` }}>
          {STORY.map((x, i) => {
            const on = i === index;
            const done = i < index;
            const Pic = PICTURES[x.id]!;
            return (
              <div key={x.id} className="flex items-center">
                {i > 0 && (
                  <div aria-hidden className="relative mx-1 h-1.5 w-10 shrink-0 md:w-14">
                    <div className={cn("absolute inset-0 rounded-full transition-colors duration-500",
                      i <= index ? "bg-gradient-to-r from-[#2563eb] to-[#22c55e]" : "bg-line")} />
                    {i === index && <span className="nx-how-dot absolute top-1/2 h-3 w-3 -translate-y-1/2 rounded-full bg-[#22d3ee] shadow-[0_0_10px_#22d3ee]" />}
                  </div>
                )}
                <div onClick={() => !on && go(i)} role={on ? undefined : "button"} tabIndex={on ? -1 : 0}
                  onKeyDown={(e) => { if (!on && (e.key === "Enter" || e.key === " ")) go(i); }}
                  aria-label={x.title[lang]}
                  className={cn("shrink-0 rounded-[22px] border bg-surface transition-all duration-700 ease-[cubic-bezier(.2,.8,.2,1)]",
                    on ? "w-[min(520px,82vw)] border-accent-fg p-5 shadow-[0_24px_60px_rgba(37,99,235,.25)]"
                      : "w-[112px] cursor-pointer border-line-subtle p-3 opacity-60 hover:opacity-100")}>
                  {on ? (
                    <div className="nx-anim">
                      <div className="mb-3 flex items-center gap-3">
                        <IconTile name={x.icon} tone={x.tone} size={40} />
                        <div className="min-w-0 flex-1">
                          <div className="text-[11.5px] font-bold uppercase tracking-wide text-accent-fg">{i + 1} / {STORY.length}</div>
                          <div className="truncate text-[19px] font-semibold text-primary">{x.title[lang]}</div>
                        </div>
                        <span className="hidden rounded-full bg-[#16a34a]/10 px-2.5 py-1 text-[12px] font-semibold text-[#15803d] sm:inline">→ {x.output[lang]}</span>
                      </div>
                      <div className="h-[290px] overflow-hidden rounded-2xl bg-sunken/50 p-3 text-primary md:h-[270px]"><Pic l={lang} /></div>
                      {r && <div className="mt-2 truncate text-[12.5px] text-secondary"><b className="text-primary">{T("Your question", "Sizin sualınız")}:</b> {r.label} — {r.value}</div>}
                    </div>
                  ) : (
                    <div className="flex flex-col items-center gap-2 text-center">
                      <span className="relative">
                        <IconTile name={x.icon} tone={done ? "green" : x.tone} size={42} />
                        {done && <span className="absolute -right-1.5 -top-1.5 grid h-5 w-5 place-items-center rounded-full bg-[#16a34a] text-[#ffffff]"><Icon name="check" size={11} /></span>}
                      </span>
                      <span className="line-clamp-2 text-[12.5px] font-semibold leading-4 text-primary">{x.title[lang]}</span>
                    </div>
                  )}
                </div>
              </div>
            );
          })}
        </div>
        {/* side arrows */}
        <button type="button" onClick={() => go(index - 1)} disabled={index === 0} aria-label={T("Previous", "Əvvəlki")}
          className="absolute left-3 top-1/2 z-10 grid h-11 w-11 -translate-y-1/2 place-items-center rounded-full border border-line-subtle bg-surface/90 text-primary shadow-md backdrop-blur hover:text-accent-fg disabled:opacity-30">
          <Icon name="chevronLeft" size={18} />
        </button>
        <button type="button" onClick={() => go(index + 1)} disabled={index >= STORY.length - 1} aria-label={T("Next", "Növbəti")}
          className="absolute right-3 top-1/2 z-10 grid h-11 w-11 -translate-y-1/2 place-items-center rounded-full bg-accent-fill text-accent-on shadow-[0_8px_20px_rgba(37,99,235,.4)] hover:bg-accent-hover disabled:opacity-30">
          <Icon name="chevronRight" size={18} />
        </button>
      </div>

      <div className="relative flex items-center justify-center gap-3 pb-4">
        <button type="button" onClick={() => { if (!playing && index >= STORY.length - 1) onIndex(0); onPlaying(!playing); }}
          aria-label={playing ? T("Pause", "Dayandır") : T("Play", "Oynat")}
          className="grid h-9 w-9 place-items-center rounded-full border border-line-subtle text-secondary hover:text-primary">
          <Icon name={playing ? "pause" : index >= STORY.length - 1 ? "refresh" : "play"} size={15} />
        </button>
        <div className="h-1.5 w-40 overflow-hidden rounded-full bg-sunken">
          <div className="h-full rounded-full bg-gradient-to-r from-[#2563eb] to-[#22c55e] transition-[width] duration-700" style={{ width: `${((index + 1) / STORY.length) * 100}%` }} />
        </div>
      </div>
    </section>
  );
}
