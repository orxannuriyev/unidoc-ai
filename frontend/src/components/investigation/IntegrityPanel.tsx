"use client";

/**
 * "Sources disagree" and "What we don't know" blocks of an answer. Both come straight from the backend
 * integrity layer (Answer.conflicts / Answer.gaps): conflicting values are shown side by side with their
 * source locations (neither is picked), gaps name the missing data, where it could come from and what it unlocks.
 */
import { useMemo, type CSSProperties } from "react";
import type { Answer, Conflict, EvidenceRef, KnowledgeGap } from "@/lib/api/types";
import { useEvidence } from "@/components/evidence/EvidenceContext";
import { Icon, IconTile, type IconName } from "@/components/ui/Icon";
import { useTx } from "@/lib/i18n";
import { cn } from "@/lib/cn";

const TOPIC: Record<string, [string, string]> = {
  "downtime duration": ["Stop duration", "Dayanma müddəti"],
  "restart time": ["Restart time", "Yenidən işə düşmə vaxtı"],
  "downtime duration (min)": ["Stop duration", "Dayanma müddəti"],
};

function fileTone(label: string): string {
  if (/\.(pdf|docx|md|txt)/i.test(label)) return "bg-[#FEE2E2] text-[#B91C1C]";
  if (/\.xlsx?/i.test(label)) return "bg-[#DCFCE7] text-[#15803D]";
  return "bg-[#E0E7FF] text-[#4338CA]";
}

function useOpen(answer: Answer) {
  const ev = useEvidence();
  const byId = useMemo(() => new Map(answer.evidence.map((e) => [e.id, e] as const)), [answer.evidence]);
  return (id?: string | null) => {
    const ref = id ? (byId.get(id) as EvidenceRef | undefined) : undefined;
    if (ref) ev.openRef(ref, answer.evidence, answer.answer_id ?? null);
  };
}

function ConflictCard({ c, answer, i }: { c: Conflict; answer: Answer; i: number }) {
  const tx = useTx();
  const open = useOpen(answer);
  const topic = TOPIC[c.topic] ? tx(TOPIC[c.topic]![0], TOPIC[c.topic]![1]) : c.topic;
  return (
    <div className="nx-anim rounded-2xl border border-[#FCD34D] bg-surface p-4" style={{ "--i": i } as CSSProperties}>
      <p className="flex items-center gap-2 text-[14.5px] font-semibold text-primary">
        <Icon name={c.kind === "duplicate_record" ? "layers" : "alertCircle"} size={16} className="text-[#D97706]" />
        {topic}
        {c.entity && <span className="text-[12.5px] font-normal text-muted">· {c.entity.replace(/^[A-Za-z]+:/, "")}</span>}
      </p>
      <div className={cn("mt-3 grid gap-2.5", c.sides.length > 1 ? "sm:grid-cols-2" : "grid-cols-1")}>
        {c.sides.map((s, j) => (
          <button
            key={j}
            type="button"
            onClick={() => open(s.evidence_id)}
            disabled={!s.evidence_id}
            className="group relative rounded-xl border border-line-subtle bg-sunken/60 px-4 py-3 text-left transition-all enabled:hover:-translate-y-0.5 enabled:hover:border-[var(--nx-accent-fill)] enabled:hover:bg-surface"
          >
            <span className="flex items-center gap-2">
              <span className={cn("rounded-md px-1.5 py-0.5 text-[10.5px] font-bold uppercase tracking-wide", fileTone(s.label))}>
                {s.kind === "document" ? tx("document", "sənəd") : s.kind === "record" ? tx("record", "qeyd") : s.kind ?? tx("source", "mənbə")}
              </span>
              <span className="truncate text-[12.5px] text-secondary" title={s.label}>{s.label}</span>
            </span>
            <span className="mt-1.5 block text-[22px] font-semibold tracking-[-0.01em] text-primary tnum">{s.value.replace(/ local$/, tx(" local time", " (yerli vaxt)"))}</span>
            {s.quote && <span className="mt-0.5 block truncate text-[12.5px] italic text-muted">“{s.quote}”</span>}
            {s.evidence_id && <Icon name="arrowRight" size={14} className="absolute right-3 top-3 text-muted opacity-0 transition-opacity group-hover:opacity-100" />}
          </button>
        ))}
      </div>
      {c.note && <p className="mt-2.5 text-[13px] text-secondary">{c.note}</p>}
    </div>
  );
}

