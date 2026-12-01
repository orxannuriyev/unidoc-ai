"use client";
/**
 * Toasts only confirm actions the user took ("Mapping accepted", "Version v12 published").
 * Errors live where they happened, not in toasts (DESIGN §9). Announced via a polite live region.
 */
import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode } from "react";
import { IconButton } from "./Button";

interface Toast {
  id: number;
  message: ReactNode;
  action?: { label: string; onClick: () => void };
}

const Ctx = createContext<{ push: (t: Omit<Toast, "id"> & { durationMs?: number }) => void } | null>(null);

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const seq = useRef(0);
  const dismiss = useCallback((id: number) => setToasts((t) => t.filter((x) => x.id !== id)), []);
  const push = useCallback(
    ({ durationMs = 5000, ...t }: Omit<Toast, "id"> & { durationMs?: number }) => {
      const id = ++seq.current;
      setToasts((list) => [...list.slice(-3), { ...t, id }]);
      if (durationMs > 0) setTimeout(() => dismiss(id), durationMs);
    },
    [dismiss],
  );
  const value = useMemo(() => ({ push }), [push]);
  return (
    <Ctx.Provider value={value}>
      {children}
      <div aria-live="polite" role="status" className="fixed bottom-4 right-4 left-4 sm:left-auto z-50 flex flex-col gap-2 items-stretch sm:items-end pointer-events-none" data-print="hide">
        {toasts.map((t) => (
          <div key={t.id} className="pointer-events-auto flex items-center gap-3 min-h-10 pl-3 pr-1 rounded-sm border border-line bg-raised shadow-e2 text-body text-primary sm:max-w-sm">
            <span className="flex-1">{t.message}</span>
            {t.action ? (
              <button type="button" className="text-label text-accent-fg underline underline-offset-2" onClick={() => { t.action!.onClick(); dismiss(t.id); }}>
                {t.action.label}
              </button>
            ) : null}
            <IconButton icon="close" label="Dismiss" size="sm" onClick={() => dismiss(t.id)} />
          </div>
        ))}
      </div>
    </Ctx.Provider>
  );
}

export function useToast() {
  const c = useContext(Ctx);
  if (!c) throw new Error("useToast must be used inside <ToastProvider>");
  return c;
}
