"use client";
/**
 * Data states (DESIGN §9): loading = static placeholder rows (no shimmer), empty = instruction + next action,
 * error = what failed + how to retry, stale = version mismatch, abstention lives in the copilot module.
 */
import type { ReactNode } from "react";
import { cn } from "@/lib/cn";
import { describeError, isApiError } from "@/lib/api/client";
import { Button } from "./Button";
import { SeverityGlyph } from "./Glyph";

export function LoadingRows({ rows = 4, label = "Loading", className }: { rows?: number; label?: string; className?: string }) {
  return (
    <div role="status" aria-live="polite" className={cn("flex flex-col", className)}>
      <span className="sr-only">{label}…</span>
      {Array.from({ length: rows }, (_, i) => (
        <div key={i} className="h-row flex items-center gap-3 px-cell border-b border-line-subtle" aria-hidden>
          <span className="h-2 rounded-xs bg-active" style={{ width: `${28 + ((i * 17) % 40)}%` }} />
          <span className="h-2 rounded-xs bg-hover" style={{ width: `${12 + ((i * 11) % 20)}%` }} />
        </div>
      ))}
    </div>
  );
}

export function InlineLoading({ label = "Loading" }: { label?: string }) {
  return (
    <span role="status" className="text-meta text-muted">
      {label}…
    </span>
  );
}

export function EmptyState({ title, children, action, className }: { title: ReactNode; children?: ReactNode; action?: ReactNode; className?: string }) {
  return (
    <div className={cn("flex flex-col items-start gap-2 p-4 measure", className)}>
      <p className="text-title-pane text-primary">{title}</p>
      {children ? <div className="text-body text-secondary">{children}</div> : null}
      {action ? <div className="pt-1">{action}</div> : null}
    </div>
  );
}

export function ErrorState({ error, onRetry, title, className }: { error: unknown; onRetry?: () => void; title?: string; className?: string }) {
  const d = describeError(error);
  const unreachable = isApiError(error) && error.isUnreachable;
  return (
    <div role="alert" className={cn("flex flex-col items-start gap-2 p-4 measure", className)}>
      <p className="flex items-center gap-2 text-title-pane text-primary">
        <SeverityGlyph severity={unreachable ? "medium" : "high"} />
        {title ?? d.title}
      </p>
      {title ? <p className="text-body text-secondary">{d.title}</p> : null}
      {d.hint ? <p className="text-body text-secondary">{d.hint}</p> : null}
      {onRetry ? (
        <Button size="sm" icon="refresh" onClick={onRetry}>
          Retry
        </Button>
      ) : null}
    </div>
  );
}

/** Version-mismatch banner (DESIGN §8.4 "Stale"). */
export function StaleBanner({ shownVersion, currentVersion, onRerun, onKeep }: { shownVersion: string; currentVersion: string; onRerun?: () => void; onKeep?: () => void }) {
  return (
    <div role="status" className="flex flex-wrap items-center gap-3 px-4 py-2 border-b border-line bg-sev-medium-subtle text-body">
      <SeverityGlyph severity="medium" />
      <span>
        This reflects <span className="font-mono">{shownVersion}</span>. Data is now <span className="font-mono">{currentVersion}</span>.
      </span>
      {onRerun ? (
        <Button size="sm" onClick={onRerun}>
          Re-run on {currentVersion}
        </Button>
      ) : null}
      {onKeep ? (
        <Button size="sm" variant="ghost" onClick={onKeep}>
          Keep {shownVersion}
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
  if (isEmpty?.(data)) return <>{empty ?? <EmptyState title="Nothing here yet" />}</>;
  return <>{children(data)}</>;
}
