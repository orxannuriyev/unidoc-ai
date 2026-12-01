"use client";
/**
 * Lightweight popover / tooltip: anchored below its trigger, opens on click (and on hover/focus for `hover`),
 * closes on Esc and outside click. Floating layer → radius 4 px + elevation e1 (DESIGN §6.6).
 */
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { cn } from "@/lib/cn";

export function Popover({
  trigger,
  children,
  label,
  hover = false,
  align = "start",
  className,
  panelClassName,
}: {
  /** Render prop receives the props to spread onto the trigger button. */
  trigger: (p: { "aria-expanded": boolean; "aria-controls": string; onClick: () => void; "aria-haspopup": "dialog" }) => ReactNode;
  children: ReactNode;
  label: string;
  hover?: boolean;
  align?: "start" | "end";
  className?: string;
  panelClassName?: string;
}) {
  const [open, setOpen] = useState(false);
  const id = useId();
  const root = useRef<HTMLSpanElement>(null);
  const closeTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    if (!open) return;
    const onDoc = (e: PointerEvent) => {
      if (root.current && !root.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOpen(false);
        (root.current?.querySelector("[aria-controls]") as HTMLElement | null)?.focus();
      }
    };
    document.addEventListener("pointerdown", onDoc);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onDoc);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const hoverProps = hover
    ? {
        onPointerEnter: () => {
          if (closeTimer.current) clearTimeout(closeTimer.current);
          setOpen(true);
        },
        onPointerLeave: () => {
          closeTimer.current = setTimeout(() => setOpen(false), 120);
        },
        onFocus: () => setOpen(true),
        onBlur: (e: React.FocusEvent) => {
          if (!root.current?.contains(e.relatedTarget as Node)) setOpen(false);
        },
      }
    : {};

  return (
    <span ref={root} className={cn("relative inline-flex", className)} {...hoverProps}>
      {trigger({ "aria-expanded": open, "aria-controls": id, onClick: () => setOpen((o) => !o), "aria-haspopup": "dialog" })}
      {open ? (
        <div
          id={id}
          role="dialog"
          aria-label={label}
          className={cn(
            "absolute top-full mt-1 z-30 min-w-64 max-w-[min(420px,calc(100vw-32px))] rounded-sm border border-line bg-raised shadow-e1 p-3 text-body text-primary",
            align === "end" ? "right-0" : "left-0",
            panelClassName,
          )}
        >
          {children}
        </div>
      ) : null}
    </span>
  );
}
