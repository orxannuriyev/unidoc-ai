"use client";

/**
 * Living answer banner for a saved answer: compares the content fingerprints of exactly the source files the answer
 * used (backend /answers/{id}/freshness). If they changed, the user can re-validate: the same question is re-run on
 * the current data and the verified statements are compared before / after.
 */
import Link from "next/link";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import * as ep from "@/lib/api/endpoints";
import { Icon, IconTile } from "@/components/ui/Icon";
import { InlineLoading, ErrorState } from "@/components/ui/States";
import { useTx } from "@/lib/i18n";
import { cn } from "@/lib/cn";

function Comparison({ c, newId }: { c: ep.AnswerComparison; newId: string }) {
  const tx = useTx();
  const vb = c.verified_before, va = c.verified_after;
  return (
    <div className="nx-anim mt-4 space-y-4">
      <div className="grid gap-3 md:grid-cols-2">
        {[
          { t: tx(`Before (${c.version_before ?? "?"})`, `Əvvəl (${c.version_before ?? "?"})`), h: c.headline_before, v: vb, tone: "bg-sunken" },
          { t: tx(`Now (${c.version_after ?? "?"})`, `İndi (${c.version_after ?? "?"})`), h: c.headline_after, v: va, tone: "bg-accent-subtle" },
        ].map((x) => (
          <div key={x.t} className={cn("rounded-2xl p-4", x.tone)}>
            <p className="text-[12.5px] font-semibold uppercase tracking-wide text-secondary">{x.t}</p>
            <p className="mt-1 text-[15px] font-semibold leading-6 text-primary">{x.h || "—"}</p>
            <p className="mt-2 text-[12.5px] text-muted">{tx(`${x.v[0] ?? "–"} of ${x.v[1] ?? "–"} statements verified`, `${x.v[1] ?? "–"} iddiadan ${x.v[0] ?? "–"}-i təsdiqlənib`)}</p>
          </div>
        ))}
      </div>
      <div className="flex flex-wrap gap-2 text-[13px]">
        <span className="rounded-full bg-[#DCFCE7] px-3 py-1 font-semibold text-[#15803D]">{tx(`${c.unchanged} unchanged`, `${c.unchanged} dəyişməyib`)}</span>
        <span className="rounded-full bg-[#FEF3C7] px-3 py-1 font-semibold text-[#B45309]">{tx(`${c.changed.length} changed`, `${c.changed.length} dəyişib`)}</span>
        <span className="rounded-full bg-[#DBEAFE] px-3 py-1 font-semibold text-[#1D4ED8]">{tx(`${c.added.length} new`, `${c.added.length} yeni`)}</span>
        <span className="rounded-full bg-[#FEE2E2] px-3 py-1 font-semibold text-[#B91C1C]">{tx(`${c.removed.length} no longer true`, `${c.removed.length} artıq keçərli deyil`)}</span>
      </div>
      {c.changed.length > 0 && (
        <ul className="space-y-2">
          {c.changed.slice(0, 8).map((x, i) => (
            <li key={i} className="rounded-xl border border-line-subtle bg-surface p-3 text-[13.5px]">
              <p className="text-muted line-through decoration-[#EF4444]/60">{x.before}</p>
              <p className="mt-1 flex gap-1.5 text-primary"><Icon name="arrowRight" size={14} className="mt-1 shrink-0 text-accent-fg" />{x.after}</p>
            </li>
          ))}
        </ul>
      )}
      {(c.added.length > 0 || c.removed.length > 0) && (
        <div className="grid gap-3 md:grid-cols-2 text-[13.5px]">
          {c.added.length > 0 && <ul className="space-y-1">{c.added.slice(0, 6).map((x, i) => <li key={i} className="flex gap-1.5 text-primary"><Icon name="check" size={14} className="mt-1 shrink-0 text-[#16A34A]" />{x}</li>)}</ul>}
          {c.removed.length > 0 && <ul className="space-y-1">{c.removed.slice(0, 6).map((x, i) => <li key={i} className="flex gap-1.5 text-muted"><Icon name="close" size={14} className="mt-1 shrink-0 text-[#DC2626]" />{x}</li>)}</ul>}
        </div>
      )}
      <Link href={`/investigations/${newId}`} className="inline-flex items-center gap-1.5 rounded-xl bg-accent-fill px-4 py-2 text-[14px] font-semibold text-accent-on hover:bg-accent-hover">
        {tx("Open the updated answer", "Yenilənmiş cavabı aç")} <Icon name="arrowRight" size={15} />
      </Link>
    </div>
  );
}

