"use client";
/**
 * Slim top navigation (search-first layout inspired by single-box search products):
 * brand left, a few plain links, data status + language + theme right. Replaces the sidebar.
 */
import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState } from "react";
import { cn } from "@/lib/cn";
import { useTx } from "@/lib/i18n";
import { Icon } from "@/components/ui/Icon";
import { LangSwitch, ProvenanceStrip } from "./ContextBar";
import { usePreferences, type ThemePref } from "./Preferences";

const THEME_NEXT: Record<ThemePref, ThemePref> = { system: "light", light: "dark", dark: "system" };

export function TopNav() {
  const tx = useTx();
  const path = usePathname();
  const { theme, set } = usePreferences();
  const [more, setMore] = useState(false);
  const main = [
    { href: "/", en: "Search", az: "Axtarış" },
    { href: "/overview", en: "Overview", az: "Ümumi baxış" },
    { href: "/investigations", en: "Saved answers", az: "Saxlanılan cavablar" },
    { href: "/data", en: "Data", az: "Data" },
  ];
  const extra = [
    { href: "/graph", en: "Connections", az: "Əlaqələr" },
    { href: "/evidence", en: "Source records", az: "Mənbə qeydləri" },
    { href: "/reports", en: "Reports", az: "Hesabatlar" },
  ];
  const active = (href: string) => (href === "/" ? path === "/" || path.startsWith("/copilot") : path.startsWith(href));
  return (
    <header data-print="hide" className="relative z-20 shrink-0 border-b border-line bg-surface/85 backdrop-blur">
      <div className="mx-auto flex h-16 max-w-[1400px] items-center gap-3 px-4 md:px-6">
        <Link href="/" className="flex items-center gap-2.5" aria-label="NexusFactory AI">
          <span aria-hidden className="nx-brand-mark inline-flex size-9 items-center justify-center text-[15px] font-bold">NF</span>
          <span className="hidden text-[17px] font-bold tracking-tight text-primary sm:inline">
            NEXUSFACTORY<span className="text-accent-fg">.AI</span>
          </span>
        </Link>
        <nav aria-label="Main" className="ml-4 hidden items-center gap-1 md:flex">
          {main.map((l) => (
            <Link
              key={l.href}
              href={l.href}
              aria-current={active(l.href) ? "page" : undefined}
              className={cn("rounded-lg px-3 py-1.5 text-label transition-colors", active(l.href) ? "bg-accent-subtle font-semibold text-accent-fg" : "text-secondary hover:bg-hover hover:text-primary")}
            >
              {tx(l.en, l.az)}
            </Link>
          ))}
          <div className="relative">
            <button type="button" onClick={() => setMore((v) => !v)} aria-expanded={more} className="inline-flex items-center gap-1 rounded-lg px-3 py-1.5 text-label text-secondary hover:bg-hover hover:text-primary">
              {tx("More", "Daha çox")} <Icon name="chevronDown" size={14} />
            </button>
            {more && (
              <ul className="nx-card absolute left-0 top-full mt-2 w-56 overflow-hidden py-1" onMouseLeave={() => setMore(false)}>
                {extra.map((l) => (
                  <li key={l.href}>
                    <Link href={l.href} onClick={() => setMore(false)} className="block px-4 py-2 text-body text-primary hover:bg-hover">{tx(l.en, l.az)}</Link>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </nav>
        <div className="ml-auto flex items-center gap-2">
          <ProvenanceStrip className="hidden lg:flex" />
          <LangSwitch />
          <button
            type="button"
            aria-label={`Theme: ${theme}`}
            onClick={() => set({ theme: THEME_NEXT[theme] })}
            className="inline-flex size-8 items-center justify-center rounded-full text-secondary hover:bg-hover"
          >
            <Icon name={theme === "dark" ? "moon" : theme === "light" ? "sun" : "monitor"} size={16} />
          </button>
        </div>
      </div>
      {/* mobile links */}
      <nav aria-label="Main (mobile)" className="flex gap-1 overflow-x-auto px-3 pb-2 md:hidden">
        {[...main, ...extra].map((l) => (
          <Link key={l.href} href={l.href} className={cn("whitespace-nowrap rounded-lg px-3 py-1 text-meta", active(l.href) ? "bg-accent-subtle font-semibold text-accent-fg" : "text-secondary")}>
            {tx(l.en, l.az)}
          </Link>
        ))}
      </nav>
    </header>
  );
}
