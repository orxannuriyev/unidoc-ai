"use client";
/**
 * Context bar (DESIGN §7.2, §5.8 "provenance is always on screen"): time window, Ask field (/),
 * and the provenance strip from GET /api/status (polled): warehouse version, as-of, Synthetic data badge,
 * LLM / Offline mode badge, backend health. Grey when healthy; colour only when something is wrong.
 */
import { useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { cn } from "@/lib/cn";
import { useStatus } from "@/lib/api/hooks";
import { API_BASE, describeError } from "@/lib/api/client";
import { formatTs } from "@/lib/format";
import { WINDOW_PRESETS, parseWindow, presetLabel } from "@/lib/time-window";
import { useT } from "@/lib/i18n";
import { IconButton, Kbd } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import { SeverityGlyph } from "@/components/ui/Glyph";
import { Popover } from "@/components/ui/Popover";
import { Dialog } from "@/components/ui/Dialog";
import { usePreferences, type ThemePref } from "./Preferences";
import { useTimeWindow } from "./TimeWindow";
import { NavList } from "./Rail";

export function ProvenanceStrip({ className }: { className?: string }) {
  const status = useStatus();
  const s = status.data;

  if (status.isPending) {
    return (
      <div className={cn("flex items-center gap-2 text-meta text-muted", className)} role="status">
        Connecting to backend…
      </div>
    );
  }

  if (status.isError) {
    const d = describeError(status.error);
    return (
      <div className={cn("flex items-center gap-2 min-w-0", className)} role="status" aria-live="polite">
        <span className="inline-flex items-center gap-1.5 h-6 px-1.5 rounded-xs bg-sev-medium-subtle text-sev-medium-fg text-label whitespace-nowrap" title={d.hint ?? d.title}>
          <SeverityGlyph severity="medium" size={10} />
          {d.title}
        </span>
        <span className="text-meta text-muted whitespace-nowrap hidden lg:inline">{API_BASE}</span>
        <button type="button" className="text-meta text-accent-fg underline underline-offset-2 whitespace-nowrap" onClick={() => void status.refetch()}>
          Retry now
        </button>
      </div>
    );
  }

  const wh = s?.warehouse;
  const llm = s?.llm;
  const building = s?.jobs?.active_build;
  return <ProvenanceView wh={wh} llmOn={Boolean(llm?.available)} synthetic={Boolean(s?.synthetic)} building={Boolean(building)} graphDown={Boolean(s?.graph && !s.graph.loaded)} message={s?.message} className={className} />;
}

function ProvenanceView({ wh, llmOn, synthetic, building, graphDown, message, className }: {
  wh: { version?: string | null; as_of?: string | null; as_of_source?: string | null; ready?: boolean } | undefined;
  llmOn: boolean; synthetic: boolean; building: boolean; graphDown: boolean; message?: string; className?: string;
}) {
  const { t } = useT();
  return (
    <div className={cn("flex items-center gap-2 min-w-0", className)} aria-label="Data provenance">
      <span className="inline-flex items-center gap-2 text-meta text-secondary whitespace-nowrap" title={`${t("bar.dataVersion")} ${wh?.version ?? "—"}${wh?.as_of_source ? ` · ${wh.as_of_source}` : ""}`}>
        <span className="nx-live-dot" aria-hidden />
        {t("bar.asOf")} <span className="tnum font-semibold text-primary">{wh?.as_of ? formatTs(wh.as_of) : "—"}</span>
      </span>
      {synthetic ? <span className="nx-tone-chip nx-tone-watch" title="Synthetic demonstration data">{t("bar.synthetic")}</span> : null}
      <span className={cn("nx-tone-chip", llmOn ? "nx-tone-good" : "nx-tone-neutral")}>{llmOn ? t("bar.ai") : t("bar.noAi")}</span>
      {building ? <span className="text-meta text-secondary whitespace-nowrap" role="status">Build…</span> : null}
      {!wh?.ready ? (
        <span className="inline-flex items-center gap-1 text-meta text-sev-medium-fg whitespace-nowrap" title={message}>
          <SeverityGlyph severity="medium" size={10} />
          No published warehouse yet
        </span>
      ) : null}
      {graphDown ? (
        <span className="inline-flex items-center gap-1 text-meta text-sev-medium-fg whitespace-nowrap">
          <SeverityGlyph severity="medium" size={10} />
          Graph unavailable
        </span>
      ) : null}
    </div>
  );
}

export function LangSwitch() {
  const { lang, set } = usePreferences();
  return (
    <div role="radiogroup" aria-label="Language / Dil" className="inline-flex overflow-hidden rounded-full border border-line bg-sunken p-0.5">
      {(["az", "en"] as const).map((l) => (
        <button
          key={l}
          type="button"
          role="radio"
          aria-checked={lang === l}
          onClick={() => set({ lang: l })}
          className={cn("h-6 rounded-full px-2.5 text-label font-semibold uppercase transition-colors", lang === l ? "bg-accent-fill text-accent-on" : "text-secondary hover:text-primary")}
        >
          {l}
        </button>
      ))}
    </div>
  );
}

export function TimeWindowPicker() {
  const { t, lang } = useT();
  const { expr, resolved, setExpr, anchor } = useTimeWindow();
  const [draft, setDraft] = useState(expr);
  const [error, setError] = useState<string | null>(null);

  const apply = (value: string) => {
    const r = parseWindow(value);
    if ("error" in r) {
      setError(r.error);
      return false;
    }
    setError(null);
    setExpr(value);
    return true;
  };

  return (
    <Popover
      label="Time window"
      trigger={(p) => (
        <button
          type="button"
          {...p}
          onClick={() => {
            setDraft(expr);
            setError(null);
            p.onClick();
          }}
          className="inline-flex items-center gap-1.5 h-7 px-2 rounded-xs border border-line-strong bg-surface text-label text-primary hover:bg-hover whitespace-nowrap"
          suppressHydrationWarning
          title={resolved ? `${resolved.start.toLocaleString()} → ${resolved.end.toLocaleString()}` : undefined}
        >
          <span className="sr-only">Time window:</span>
          <span className="text-label">{t("bar.period")}: {presetLabel(expr, lang)}</span>
          <Icon name="chevronDown" size={14} />
        </button>
      )}
    >
      <form
        className="flex flex-col gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          apply(draft);
        }}
      >
        <label htmlFor="nx-win" className="text-label text-secondary">
          Window (start..end)
        </label>
        <input
          id="nx-win"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          aria-invalid={!!error || undefined}
          aria-describedby="nx-win-help"
          className="h-8 px-2 rounded-xs border border-line-strong bg-sunken font-mono text-locator aria-[invalid=true]:border-sev-critical-fg"
          spellCheck={false}
          autoComplete="off"
        />
        <p id="nx-win-help" className={cn("text-meta", error ? "text-sev-critical-fg" : "text-muted")}>
          {error ?? `t today, y yesterday, * now, *-8h, t-7d, or ISO dates. Relative times count from ${anchor.source === "data" ? "the data's as-of time" : "the current time"}.`}
        </p>
        <ul className="flex flex-col border-t border-line-subtle pt-1">
          {WINDOW_PRESETS.map((p) => (
            <li key={p.expr}>
              <button
                type="button"
                onClick={() => {
                  setDraft(p.expr);
                  apply(p.expr);
                }}
                className={cn("w-full flex justify-between gap-4 h-7 px-1 text-body hover:bg-hover", p.expr === expr && "font-semibold")}
              >
                {presetLabel(p.expr, lang)}
                <span className="font-mono text-locator text-muted">{p.expr}</span>
              </button>
            </li>
          ))}
        </ul>
        {resolved ? (
          <p className="text-meta text-muted tnum">
            {formatTs(resolved.start.toISOString())} → {formatTs(resolved.end.toISOString())}
          </p>
        ) : null}
        <button type="submit" className="self-end h-7 px-3 rounded-xs bg-accent-fill text-accent-on text-label">
          Apply window
        </button>
      </form>
    </Popover>
  );
}

