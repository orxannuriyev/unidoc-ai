"use client";
/**
 * Command palette (⌘K / Ctrl K) — DESIGN §7.3, §9. Skeleton with real operations only:
 *  - modules (navigate), matched by label and mnemonics ("kpi", "case", "ev", …)
 *  - commands (theme, density, shortcuts, shortcut sheet)
 *  - entities from GET /api/graph/search?q= (≥ 2 characters, debounced) → open in Knowledge Graph
 *  - "Ask instead" row → AI Copilot with the typed question
 * Module owners can contribute commands later via the `extraCommands` prop.
 */
import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { useRouter } from "next/navigation";
import { cn } from "@/lib/cn";
import { useGraphSearch } from "@/lib/api/hooks";
import { Dialog } from "@/components/ui/Dialog";
import { Icon, type IconName } from "@/components/ui/Icon";
import { Kbd } from "@/components/ui/Button";
import { MODULES } from "./nav";
import { usePreferences, type Density, type ThemePref } from "./Preferences";

export interface PaletteCommand {
  id: string;
  label: string;
  group: "Modules" | "Commands" | "Entities" | "Ask";
  icon: IconName;
  hint?: string;
  keywords?: string[];
  run: () => void;
}

function useDebounced<T>(v: T, ms: number): T {
  const [d, setD] = useState(v);
  useEffect(() => {
    const t = setTimeout(() => setD(v), ms);
    return () => clearTimeout(t);
  }, [v, ms]);
  return d;
}

function matches(q: string, c: PaletteCommand): boolean {
  if (!q) return true;
  const hay = `${c.label} ${c.hint ?? ""} ${(c.keywords ?? []).join(" ")}`.toLowerCase();
  return q
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean)
    .every((tok) => hay.includes(tok));
}