const GAP_ICON: Record<KnowledgeGap["kind"], IconName> = {
  not_loaded: "folder", missing_field: "table", data_gap: "clock", no_match: "search", unresolved_reference: "help",
};

function GapCard({ g, i }: { g: KnowledgeGap; i: number }) {
  const tx = useTx();
  return (
    <div className="nx-anim rounded-2xl border border-line-subtle bg-surface p-4" style={{ "--i": i } as CSSProperties}>
      <div className="flex items-start gap-3">
        <IconTile name={GAP_ICON[g.kind]} tone="slate" size={34} />
        <div className="min-w-0 flex-1">
          <p className="text-[14.5px] font-semibold leading-5 text-primary">{g.title}</p>
          {g.detail && <p className="mt-1 text-[13.5px] leading-6 text-secondary">{g.detail}</p>}
        </div>
      </div>
      {(g.required.length > 0 || g.sources.length > 0 || g.unlocks.length > 0) && (
        <dl className="mt-3 grid gap-3 text-[13px] sm:grid-cols-3">
          {g.required.length > 0 && (
            <div>
              <dt className="mb-1 font-semibold text-secondary">{tx("Needed", "Lazımdır")}</dt>
              <dd className="flex flex-wrap gap-1">{g.required.map((r) => <span key={r} className="rounded-md bg-sunken px-1.5 py-0.5 font-mono text-[11.5px] text-primary">{r}</span>)}</dd>
            </div>
          )}
          <div>
            <dt className="mb-1 font-semibold text-secondary">{tx("Where it could come from", "Haradan gələ bilər")}</dt>
            <dd className="text-primary">{g.sources.length ? g.sources.join(", ") : tx("no loaded file — add one on the Data page", "yüklənmiş fayl yoxdur — Data səhifəsində əlavə edin")}</dd>
          </div>
          {g.unlocks.length > 0 && (
            <div>
              <dt className="mb-1 font-semibold text-secondary">{tx("Would make possible", "Nəyi mümkün edər")}</dt>
              <dd><ul className="space-y-0.5">{g.unlocks.map((u) => <li key={u} className="flex gap-1.5 text-primary"><Icon name="check" size={13} className="mt-0.5 shrink-0 text-[#16A34A]" />{u}</li>)}</ul></dd>
            </div>
          )}
        </dl>
      )}
    </div>
  );
}

export function ConflictsBlock({ answer }: { answer: Answer }) {
  const tx = useTx();
  const list = answer.conflicts ?? [];
  if (!list.length) return null;
  return (
    <section className="mt-5 rounded-2xl bg-[#FFFBEB] p-4 ring-1 ring-[#FDE68A]" aria-label={tx("Sources disagree", "Mənbələr fərqli deyir")}>
      <div className="mb-3 flex items-center gap-3">
        <IconTile name="alertCircle" tone="amber" size={36} />
        <div>
          <p className="text-[16px] font-semibold text-primary">{tx("Sources disagree", "Mənbələr fərqli deyir")}</p>
          <p className="text-[13px] text-secondary">{tx("Both values are shown — the system does not silently pick one. Click a side to open its source.", "Hər iki dəyər göstərilir — sistem birini gizli seçmir. Mənbəni açmaq üçün tərəfə klikləyin.")}</p>
        </div>
      </div>
      <div className="space-y-3">{list.map((c, i) => <ConflictCard key={c.id} c={c} answer={answer} i={i} />)}</div>
    </section>
  );
}

export function GapsBlock({ answer }: { answer: Answer }) {
  const tx = useTx();
  const list = answer.gaps ?? [];
  if (!list.length) return null;
  return (
    <section className="mt-5 rounded-2xl bg-sunken/70 p-4 ring-1 ring-line-subtle" aria-label={tx("What we could not establish", "Nəyi müəyyən edə bilmədik")}>
      <div className="mb-3 flex items-center gap-3">
        <IconTile name="help" tone="blue" size={36} />
        <div>
          <p className="text-[16px] font-semibold text-primary">{tx("What we could not establish", "Nəyi müəyyən edə bilmədik")}</p>
          <p className="text-[13px] text-secondary">{tx("Exactly what is missing, where it could come from and what it would make possible.", "Dəqiq nə çatışmır, haradan gələ bilər və nəyi mümkün edər.")}</p>
        </div>
      </div>
      <div className="space-y-3">{list.map((g, i) => <GapCard key={g.id} g={g} i={i} />)}</div>
    </section>
  );
}
