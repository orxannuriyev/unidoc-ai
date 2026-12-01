"use client";
/**
 * Data states (DESIGN §9): loading = static placeholder rows (no shimmer), empty = instruction + next action,
 * error = what failed + how to retry, stale = version mismatch, abstention lives in the copilot module.
 */
import type { ReactNode } from "react";
import { cn } from "@/lib/cn";
import { useTx } from "@/lib/i18n";
import { describeError, isApiError } from "@/lib/api/client";
import { Button } from "./Button";
import { SeverityGlyph } from "./Glyph";

const ERROR_AZ: Record<string, { title: string; hint?: string }> = {
  "Backend unreachable": { title: "Serverə qoşulmaq olmur", hint: "Backend işləmir və ya cavab vermir. Bir az sonra yenidən cəhd edin." },
  "The request timed out": { title: "Sorğu çox uzun çəkdi", hint: "Server vaxtında cavab vermədi. Yenidən cəhd edin." },
  "Request cancelled": { title: "Sorğu ləğv edildi" },
  "Unreadable response": { title: "Cavab oxuna bilmədi" },
  "No published warehouse yet": { title: "Hələ data yüklənməyib", hint: "Data bölməsində fayl yükləyib “Data bazasını yenilə” düyməsini basın." },
  "LLM unavailable": { title: "AI hazırda əlçatan deyil", hint: "Qayda əsaslı (pulsuz) rejimdən istifadə edin." },
  "Unknown error": { title: "Naməlum xəta" },
};

function Spinner() {
  return <span aria-hidden className="inline-block size-4 animate-spin rounded-full border-2 border-[var(--nx-accent-fill)] border-t-transparent motion-reduce:animate-none" />;
}

export function LoadingRows({ rows = 4, label, className }: { rows?: number; label?: string; className?: string }) {
  const tx = useTx();
  return (
    <div role="status" aria-live="polite" className={cn("flex flex-col gap-3 p-5", className)}>
      <span className="sr-only">{label ?? tx("Loading", "Yüklənir")}…</span>
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} aria-hidden className="nx-thinking h-4 rounded-full bg-sunken" style={{ width: `${55 + ((i * 17) % 40)}%`, animationDelay: `${i * 120}ms` }} />
      ))}
    </div>
  );
}

export function InlineLoading({ label }: { label?: string }) {
  const tx = useTx();
  return (
    <span role="status" className="inline-flex items-center gap-2 text-[14px] text-secondary">
      <Spinner />
      {label ?? tx("Loading", "Yüklənir")}…
    </span>
  );
}

export function EmptyState({ title, children, action, className }: { title: ReactNode; children?: ReactNode; action?: ReactNode; className?: string }) {
  return (
    <div className={cn("flex flex-col items-center gap-2 px-6 py-10 text-center", className)}>
      <span aria-hidden className="mb-1 flex size-12 items-center justify-center rounded-2xl bg-accent-subtle text-[22px]">🗂️</span>
      <p className="text-[17px] font-semibold text-primary">{title}</p>
      {children ? <div className="max-w-md text-[15px] text-secondary">{children}</div> : null}
      {action ? <div className="pt-2">{action}</div> : null}
    </div>
  );
}

export function ErrorState({ error, onRetry, title, className }: { error: unknown; onRetry?: () => void; title?: string; className?: string }) {
  const tx = useTx();
  const raw = describeError(error);
  const az = ERROR_AZ[raw.title];
  const d = tx("en", "az") === "az" && az ? az : raw;
  const unreachable = isApiError(error) && error.isUnreachable;
  return (
    <div role="alert" className={cn("m-4 flex flex-col items-start gap-2 rounded-2xl border border-[#FECACA] bg-[#FEF2F2] p-5", className)}>
      <p className="flex items-center gap-2 text-[16px] font-semibold text-[#991B1B]">
        <SeverityGlyph severity={unreachable ? "medium" : "high"} />
        {title ?? d.title}
      </p>
      {title ? <p className="text-[15px] text-[#7F1D1D]">{d.title}</p> : null}
      {d.hint ? <p className="text-[15px] text-[#7F1D1D]">{d.hint}</p> : null}
      {onRetry ? (
        <Button size="sm" icon="refresh" onClick={onRetry}>
          {tx("Try again", "Yenidən cəhd et")}
        </Button>
      ) : null}
    </div>
  );
}

/** Version-mismatch banner. */
export function StaleBanner({ shownVersion, currentVersion, onRerun, onKeep }: { shownVersion: string; currentVersion: string; onRerun?: () => void; onKeep?: () => void }) {
  const tx = useTx();
  return (
    <div role="status" className="mx-4 mt-4 flex flex-wrap items-center gap-3 rounded-xl bg-sev-medium-subtle px-4 py-3 text-[15px] md:mx-6">
      <SeverityGlyph severity="medium" />
      <span>
        {tx(`This answer was calculated on data version ${shownVersion}; the data is now ${currentVersion}.`, `Bu cavab ${shownVersion} data versiyası üzərində hesablanıb; data artıq ${currentVersion}-dir.`)}
      </span>
      {onRerun ? (
        <Button size="sm" variant="primary" onClick={onRerun}>
          {tx("Re-run on current data", "Cari data ilə yenidən hesabla")}
        </Button>
      ) : null}
      {onKeep ? (
        <Button size="sm" variant="ghost" onClick={onKeep}>
          {tx("Keep", "Saxla")}
        </Button>
      ) : null}
    </div>
  );
}

/**
 * Renders a React Query result's states uniformly. `isEmpty` decides the empty state; children render data.
 */
export function QueryState<T>({
  query,
  isEmpty,
  empty,
  loadingRows = 4,
  children,
}: {
  query: { data: T | undefined; error: unknown; isPending: boolean; isError: boolean; refetch: () => unknown };
  isEmpty?: (d: T) => boolean;
  empty?: ReactNode;
  loadingRows?: number;
  children: (data: T) => ReactNode;
}) {
  if (query.isPending) return <LoadingRows rows={loadingRows} />;
  if (query.isError) return <ErrorState error={query.error} onRetry={() => void query.refetch()} />;
  const data = query.data as T;
  if (isEmpty?.(data)) return <>{empty ?? <EmptyState title="—" />}</>;
  return <>{children(data)}</>;
}