export function CommandPalette({
  open,
  onClose,
  onShowShortcuts,
  extraCommands = [],
}: {
  open: boolean;
  onClose: () => void;
  onShowShortcuts: () => void;
  extraCommands?: PaletteCommand[];
}) {
  const router = useRouter();
  const prefs = usePreferences();
  const [q, setQ] = useState("");
  const [active, setActive] = useState(0);
  const listId = useId();
  const input = useRef<HTMLInputElement>(null);
  const dq = useDebounced(q.trim(), 200);
  const search = useGraphSearch(open ? dq : "");

  useEffect(() => {
    if (open) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- reset the palette each time it opens
      setQ("");
      setActive(0);
      setTimeout(() => input.current?.focus(), 0);
    }
  }, [open]);

  const go = (href: string) => {
    onClose();
    router.push(href);
  };

  const base = useMemo<PaletteCommand[]>(() => {
    const mods: PaletteCommand[] = MODULES.map((m) => ({
      id: `mod-${m.id}`,
      label: m.label,
      group: "Modules",
      icon: m.icon,
      hint: `g ${m.chord}`,
      keywords: m.keywords,
      run: () => go(m.href),
    }));
    const themes: ThemePref[] = ["system", "light", "dark"];
    const densities: Density[] = ["compact", "default", "comfortable"];
    const cmds: PaletteCommand[] = [
      ...themes.map((t) => ({ id: `theme-${t}`, label: `Theme: ${t}`, group: "Commands" as const, icon: (t === "dark" ? "moon" : t === "light" ? "sun" : "monitor") as IconName, keywords: ["theme", "dark", "light", "appearance"], run: () => { prefs.set({ theme: t }); onClose(); } })),
      ...densities.map((d) => ({ id: `density-${d}`, label: `Density: ${d}`, group: "Commands" as const, icon: "table" as IconName, keywords: ["density", "rows", "compact"], run: () => { prefs.set({ density: d }); onClose(); } })),
      { id: "shortcuts-toggle", label: prefs.shortcuts ? "Turn off single-key shortcuts" : "Turn on single-key shortcuts", group: "Commands", icon: "keyboard", keywords: ["keyboard", "shortcuts"], run: () => { prefs.set({ shortcuts: !prefs.shortcuts }); onClose(); } },
      { id: "shortcuts-sheet", label: "Show keyboard shortcuts", group: "Commands", icon: "keyboard", hint: "?", keywords: ["help", "keys"], run: () => { onClose(); onShowShortcuts(); } },
    ];
    return [...mods, ...extraCommands, ...cmds];
    // go/prefs are stable enough for the palette's lifetime; recomputed on open
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, prefs.shortcuts, extraCommands]);

  const entities: PaletteCommand[] = useMemo(() => {
    if (dq.length < 2 || !search.data) return [];
    return search.data.items.slice(0, 8).map((it) => ({
      id: `ent-${it.node_id}`,
      label: String(it.node?.label ?? it.node_id),
      group: "Entities" as const,
      icon: "graph" as IconName,
      hint: String(it.node?.cls ?? it.node_id.split(":")[0] ?? ""),
      run: () => go(`/graph?focus=${encodeURIComponent(it.node_id)}`),
    }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dq, search.data]);

  const items = useMemo(() => {
    const filtered = base.filter((c) => matches(q.trim(), c));
    const ask: PaletteCommand[] = q.trim()
      ? [{ id: "ask", label: `Ask: “${q.trim()}”`, group: "Ask", icon: "copilot", run: () => go(`/copilot?q=${encodeURIComponent(q.trim())}`) }]
      : [];
    // "Ask instead" leads when nothing else matches (DESIGN §9 CommandPalette).
    return filtered.length || entities.length ? [...filtered, ...entities, ...ask] : ask;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [base, entities, q]);

  const clamped = Math.min(active, Math.max(0, items.length - 1));

  const onKey = (e: KeyboardEvent) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActive((a) => Math.min(a + 1, items.length - 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActive((a) => Math.max(a - 1, 0));
    } else if (e.key === "Enter") {
      e.preventDefault();
      items[clamped]?.run();
    }
  };

  let lastGroup = "";
  return (
    <Dialog open={open} onClose={onClose} title="Command palette" hideTitle position="top" className="w-[min(640px,calc(100vw-32px))]">
      <div className="flex items-center gap-2 px-3 h-12 border-b border-line">
        <Icon name="search" size={18} className="text-muted" />
        <input
          ref={input}
          value={q}
          onChange={(e) => {
            setQ(e.target.value);
            setActive(0);
          }}
          onKeyDown={onKey}
          role="combobox"
          aria-expanded="true"
          aria-controls={listId}
          aria-activedescendant={items[clamped] ? `${listId}-${items[clamped]!.id}` : undefined}
          aria-label="Search modules, entities and commands, or type a question"
          placeholder="Go to a module, find an asset, or type a question"
          className="flex-1 h-full bg-transparent text-body-long outline-none placeholder:text-muted"
          autoComplete="off"
          spellCheck={false}
        />
        <Kbd>Esc</Kbd>
      </div>
      <ul id={listId} role="listbox" aria-label="Results" className="max-h-[50vh] overflow-y-auto py-1">
        {items.map((c, i) => {
          const header = c.group !== lastGroup ? c.group : null;
          lastGroup = c.group;
          return (
            <li key={c.id} role="presentation">
              {header ? <div className="px-3 pt-2 pb-1 text-label text-muted" role="presentation">{header}</div> : null}
              <div
                id={`${listId}-${c.id}`}
                role="option"
                aria-selected={i === clamped}
                onPointerMove={() => setActive(i)}
                onClick={() => c.run()}
                className={cn("flex items-center gap-3 h-9 px-3 cursor-pointer text-body", i === clamped ? "bg-selected text-primary" : "text-primary")}
              >
                <Icon name={c.icon} size={16} className="text-secondary shrink-0" />
                <span className="truncate flex-1">{c.label}</span>
                {c.hint ? <span className="text-meta text-muted font-mono">{c.hint}</span> : null}
              </div>
            </li>
          );
        })}
      </ul>
      <div className="flex items-center gap-3 px-3 h-8 border-t border-line-subtle text-meta text-muted">
        {dq.length >= 2 && search.isFetching ? <span role="status">Searching the knowledge graph…</span> : null}
        {dq.length >= 2 && search.isError ? <span className="text-sev-medium-fg">Entity search unavailable: backend did not answer.</span> : null}
        <span className="ml-auto hidden sm:inline">↑↓ to move, Enter to open</span>
      </div>
    </Dialog>
  );
}
