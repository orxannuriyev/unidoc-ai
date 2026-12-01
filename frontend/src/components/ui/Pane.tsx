"use client";
/**
 * Panes: flat, edge-to-edge regions joined by 1 px rules on the canvas grey (DESIGN §3A, §6.6).
 * No floating cards, no shadows, radius 0. Each Pane is a labelled landmark region (F6 cycles panes).
 */
import { useCallback, useEffect, useId, useRef, useState, type CSSProperties, type KeyboardEvent, type ReactNode } from "react";
import { cn } from "@/lib/cn";

export function Pane({
  title,
  actions,
  meta,
  children,
  className,
  bodyClassName,
  flush = false,
  as: Tag = "section",
}: {
  title?: ReactNode;
  /** right-aligned header controls */
  actions?: ReactNode;
  /** provenance / secondary line under the title */
  meta?: ReactNode;
  children?: ReactNode;
  className?: string;
  bodyClassName?: string;
  /** no body padding (tables, charts, canvases) */
  flush?: boolean;
  as?: "section" | "div" | "aside";
}) {
  const id = useId();
  return (
    <Tag aria-labelledby={title ? id : undefined} data-pane className={cn("nx-card nx-pane nx-anim flex flex-col min-w-0 min-h-0 overflow-hidden", className)}>
      {title || actions ? (
        <header className="flex items-start justify-between gap-3 px-5 pt-4 pb-3 border-b border-line-subtle">
          <div className="min-w-0">
            {title ? (
              <h2 id={id} className="text-title-pane text-primary truncate">
                {title}
              </h2>
            ) : null}
            {meta ? <div className="text-meta text-muted mt-1 max-w-[70ch]">{meta}</div> : null}
          </div>
          {actions ? <div className="flex items-center gap-1 shrink-0">{actions}</div> : null}
        </header>
      ) : null}
      <div className={cn("min-h-0 flex-1", !flush && "p-5", bodyClassName)}>{children}</div>
    </Tag>
  );
}

/**
 * PaneGrid: CSS grid whose 1 px gaps show the divider colour — panes meet edge to edge.
 * Pass Tailwind grid-template classes via className (e.g. "lg:grid-cols-[1fr_420px]").
 */
export function PaneGrid({ children, className, style }: { children: ReactNode; className?: string; style?: CSSProperties }) {
  return (
    <div className={cn("nx-grid grid gap-4 min-h-0", className)} style={style}>
      {children}
    </div>
  );
}

/**
 * Two-pane horizontal split with a draggable, keyboard-operable separator (←/→ 16 px, Shift ×4, Home/End).
 * The size is in px for the *start* pane; persisted per `storageKey` in localStorage (best effort).
 */
export function SplitPane({
  start,
  end,
  initial = 420,
  min = 280,
  max = 900,
  storageKey,
  label = "Resize panes",
  className,
}: {
  start: ReactNode;
  end: ReactNode;
  initial?: number;
  min?: number;
  max?: number;
  storageKey?: string;
  label?: string;
  className?: string;
}) {
  const [size, setSize] = useState(initial);
  const dragging = useRef(false);
  const root = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!storageKey) return;
    try {
      const v = Number(localStorage.getItem(`nx.split.${storageKey}`));
      // eslint-disable-next-line react-hooks/set-state-in-effect -- one-time restore of a per-viewer preference after hydration
      if (v >= min && v <= max) setSize(v);
    } catch {
      /* storage unavailable */
    }
  }, [storageKey, min, max]);

  const commit = useCallback(
    (v: number) => {
      const clamped = Math.max(min, Math.min(max, v));
      setSize(clamped);
      if (storageKey) {
        try {
          localStorage.setItem(`nx.split.${storageKey}`, String(clamped));
        } catch {
          /* ignore */
        }
      }
    },
    [min, max, storageKey],
  );

  const onPointerDown = (e: React.PointerEvent) => {
    dragging.current = true;
    (e.target as HTMLElement).setPointerCapture(e.pointerId);
  };
  const onPointerMove = (e: React.PointerEvent) => {
    if (!dragging.current || !root.current) return;
    commit(e.clientX - root.current.getBoundingClientRect().left);
  };
  const onKey = (e: KeyboardEvent) => {
    const step = e.shiftKey ? 64 : 16;
    if (e.key === "ArrowLeft") commit(size - step);
    else if (e.key === "ArrowRight") commit(size + step);
    else if (e.key === "Home") commit(min);
    else if (e.key === "End") commit(max);
    else return;
    e.preventDefault();
  };

  return (
    <div ref={root} className={cn("flex min-h-0 min-w-0 flex-col md:flex-row bg-line gap-px", className)}>
      <div className="min-w-0 min-h-0 md:shrink-0 md:[width:var(--split)]" style={{ "--split": `${size}px` } as CSSProperties}>
        {start}
      </div>
      <div
        role="separator"
        aria-orientation="vertical"
        aria-label={label}
        aria-valuenow={size}
        aria-valuemin={min}
        aria-valuemax={max}
        tabIndex={0}
        onKeyDown={onKey}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={() => (dragging.current = false)}
        className="hidden md:block w-1 -mx-0.5 z-[1] cursor-col-resize hover:bg-line-strong focus-visible:bg-accent-fill"
      />
      <div className="min-w-0 min-h-0 flex-1">{end}</div>
    </div>
  );
}
