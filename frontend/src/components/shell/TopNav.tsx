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
import { LogoMark, Wordmark } from "@/components/brand/Logo";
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
  const dark = path === "/";
  const active = (href: string) => (href === "/" ? path === "/" || path.startsWith("/copilot") : path.startsWith(href));
  return (
    <header data-print="hide" className={cn("relative z-20 shrink-0 border-b backdrop-blur", dark ? "nx-nav-dark" : "border-line bg-surface/85")}>
      <div className="mx-auto flex h-[76px] max-w-[1480px] items-center gap-4 px-4 md:px-8">
        <Link href="/" className="flex items-center gap-2.5" aria-label="NexusFactory AI">
          <LogoMark size={42} className="drop-shadow-[0_4px_10px_rgba(37,99,235,0.30)]" />
          <Wordmark className={cn("hidden text-[21px] font-semibold tracking-tight sm:inline", dark ? "text-white" : "text-primary")} />
        </Link>
        <nav aria-label="Main" className="ml-8 hidden items-center gap-2 md:flex">
          {main.map((l) => (
            <Link
              key={l.href}
              href={l.href}
              aria-current={active(l.href) ? "page" : undefined}
              className={cn(
                "whitespace-nowrap rounded-full px-4 py-2 text-[15.5px] font-medium transition-colors",
                dark
                  ? active(l.href) ? "bg-white/12 text-white" : "text-white/75 hover:bg-white/10 hover:text-white"
                  : active(l.href) ? "bg-[#111214] text-white" : "text-secondary hover:bg-hover hover:text-primary",
              )}
            >
              {tx(l.en, l.az)}
            </Link>
          ))}
          <div className="relative">
            <button type="button" onClick={() => setMore((v) => !v)} aria-expanded={more} className={cn("inline-flex items-center gap-1 whitespace-nowrap rounded-full px-4 py-2 text-[15.5px] font-medium", dark ? "text-white/75 hover:bg-white/10 hover:text-white" : "text-secondary hover:bg-hover hover:text-primary")}>
              {tx("More", "Daha çox")} <Icon name="chevronDown" size={14} />
            </button>
            {more && (
              <ul className="nx-card absolute left-0 top-full mt-2 w-56 overflow-hidden py-1" onMouseLeave={() => setMore(false)}>
                {extra.map((l) => (
                  <li key={l.href}>
                    <Link href={l.href} onClick={() => setMore(false)} className="block px-4 py-2.5 text-[16px] text-primary hover:bg-hover">{tx(l.en, l.az)}</Link>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </nav>
        <div className="ml-auto flex items-center gap-2">
          <ProvenanceStrip className={cn("hidden lg:flex", dark && "text-white/80 [&_*]:text-white/80!")} />
          <LangSwitch />
          <button
            type="button"
            aria-label={`Theme: ${theme}`}
            onClick={() => set({ theme: THEME_NEXT[theme] })}
            className={cn("inline-flex size-10 items-center justify-center rounded-full", dark ? "text-white/80 hover:bg-white/10" : "text-secondary hover:bg-hover")}
          >
            <Icon name={theme === "dark" ? "moon" : theme === "light" ? "sun" : "monitor"} size={20} />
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