export function LivingAnswerBanner({ answerId }: { answerId: string }) {
  const tx = useTx();
  const qc = useQueryClient();
  const f = useQuery({ queryKey: ["freshness", answerId], queryFn: ({ signal }) => ep.getFreshness(answerId, { signal }) });
  const rv = useMutation({ mutationFn: () => ep.revalidateAnswer(answerId), onSuccess: () => qc.invalidateQueries({ queryKey: ["answers"] }) });
  const d = f.data;
  if (!d || d.status === "current" || d.status === "unknown") return null;
  const affected = d.status === "affected" || d.status === "check";
  return (
    <section className={cn("nx-anim mx-4 mt-5 rounded-2xl p-5 ring-1 md:mx-6", affected ? "bg-[#FFFBEB] ring-[#FDE68A]" : "bg-[#F0FDF4] ring-[#BBF7D0]")}>
      <div className="flex flex-wrap items-start gap-3">
        <IconTile name={affected ? "refresh" : "checkCircle"} tone={affected ? "amber" : "green"} size={38} />
        <div className="min-w-0 flex-1">
          <p className="text-[16px] font-semibold text-primary">
            {affected ? tx("The data behind this answer has changed", "Bu cavabın əsaslandığı data dəyişib") : tx("Still valid after the data update", "Data yenilənib, amma bu cavab qüvvədədir")}
          </p>
          <p className="mt-0.5 text-[13.5px] text-secondary">
            {affected
              ? tx(`Computed on ${d.answer_version}; the current data is ${d.current_version}.`, `Cavab ${d.answer_version} versiyası üzərində hesablanıb; hazırkı data ${d.current_version}-dir.`)
              : tx(`Data moved from ${d.answer_version} to ${d.current_version}, but none of the files this answer used changed.`, `Data ${d.answer_version}-dən ${d.current_version}-ə yenilənib, amma bu cavabın istifadə etdiyi faylların heç biri dəyişməyib.`)}
          </p>
          {(d.changed.length > 0 || d.added.length > 0) && (
            <ul className="mt-2 flex flex-wrap gap-1.5 text-[12.5px]">
              {d.changed.map((c) => <li key={c.source_id} className="rounded-full bg-surface px-2.5 py-0.5 text-primary ring-1 ring-line-subtle">{c.file} · {c.change === "modified" ? tx("changed", "dəyişib") : tx("removed", "silinib")}</li>)}
              {d.added.map((c) => <li key={c.source_id} className="rounded-full bg-surface px-2.5 py-0.5 text-primary ring-1 ring-line-subtle">{c.file} · {tx("new file, same data types", "yeni fayl, eyni data növü")}</li>)}
            </ul>
          )}
        </div>
        <button
          type="button"
          onClick={() => rv.mutate()}
          disabled={rv.isPending}
          className={cn("inline-flex h-10 items-center gap-2 rounded-xl px-4 text-[14px] font-semibold transition", affected ? "bg-accent-fill text-accent-on hover:bg-accent-hover" : "border border-line bg-surface text-secondary hover:text-primary")}
        >
          <Icon name="refresh" size={15} className={rv.isPending ? "animate-spin" : ""} />
          {affected ? tx("Re-check on current data", "Hazırkı data ilə yenidən yoxla") : tx("Re-check anyway", "Yenə də yoxla")}
        </button>
      </div>
      {rv.isPending && <div className="mt-4"><InlineLoading label={tx("Re-running the investigation on the current data…", "Araşdırma hazırkı data üzərində yenidən aparılır…")} /></div>}
      {rv.isError && <div className="mt-4"><ErrorState error={rv.error} onRetry={() => rv.mutate()} /></div>}
      {rv.data && <Comparison c={rv.data.comparison} newId={rv.data.new_answer_id} />}
    </section>
  );
}
