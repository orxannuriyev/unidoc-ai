"use client";
/**
 * Global keyboard layer (DESIGN §7.3): ⌘K / Ctrl K palette, `/` focus Ask, `g` + letter go to module,
 * `?` shortcut sheet. Single-key shortcuts can be turned off (WCAG 2.1.4) via preferences.
 * Module-level keys (j/k, e, x, t, [ ], a/r/s) belong to the modules that own the focused surface.
 */
import { useEffect, useRef } from "react";
import { useRouter } from "next/navigation";
import { Dialog } from "@/components/ui/Dialog";
import { Kbd } from "@/components/ui/Button";
import { MODULES } from "./nav";
import { usePreferences } from "./Preferences";

function isTyping(t: EventTarget | null): boolean {
  const el = t as HTMLElement | null;
  if (!el) return false;
  return el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName);
}

export function useGlobalShortcuts({ openPalette, openSheet }: { openPalette: () => void; openSheet: () => void }) {
  const router = useRouter();
  const { shortcuts } = usePreferences();
  const pendingG = useRef<number | null>(null);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        openPalette();
        return;
      }
      if (!shortcuts || e.metaKey || e.ctrlKey || e.altKey || isTyping(e.target) || document.querySelector("dialog[open]")) return;
      if (e.key === "/") {
        const ask = document.getElementById("nx-ask") as HTMLInputElement | null;
        if (ask) {
          e.preventDefault();
          ask.focus();
        }
        return;
      }
      if (e.key === "?") {
        e.preventDefault();
        openSheet();
        return;
      }
      if (pendingG.current !== null) {
        window.clearTimeout(pendingG.current);
        pendingG.current = null;
        const m = MODULES.find((x) => x.chord === e.key.toLowerCase());
        if (m) {
          e.preventDefault();
          router.push(m.href);
        }
        return;
      }
      if (e.key === "g") {
        pendingG.current = window.setTimeout(() => (pendingG.current = null), 1200);
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [router, shortcuts, openPalette, openSheet]);
}

const GLOBAL_KEYS: [string[], string][] = [
  [["⌘", "K"], "Command palette (Ctrl K on Windows and Linux)"],
  [["/"], "Focus the Ask field"],
  [["?"], "This sheet"],
  [["Esc"], "Close drawer or dialog"],
];

const MODULE_KEYS: [string[], string][] = [
  [["j"], "Next row or claim"],
  [["k"], "Previous row or claim"],
  [["e"], "Open evidence for the focused claim or number"],
  [["."], "Pin the focused claim's thread"],
  [["t"], "Toggle chart and table"],
  [["x"], "Search around the focused graph node"],
  [["[", "]"], "Step the time cursor"],
  [["a", "r", "s"], "Review queue: accept, reject, skip"],
];

export function ShortcutSheet({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { shortcuts, set } = usePreferences();
  const row = ([keys, text]: [string[], string]) => (
    <li key={text} className="flex items-center justify-between gap-4 h-8 border-b border-line-subtle">
      <span className="text-body">{text}</span>
      <span className="flex gap-1">{keys.map((k) => <Kbd key={k}>{k}</Kbd>)}</span>
    </li>
  );
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="Keyboard shortcuts"
      footer={
        <label className="mr-auto inline-flex items-center gap-2 text-body">
          <input type="checkbox" checked={shortcuts} onChange={(e) => set({ shortcuts: e.target.checked })} className="size-4 accent-[var(--nx-accent-fill)]" />
          Single-key shortcuts on
        </label>
      }
    >
      <div className="grid gap-6 p-4 sm:grid-cols-2">
        <section>
          <h3 className="text-label text-secondary mb-1">Everywhere</h3>
          <ul>{GLOBAL_KEYS.map(row)}</ul>
          <h3 className="text-label text-secondary mt-4 mb-1">Go to (press g, then)</h3>
          <ul>{MODULES.map((m) => row([[m.chord], m.label]))}</ul>
        </section>
        <section>
          <h3 className="text-label text-secondary mb-1">Inside a module</h3>
          <ul>{MODULE_KEYS.map(row)}</ul>
        </section>
      </div>
    </Dialog>
  );
}
