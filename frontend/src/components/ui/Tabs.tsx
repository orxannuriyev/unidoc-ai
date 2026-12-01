"use client";
import { useId, useRef, type KeyboardEvent, type ReactNode } from "react";
import { cn } from "@/lib/cn";

export interface TabItem<T extends string = string> {
  id: T;
  label: ReactNode;
  /** small trailing count, e.g. pending reviews */
  count?: number;
  disabled?: boolean;
}

/**
 * WAI-ARIA tabs with roving focus (←/→/Home/End). Selected tab = 2 px accent rule under the label,
 * not a filled pill. Controlled: the module owns the state (often in the URL).
 */
export function Tabs<T extends string>({
  items,
  value,
  onChange,
  label,
  className,
}: {
  items: TabItem<T>[];
  value: T;
  onChange: (id: T) => void;
  label: string;
  className?: string;
}) {
  const base = useId();
  const refs = useRef<(HTMLButtonElement | null)[]>([]);
  const enabled = items.filter((i) => !i.disabled);

  const onKey = (e: KeyboardEvent) => {
    const idx = enabled.findIndex((i) => i.id === value);
    let next = idx;
    if (e.key === "ArrowRight") next = (idx + 1) % enabled.length;
    else if (e.key === "ArrowLeft") next = (idx - 1 + enabled.length) % enabled.length;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = enabled.length - 1;
    else return;
    e.preventDefault();
    const target = enabled[next];
    if (!target) return;
    onChange(target.id);
    refs.current[items.indexOf(target)]?.focus();
  };

  return (
    <div role="tablist" aria-label={label} onKeyDown={onKey} className={cn("inline-flex max-w-full items-center gap-1 overflow-x-auto rounded-2xl border border-line-subtle bg-surface p-1.5 shadow-[0_1px_3px_rgba(15,29,49,0.05)]", className)}>
      {items.map((t, i) => {
        const selected = t.id === value;
        return (
          <button
            key={t.id}
            ref={(el) => {
              refs.current[i] = el;
            }}
            role="tab"
            type="button"
            id={`${base}-tab-${t.id}`}
            aria-selected={selected}
            aria-controls={`${base}-panel-${t.id}`}
            tabIndex={selected ? 0 : -1}
            disabled={t.disabled}
            onClick={() => onChange(t.id)}
            className={cn(
              "relative h-10 shrink-0 rounded-xl px-4 text-[15px] inline-flex items-center gap-1.5 whitespace-nowrap",
              selected ? "bg-accent-fill text-accent-on font-semibold shadow-[0_4px_12px_rgba(37,99,235,0.25)]" : "text-secondary hover:bg-hover hover:text-primary",
              "disabled:opacity-55",
            )}
          >
            {t.label}
            {t.count !== undefined && <span className={cn("rounded-full px-1.5 text-meta tnum", selected ? "bg-white/25 text-accent-on" : "bg-sunken text-muted")}>{t.count}</span>}
          </button>
        );
      })}
    </div>
  );
}

/** Pair with Tabs: pass the same `tabsId` returned by useId in the parent if you need aria wiring across components. */
export function TabPanel({ active, children, className, labelledBy }: { active: boolean; children: ReactNode; className?: string; labelledBy?: string }) {
  if (!active) return null;
  return (
    <div role="tabpanel" aria-labelledby={labelledBy} className={className} tabIndex={0}>
      {children}
    </div>
  );
}
