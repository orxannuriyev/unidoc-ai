"use client";
/**
 * Per-viewer preferences: theme (system/light/dark), density, rail pinned, single-key shortcuts on/off.
 * Stored in localStorage (best effort — every access is guarded) and mirrored onto <html> attributes.
 * The inline script in app/layout.tsx applies theme + density before paint so nothing flashes.
 */
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";

export type ThemePref = "system" | "light" | "dark";
export type Density = "compact" | "default" | "comfortable";

interface Prefs {
  theme: ThemePref;
  density: Density;
  railPinned: boolean;
  shortcuts: boolean;
  lang: "en" | "az";
}

const DEFAULTS: Prefs = { theme: "system", density: "default", railPinned: true, shortcuts: true, lang: "az" };
const KEY = "nx.prefs";

function read(): Prefs {
  try {
    const raw = localStorage.getItem(KEY);
    if (!raw) return DEFAULTS;
    return { ...DEFAULTS, ...(JSON.parse(raw) as Partial<Prefs>) };
  } catch {
    return DEFAULTS;
  }
}

function apply(p: Prefs) {
  const html = document.documentElement;
  if (p.theme === "system") html.removeAttribute("data-theme");
  else html.setAttribute("data-theme", p.theme);
  html.setAttribute("data-density", p.density);
  html.setAttribute("lang", p.lang);
}

const Ctx = createContext<(Prefs & { set: (patch: Partial<Prefs>) => void }) | null>(null);

export function PreferencesProvider({ children }: { children: ReactNode }) {
  const [prefs, setPrefs] = useState<Prefs>(DEFAULTS);

  useEffect(() => {
    const stored = read();
    // Compact is the default on screens ≥ 1600 px unless the viewer chose otherwise (DESIGN §6.6).
    let hasStoredDensity = false;
    try {
      hasStoredDensity = !!localStorage.getItem(KEY) && "density" in (JSON.parse(localStorage.getItem(KEY)!) as object);
    } catch {
      /* ignore */
    }
    const next = !hasStoredDensity && window.innerWidth >= 1600 ? { ...stored, density: "compact" as const } : stored;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- hydrate per-viewer prefs after mount (SSR has no storage)
    setPrefs(next);
    apply(next);
  }, []);

  const set = useCallback((patch: Partial<Prefs>) => {
    setPrefs((p) => {
      const next = { ...p, ...patch };
      apply(next);
      try {
        localStorage.setItem(KEY, JSON.stringify(next));
      } catch {
        /* ignore */
      }
      return next;
    });
  }, []);

  const value = useMemo(() => ({ ...prefs, set }), [prefs, set]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function usePreferences() {
  const c = useContext(Ctx);
  if (!c) throw new Error("usePreferences must be used inside <PreferencesProvider>");
  return c;
}

/** Inline, pre-paint script (stringified into <head>). Keep it tiny and dependency-free. */
export const PREFS_BOOT_SCRIPT = `(function(){try{var p=JSON.parse(localStorage.getItem('${KEY}')||'{}');var h=document.documentElement;if(p.theme==='light'||p.theme==='dark')h.setAttribute('data-theme',p.theme);h.setAttribute('data-density',p.density||(window.innerWidth>=1600?'compact':'default'));}catch(e){}})();`;