function AskField() {
  const { t } = useT();
  const router = useRouter();
  const [q, setQ] = useState("");
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const text = q.trim();
    if (!text) return;
    router.push(`/copilot?q=${encodeURIComponent(text)}`);
    setQ("");
  };
  return (
    <form role="search" onSubmit={submit} className="relative flex-1 min-w-0 max-w-md">
      <label htmlFor="nx-ask" className="sr-only">
        Ask the copilot
      </label>
      <Icon name="copilot" size={16} className="absolute left-2 top-1/2 -translate-y-1/2 text-muted pointer-events-none" />
      <input
        id="nx-ask"
        value={q}
        onChange={(e) => setQ(e.target.value)}
        placeholder={t("bar.ask")}
        autoComplete="off"
        className="w-full h-7 pl-7 pr-2 sm:pr-8 rounded-xs border border-line bg-sunken text-body placeholder:text-muted"
      />
      <span className="absolute right-1.5 top-1/2 -translate-y-1/2 hidden sm:block">
        <Kbd>/</Kbd>
      </span>
    </form>
  );
}

const THEME_NEXT: Record<ThemePref, ThemePref> = { system: "light", light: "dark", dark: "system" };
const THEME_LABEL: Record<ThemePref, string> = { system: "Theme: system", light: "Theme: light", dark: "Theme: dark" };

export function ContextBar({ onOpenPalette }: { onOpenPalette: () => void }) {
  const { theme, set } = usePreferences();
  const [navOpen, setNavOpen] = useState(false);
  return (
    <header data-print="hide" className="shrink-0 bg-surface/90 backdrop-blur border-b border-line">
      <div className="flex items-center gap-2 h-14 px-2 md:px-4">
        <IconButton icon="menu" label="Open modules menu" className="md:hidden" onClick={() => setNavOpen(true)} />
        <TimeWindowPicker />
        <AskField />
        <ProvenanceStrip className="hidden xl:flex ml-auto" />
        <div className="flex items-center gap-0.5 ml-auto xl:ml-2">
          <button
            type="button"
            onClick={onOpenPalette}
            className="inline-flex items-center gap-1.5 h-7 px-2 rounded-xs text-label text-secondary hover:bg-hover hover:text-primary"
            aria-label="Open command palette (Command K)"
          >
            <Icon name="search" size={16} />
            <span className="hidden sm:block">
              <Kbd>⌘K</Kbd>
            </span>
          </button>
          <LangSwitch />
          <IconButton
            icon={theme === "dark" ? "moon" : theme === "light" ? "sun" : "monitor"}
            label={`${THEME_LABEL[theme]}. Switch to ${THEME_NEXT[theme]}`}
            onClick={() => set({ theme: THEME_NEXT[theme] })}
          />
        </div>
      </div>
      {/* Below xl the provenance strip gets its own row and scrolls inside itself (DESIGN §12). */}
      <div className="xl:hidden flex items-center h-9 px-2 md:px-3 border-t border-line-subtle overflow-x-auto">
        <ProvenanceStrip />
      </div>
      <Dialog open={navOpen} onClose={() => setNavOpen(false)} title="Modules" className="m-0! mr-auto! h-full! max-h-none! w-[min(280px,85vw)]! rounded-none!">
        <nav aria-label="Modules" className="py-1">
          <NavList onNavigate={() => setNavOpen(false)} />
        </nav>
      </Dialog>
    </header>
  );
}
