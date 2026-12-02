"use client";
/**
 * Top navigation: brand left, links in one soft pill group with a sliding active indicator,
 * compact data status + language + theme right. Gains a soft shadow once the page scrolls.
 */
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { cn } from "@/lib/cn";
import { useT, useTx } from "@/lib/i18n";
import { Icon } from "@/components/ui/Icon";
import { LogoMark, Wordmark } from "@/components/brand/Logo";
import { LangSwitch, ProvenanceStrip } from "./ContextBar";
import { usePreferences, type ThemePref } from "./Preferences";

const THEME_NEXT: Record<ThemePref, ThemePref> = { system: "light", light: "dark", dark: "system" };

export function TopNav() {
  const tx = useTx();
  const { lang } = useT();
  const path = usePathname();
  const { theme, set } = usePreferences();
  const [more, setMore] = useState(false);
  const [scrolled, setScrolled] = useState(false);
  const group = useRef<HTMLDivElement>(null);
  const [pill, setPill] = useState<{ left: number; width: number } | null>(null);
  const main = [
    { href: "/", en: "Search", az: "Axtarış" },
    { href: "/overview", en: "Overview", az: "Ümumi baxış" },
    { href: "/data", en: "Data", az: "Data" },
    { href: "/graph", en: "Connections", az: "Əlaqələr" },
    { href: "/investigations", en: "Answers", az: "Cavablar" },
    { href: "/how", en: "How it works", az: "Necə işləyir" },
  ];
  // Source records and Reports stay reachable from answers (citations, PDF/Excel buttons), not from the menu
  const extra: { href: string; en: string; az: string }[] = [];
  const active = (href: string) => (href === "/" ? path === "/" || path.startsWith("/copilot") : path.startsWith(href));
  const extraActive = extra.some((l) => active(l.href));

  // sliding indicator under the active link
  useLayoutEffect(() => {
    const g = group.current;
    if (!g) return;
    const measure = () => {
      const el = g.querySelector<HTMLElement>("[data-active='true']");
      if (!el || !el.offsetWidth) {
        setPill(null);
        return;
      }
      const next = { left: el.offsetLeft, width: el.offsetWidth };
      setPill((p) => (p && p.left === next.left && p.width === next.width ? p : next));
    };
    measure();
    // re-measure when the group appears/resizes (window resize, fonts loading, language change)
    const ro = new ResizeObserver(measure);
    ro.observe(g);
    return () => ro.disconnect();
  }, [path, lang]);

  // soft shadow once the main area scrolls
  useEffect(() => {
    const m = document.getElementById("main");
    if (!m) return;
    const on = () => setScrolled(m.scrollTop > 4);
    on();
    m.addEventListener("scroll", on, { passive: true });
    return () => m.removeEventListener("scroll", on);
  }, [path]);

  return (
    <header
      data-print="hide"
      className={cn(
        "nx-topbar relative z-20 shrink-0 backdrop-blur-xl transition-shadow duration-300",
        scrolled && "nx-topbar-scrolled",
      )}
    >
      <div className="relative mx-auto flex h-[72px] max-w-[1480px] items-center gap-6 px-4 md:px-8">
        <Link href="/" className="group flex items-center gap-2" aria-label="UniDocAI">
          <LogoMark size={38} animated className="drop-shadow-[0_6px_14px_rgba(79,70,229,0.28)] transition-transform duration-300 group-hover:-translate-y-0.5 group-hover:scale-105" />
          <Wordmark className="hidden text-[21px] font-semibold tracking-[-0.03em] text-primary sm:inline" />
        </Link>

        <nav aria-label="Main" className="absolute left-1/2 top-1/2 hidden -translate-x-1/2 -translate-y-1/2 md:block">
          <div ref={group} className="relative flex items-center gap-0.5 rounded-full border border-line-subtle bg-sunken/70 p-[5px]">
            {pill && (
              <span
                aria-hidden
                className="absolute top-[5px] bottom-[5px] rounded-full bg-surface shadow-[0_1px_2px_rgba(15,29,49,0.06),0_4px_12px_rgba(15,29,49,0.08)] transition-[left,width] duration-300 ease-[cubic-bezier(0.2,0.7,0.2,1)]"
                style={{ left: pill.left, width: pill.width }}
              />
            )}
            {main.map((l) => (
              <Link
                key={l.href}
                href={l.href}
                data-active={active(l.href)}
                aria-current={active(l.href) ? "page" : undefined}
                className={cn(
                  "relative z-[1] whitespace-nowrap rounded-full px-[18px] py-2 text-[16px] transition-colors duration-200",
                  active(l.href) ? "font-semibold text-accent-fg" : "font-medium text-secondary hover:text-primary",
                )}
              >
                {tx(l.en, l.az)}
              </Link>
            ))}
            {extra.length > 0 && (
            <div className="relative" onMouseLeave={() => setMore(false)}>
              <button
                type="button"
                data-active={extraActive}
                onClick={() => setMore((v) => !v)}
                onMouseEnter={() => setMore(true)}
                aria-expanded={more}
                className={cn(
                  "relative z-[1] inline-flex items-center gap-1 whitespace-nowrap rounded-full px-[18px] py-2 text-[16px] transition-colors",
                  extraActive ? "font-semibold text-accent-fg" : "font-medium text-secondary hover:text-primary",
                )}
              >
                {tx("More", "Daha çox")}
                <Icon name="chevronDown" size={14} className={cn("transition-transform duration-200", more && "rotate-180")} />
              </button>
              {more && (
                <div className="absolute left-1/2 top-full z-30 -translate-x-1/2 pt-2">
                  <ul className="nx-anim w-56 overflow-hidden rounded-2xl border border-line-subtle bg-surface p-1.5 shadow-[0_16px_40px_rgba(15,29,49,0.14)]">
                    {extra.map((l) => (
                      <li key={l.href}>
                        <Link
                          href={l.href}
                          onClick={() => setMore(false)}
                          className={cn("block rounded-xl px-3.5 py-2.5 text-[15px] hover:bg-hover", active(l.href) ? "font-semibold text-accent-fg" : "text-primary")}
                        >
                          {tx(l.en, l.az)}
                        </Link>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
            )}
          </div>
        </nav>

        <div className="ml-auto flex items-center gap-2.5">
          <ProvenanceStrip className="hidden rounded-full border border-line-subtle bg-sunken/70 px-3.5 py-1.5 min-[1540px]:flex" />
          <LangSwitch />
          <button
            type="button"
            aria-label={`Theme: ${theme}`}
            title={tx("Theme", "Tema")}
            onClick={() => set({ theme: THEME_NEXT[theme] })}
            className="inline-flex size-9 items-center justify-center rounded-full border border-line-subtle text-secondary transition-colors hover:bg-hover hover:text-primary"
          >
            <Icon name={theme === "dark" ? "moon" : theme === "light" ? "sun" : "monitor"} size={17} />
          </button>
        </div>
      </div>
      {/* mobile links */}
      <nav aria-label="Main (mobile)" className="flex gap-1 overflow-x-auto px-3 pb-2 md:hidden">
        {[...main, ...extra].map((l) => (
          <Link key={l.href} href={l.href} className={cn("whitespace-nowrap rounded-full px-3 py-1 text-meta", active(l.href) ? "bg-accent-subtle font-semibold text-accent-fg" : "text-secondary")}>
            {tx(l.en, l.az)}
          </Link>
        ))}
      </nav>
    </header>
  );
}
