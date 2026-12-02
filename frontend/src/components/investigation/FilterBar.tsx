"use client";

/**
 * The filters an investigation applied, in plain language — and editable: change the period, add or remove the
 * comparison, remove a condition or an entity, then the same question is re-run with those filters (the backend
 * only narrows or removes what the question said; it never invents a filter).
 */
import { useState } from "react";
import { useRouter } from "next/navigation";
import { useMutation } from "@tanstack/react-query";
import * as ep from "@/lib/api/endpoints";
import { Icon } from "@/components/ui/Icon";
import { ErrorState, InlineLoading } from "@/components/ui/States";
import { useTx } from "@/lib/i18n";
import { cn } from "@/lib/cn";
import type { Answer, AnswerFilter, FilterOverrides } from "@/lib/api/types";

const TONE: Record<AnswerFilter["kind"], string> = {
  period: "bg-accent-subtle text-accent-fg ring-accent-fg/20",
  compare: "bg-indigo-500/10 text-indigo-700 ring-indigo-500/20 dark:text-indigo-300",
  entity: "bg-emerald-500/10 text-emerald-800 ring-emerald-500/20 dark:text-emerald-300",
  condition: "bg-amber-500/10 text-amber-800 ring-amber-500/25 dark:text-amber-300",
  quality: "bg-sunken text-secondary ring-line-subtle",
};
const ICON: Record<AnswerFilter["kind"], "clock" | "chart" | "target" | "filter" | "shield"> = {
  period: "clock", compare: "chart", entity: "target", condition: "filter", quality: "shield",
};

export function FilterBar({ answer }: { answer: Answer & { conversation_id?: string | null } }) {
  const tx = useTx();
  const router = useRouter();
  const filters = answer.filters ?? [];
  const period = filters.find((f) => f.kind === "period");
  const hasCompare = filters.some((f) => f.kind === "compare");
  const [edit, setEdit] = useState(false);
  const [start, setStart] = useState(period?.start ?? "");
  const [end, setEnd] = useState(period?.end ?? "");
  const [open, setOpen] = useState<string | null>(null);

  const rerun = useMutation({
    mutationFn: (change: FilterOverrides) => {
      const prev = answer.overrides ?? {};
      const overrides: FilterOverrides = {
        ...prev, ...change,
        remove_terms: Array.from(new Set([...(prev.remove_terms ?? []), ...(change.remove_terms ?? [])])),
        remove_entities: Array.from(new Set([...(prev.remove_entities ?? []), ...(change.remove_entities ?? [])])),
      };
      return ep.askCopilot({ question: answer.question, mode: answer.mode === "llm" ? "llm" : "offline", overrides });
    },
    onSuccess: (r) => router.push(`/investigations/${r.answer_id}`),
  });

  if (!filters.length) return null;
  const busy = rerun.isPending;

  return (
    <div className="mt-2">
      <div className="flex flex-wrap items-center gap-1.5">
        {filters.map((f) => (
          <span key={f.id} className={cn("group inline-flex max-w-full items-center gap-1 rounded-lg py-1 pl-2 pr-1 text-[12.5px] font-medium ring-1", TONE[f.kind])}>
            <Icon name={ICON[f.kind]} size={12} />
            <button type="button" onClick={() => setOpen(open === f.id ? null : f.id)} className="truncate text-left" title={f.detail ?? undefined}>
              {f.label}
            </button>
            {f.editable && f.kind === "period" && (
              <button type="button" disabled={busy} onClick={() => setEdit((x) => !x)} aria-label={tx("Change period", "Dövrü dəyiş")}
                className="grid h-5 w-5 place-items-center rounded-md hover:bg-black/5 dark:hover:bg-white/10"><Icon name="cog" size={11} /></button>
            )}
            {f.removable && (
              <button type="button" disabled={busy} aria-label={tx("Remove filter", "Filtri sil")}
                onClick={() => rerun.mutate(f.kind === "compare" ? { compare: false } : f.kind === "entity" ? { remove_entities: [f.id] } : { remove_terms: [f.id] })}
                className="grid h-5 w-5 place-items-center rounded-md hover:bg-black/5 disabled:opacity-40 dark:hover:bg-white/10"><Icon name="close" size={11} /></button>
            )}
            {!f.removable && !f.editable && <span className="w-1" />}
          </span>
        ))}
        {period?.can_compare && !hasCompare && (
          <button type="button" disabled={busy} onClick={() => rerun.mutate({ compare: true })}
            className="inline-flex items-center gap-1 rounded-lg border border-dashed border-line px-2 py-1 text-[12.5px] font-medium text-secondary hover:text-primary disabled:opacity-40">
            <Icon name="plus" size={12} />{tx("Compare with previous period", "Əvvəlki dövrlə müqayisə et")}
          </button>
        )}
        {answer.overrides && (
          <span className="rounded-md bg-sunken px-2 py-0.5 text-[11.5px] text-muted">{tx("filters changed by you", "filtrləri siz dəyişmisiniz")}</span>
        )}
      </div>

      {open && (() => {
        const f = filters.find((x) => x.id === open);
        if (!f || (!f.detail && !f.sql?.length)) return null;
        return (
          <div className="nx-anim mt-2 rounded-lg bg-sunken/70 px-3 py-2 text-[13px] text-primary">
            <span className="font-semibold">{f.label}:</span> {f.detail ?? ""}
            {f.sql?.length ? <code className="mt-1 block break-words font-mono text-[11.5px] text-muted">{f.sql.join(" AND ")}</code> : null}
          </div>
        );
      })()}

      {edit && period && (
        <form className="nx-anim mt-2 flex flex-wrap items-end gap-2 rounded-lg bg-sunken/70 px-3 py-2"
          onSubmit={(e) => { e.preventDefault(); if (start && end && start <= end) rerun.mutate({ period: { start, end } }); }}>
          <label className="text-[12.5px] text-secondary">{tx("From", "Başlanğıc")}
            <input type="date" value={start} onChange={(e) => setStart(e.target.value)} className="mt-0.5 block h-9 rounded-lg border border-line bg-surface px-2 text-[13.5px] text-primary" />
          </label>
          <label className="text-[12.5px] text-secondary">{tx("To (inclusive)", "Son (daxil)")}
            <input type="date" value={end} onChange={(e) => setEnd(e.target.value)} className="mt-0.5 block h-9 rounded-lg border border-line bg-surface px-2 text-[13.5px] text-primary" />
          </label>
          <button type="submit" disabled={busy || !start || !end || start > end}
            className="inline-flex h-9 items-center gap-1.5 rounded-lg bg-accent-fill px-3 text-[13px] font-semibold text-accent-on hover:bg-accent-hover disabled:opacity-50">
            <Icon name="refresh" size={13} />{tx("Recalculate", "Yenidən hesabla")}
          </button>
        </form>
      )}
      {busy && <div className="mt-2"><InlineLoading label={tx("Recalculating with the changed filters…", "Dəyişdirilmiş filtrlərlə yenidən hesablanır…")} /></div>}
      {rerun.isError && <div className="mt-2"><ErrorState error={rerun.error} /></div>}
    </div>
  );
}
