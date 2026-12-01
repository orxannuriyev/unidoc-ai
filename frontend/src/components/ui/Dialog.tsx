"use client";
/**
 * Modal dialog on the native <dialog> element: built-in focus trap, Esc to close, inert background.
 * Floating layer → radius 4 px, elevation e2, raised background. No blur (DESIGN §13).
 */
import { useEffect, useId, useRef, type ReactNode } from "react";
import { cn } from "@/lib/cn";
import { IconButton } from "./Button";

export function Dialog({
  open,
  onClose,
  title,
  children,
  className,
  footer,
  hideTitle = false,
  position = "center",
}: {
  open: boolean;
  onClose: () => void;
  title: string;
  children: ReactNode;
  footer?: ReactNode;
  className?: string;
  hideTitle?: boolean;
  position?: "center" | "top";
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();

  useEffect(() => {
    const d = ref.current;
    if (!d) return;
    if (open && !d.open) d.showModal();
    if (!open && d.open) d.close();
  }, [open]);

  return (
    <dialog
      ref={ref}
      aria-labelledby={titleId}
      onClose={onClose}
      onCancel={(e) => {
        e.preventDefault();
        onClose();
      }}
      onClick={(e) => {
        if (e.target === ref.current) onClose();
      }}
      className={cn(
        "m-auto p-0 bg-raised text-primary rounded-sm border border-line shadow-e2 w-[min(560px,calc(100vw-32px))] max-h-[min(80vh,720px)]",
        position === "top" && "mt-[12vh]",
        className,
      )}
    >
      {open ? (
        <div className="flex flex-col max-h-[inherit]">
          <header className={cn("flex items-center justify-between gap-3 px-4 h-11 border-b border-line-subtle", hideTitle && "sr-only")}>
            <h2 id={titleId} className="text-title-pane">
              {title}
            </h2>
            <IconButton icon="close" label="Close" size="sm" onClick={onClose} />
          </header>
          <div className="min-h-0 overflow-auto">{children}</div>
          {footer ? <footer className="flex justify-end gap-2 px-4 py-3 border-t border-line-subtle">{footer}</footer> : null}
        </div>
      ) : null}
    </dialog>
  );
}
