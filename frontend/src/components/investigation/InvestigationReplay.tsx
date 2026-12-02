"use client";

/**
 * Investigation replay: plays back the REAL execution trace of an answer (Answer.trace) — question
 * understanding, plan, every tool call with its actual input (SQL, parameters, graph start node, document query),
 * what it returned and which source files its evidence came from, then verification and the integrity check.
 * Timing follows the recorded durations. Nothing is simulated and no model reasoning is shown.
 */
import { useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import type { Answer, EvidenceRef, TraceStep } from "@/lib/api/types";
import { useEvidence } from "@/components/evidence/EvidenceContext";
import { SqlBlock } from "@/components/ui/CodeBlock";
import { Icon, IconTile, type IconName, type IconTone } from "@/components/ui/Icon";
import { formatDuration } from "@/lib/format";
import { useTx } from "@/lib/i18n";
import { cn } from "@/lib/cn";

type Tx = (en: string, az: string) => string;
type Stage = { icon: IconName; tone: IconTone; en: string; az: string };

const TOOL_STAGE: Record<string, Stage> = {
  sql_query: { icon: "table", tone: "blue", en: "Database query (SQL)", az: "Data bazası sorğusu (SQL)" },
  kpi_calculate: { icon: "activity", tone: "blue", en: "KPI calculation", az: "Göstərici hesabı" },
  root_cause_analysis: { icon: "target", tone: "amber", en: "Root-cause analysis", az: "Kök səbəb təhlili" },
  business_impact: { icon: "coins", tone: "green", en: "Business-impact calculation", az: "Biznes təsiri hesabı" },
  failure_propagation: { icon: "graph", tone: "indigo", en: "Knowledge-graph traversal", az: "Bilik qrafı üzrə keçid" },
  graph_neighborhood: { icon: "graph", tone: "indigo", en: "Knowledge-graph traversal", az: "Bilik qrafı üzrə keçid" },
  event_timeline: { icon: "clock", tone: "cyan", en: "Event timeline", az: "Hadisələrin zaman xətti" },
  document_search: { icon: "fileText", tone: "red", en: "Document search", az: "Sənəd axtarışı" },
  anomaly_detect: { icon: "sensor", tone: "violet", en: "Sensor anomaly check", az: "Sensor anomaliya yoxlaması" },
  source_records: { icon: "fileSheet", tone: "green", en: "Original records fetched", az: "Orijinal qeydlər gətirildi" },
  text_to_sql: { icon: "table", tone: "blue", en: "Question → SQL", az: "Sual → SQL" },
};

function stageOf(s: TraceStep): Stage {
  if (s.kind === "tool_call") return TOOL_STAGE[s.name] ?? { icon: "cog", tone: "slate", en: s.name.replace(/_/g, " "), az: s.name.replace(/_/g, " ") };
  if (s.name === "understand") return { icon: "search", tone: "blue", en: "Question understood", az: "Sual başa düşüldü" };
  if (s.name === "offline_plan" || s.name === "seed_plan") return { icon: "route", tone: "indigo", en: "Investigation planned", az: "Araşdırma planı quruldu" };
  if (s.name === "llm_turn") return { icon: "sparkle", tone: "violet", en: "AI chose next tools", az: "AI növbəti alətləri seçdi" };
  if (s.name === "llm_synthesis") return { icon: "sparkle", tone: "violet", en: "AI wrote the answer", az: "AI cavabı yazdı" };
  if (s.name === "verify_answer") return { icon: "shield", tone: "green", en: "Every statement checked", az: "Hər iddia yoxlanıldı" };
  if (s.name === "integrity") return { icon: "alertCircle", tone: "amber", en: "Conflicts & gaps checked", az: "Ziddiyyət və boşluqlar yoxlanıldı" };
  if (s.kind === "correct") return { icon: "refresh", tone: "amber", en: "Search adjusted", az: "Axtarış düzəldildi" };
  if (s.kind === "abstain") return { icon: "help", tone: "slate", en: "No answer given", az: "Cavab verilmədi" };
  if (s.kind === "error") return { icon: "alertCircle", tone: "red", en: "Step failed", az: "Addım alınmadı" };
  return { icon: "cog", tone: "slate", en: s.name.replace(/_/g, " "), az: s.name.replace(/_/g, " ") };
}

/** "intent=root_cause lang=az entities=['A','B'] time=yesterday (...)" → chips */
function understandChips(summary: string | null | undefined): string[] {
  if (!summary) return [];
  const out: string[] = [];
  const intent = /intent=(\S+)/.exec(summary)?.[1];
  if (intent) out.push(intent.replace(/_/g, " "));
  const ents = /entities=\[([^\]]*)\]/.exec(summary)?.[1];
  if (ents) out.push(...ents.split(",").map((x) => x.replace(/['"\s]/g, "").replace(/^[A-Za-z]+:/, "")).filter(Boolean).slice(0, 4));
  const time = /time=(.+)$/.exec(summary)?.[1];
  if (time) out.push(time.slice(0, 60));
  return out;
}

function planSteps(summary: string | null | undefined): string[] {
  try {
    const arr = JSON.parse(summary ?? "[]") as { tool?: string; purpose?: string }[];
    return arr.map((x) => x.purpose || x.tool || "").filter(Boolean).slice(0, 8);
  } catch {
    return [];
  }
}

/** Plain-language version of the verifier / integrity summaries (numbers kept as recorded). */
function friendly(s: TraceStep, tx: Tx): string {
  const t = s.output_summary ?? "";
  const v = /(\d+)\/(\d+) claims supported, (\d+)\/(\d+) numbers matched, (\d+) contradiction/.exec(t);
  if (v) return tx(`${v[1]} of ${v[2]} statements backed by records · ${v[3]} of ${v[4]} numbers matched · ${v[5]} contradictions`, `${v[2]} iddiadan ${v[1]}-i qeydlərlə təsdiqləndi · ${v[4]} rəqəmdən ${v[3]}-i uyğun gəldi · ${v[5]} ziddiyyət`);
  const g = /(\d+) cross-source conflict\(s\), (\d+) knowledge gap/.exec(t);
  if (g) return tx(`${g[1]} cross-source conflicts · ${g[2]} knowledge gaps`, `${g[1]} mənbələrarası ziddiyyət · ${g[2]} bilik boşluğu`);
  return t;
}

function files(ids: string[] | undefined, byId: Map<string, EvidenceRef>): string[] {
  const out: string[] = [];
  for (const id of ids ?? []) {
    const e = byId.get(id);
    for (const l of e?.locators ?? []) if (l.source_file && !out.includes(l.source_file)) out.push(l.source_file);
  }
  return out.slice(0, 6);
}

function StepDetail({ s, byId, answer, tx }: { s: TraceStep; byId: Map<string, EvidenceRef>; answer: Answer; tx: Tx }) {
  const ev = useEvidence();
  const input = (s.input ?? {}) as Record<string, unknown>;
  const sql = typeof input.sql === "string" ? input.sql : null;
  const params = Object.entries(input).filter(([k, v]) => k !== "sql" && v != null && v !== "" && (typeof v !== "object" || Array.isArray(v)));
  const ids = s.evidence_ids ?? [];
  return (
    <div className="mt-3 space-y-3 border-t border-line-subtle pt-3">
      {s.name === "understand" && (
        <div className="flex flex-wrap gap-1.5">{understandChips(s.output_summary).map((c) => <span key={c} className="rounded-full bg-accent-subtle px-2.5 py-0.5 text-[12.5px] font-semibold text-accent-fg">{c}</span>)}</div>
      )}
      {(s.name === "offline_plan" || s.name === "seed_plan") && (
        <ol className="space-y-1 text-[13px] text-secondary">{planSteps(s.output_summary).map((p, i) => <li key={i} className="flex gap-2"><span className="tnum text-muted">{i + 1}.</span>{p}</li>)}</ol>
      )}
      {sql && <SqlBlock sql={sql} maxLines={10} />}
      {params.length > 0 && s.kind === "tool_call" && (
        <dl className="flex flex-wrap gap-1.5 text-[12px]">
          {params.slice(0, 8).map(([k, v]) => (
            <span key={k} className="rounded-md bg-sunken px-2 py-0.5"><span className="text-muted">{k}: </span><span className="font-mono text-primary">{Array.isArray(v) ? v.join(", ") : String(v).slice(0, 60)}</span></span>
          ))}
        </dl>
      )}
      {s.output_summary && s.name !== "understand" && s.name !== "offline_plan" && s.name !== "seed_plan" && (
        <p className="text-[13px] leading-6 text-secondary">{friendly(s, tx)}</p>
      )}
      {ids.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-[12px] text-muted">{tx("Evidence produced:", "Yaranan sübutlar:")}</span>
          {ids.slice(0, 10).map((id) => {
            const e = byId.get(id);
            return (
              <button key={id} type="button" onClick={() => e && ev.openRef(e, answer.evidence, answer.answer_id ?? null)} className="rounded-full bg-accent-subtle px-2 py-0.5 text-[12px] font-semibold text-accent-fg hover:bg-[var(--nx-accent-fill)] hover:text-white" title={e?.title}>
                {id}
              </button>
            );
          })}
          {ids.length > 10 && <span className="text-[12px] text-muted">+{ids.length - 10}</span>}
        </div>
      )}
    </div>
  );
}

export function InvestigationReplay({ answer }: { answer: Answer }) {
  const tx = useTx();
  const steps = useMemo(() => (answer.trace ?? []).filter((s) => s.kind !== "tool_result"), [answer.trace]);
  const byId = useMemo(() => new Map(answer.evidence.map((e) => [e.id, e] as const)), [answer.evidence]);
  const [shown, setShown] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [open, setOpen] = useState<number | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const total = Math.max(1, ...steps.map((s) => (s.at_ms ?? 0)));
  const allFiles = useMemo(() => files(steps.flatMap((s) => s.evidence_ids ?? []), byId), [steps, byId]);
  const counts = useMemo(() => ({
    tools: steps.filter((s) => s.kind === "tool_call").length,
    sql: steps.filter((s) => s.kind === "tool_call" && (s.name === "sql_query" || typeof (s.input as Record<string, unknown> | null)?.sql === "string")).length,
    graph: steps.filter((s) => /graph|propagation/.test(s.name)).length,
    docs: steps.filter((s) => s.name === "document_search").length,
  }), [steps]);

  useEffect(() => {
    if (!playing || shown >= steps.length) return;
    // pause proportional to the step's real duration (clamped so short steps stay visible)
    const real = steps[shown]?.elapsed_ms ?? 0;
    const delay = Math.min(1600, Math.max(420, 380 + real * 0.6)) / speed;
    timer.current = setTimeout(() => {
      setShown((n) => n + 1);
      if (shown + 1 >= steps.length) setPlaying(false);
    }, delay);
    return () => {
      if (timer.current) clearTimeout(timer.current);
    };
  }, [playing, shown, steps, speed]);

  if (!steps.length) return null;
  const done = shown >= steps.length;
  const progress = shown === 0 ? 0 : (steps[Math.min(shown, steps.length) - 1]?.at_ms ?? 0) / total;

  return (
    <section className="mt-5 overflow-hidden rounded-2xl border border-line-subtle bg-surface" aria-label={tx("Investigation replay", "Araşdırmanın təkrarı")}>
      <div className="flex flex-wrap items-center gap-3 px-5 py-4">
        <IconTile name="play" tone="indigo" size={36} />
        <div className="min-w-0 flex-1">
          <p className="text-[16px] font-semibold text-primary">{tx("How this answer was found", "Bu cavab necə tapıldı")}</p>
          <p className="text-[13px] text-secondary">
            {tx(`${steps.length} real steps · ${counts.tools} tool calls · ${counts.sql} SQL · ${counts.graph} graph · ${counts.docs} document`, `${steps.length} real addım · ${counts.tools} alət çağırışı · ${counts.sql} SQL · ${counts.graph} qraf · ${counts.docs} sənəd`)}
            {typeof answer.usage?.elapsed_ms === "number" && ` · ${formatDuration(answer.usage.elapsed_ms as number)}`}
          </p>
        </div>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => {
              if (done) setShown(0);
              setPlaying((p) => !p || done);
            }}
            className="inline-flex h-9 items-center gap-1.5 rounded-full bg-accent-fill px-4 text-[14px] font-semibold text-accent-on shadow-[0_6px_16px_rgba(37,99,235,0.3)] hover:bg-accent-hover"
          >
            <Icon name={playing ? "stop" : done && shown > 0 ? "refresh" : "play"} size={14} strokeWidth={2} />
            {playing ? tx("Pause", "Dayandır") : done && shown > 0 ? tx("Replay", "Yenidən") : shown > 0 ? tx("Continue", "Davam et") : tx("Play", "Oynat")}
          </button>
          <button type="button" onClick={() => { setPlaying(false); setShown((n) => Math.min(steps.length, n + 1)); }} className="inline-flex size-9 items-center justify-center rounded-full border border-line-subtle text-secondary hover:bg-hover" aria-label={tx("Next step", "Növbəti addım")} title={tx("Next step", "Növbəti addım")}>
            <Icon name="chevronRight" size={16} />
          </button>
          <button type="button" onClick={() => { setPlaying(false); setShown(steps.length); }} className="h-9 rounded-full border border-line-subtle px-3 text-[13px] text-secondary hover:bg-hover">{tx("Show all", "Hamısı")}</button>
          <button type="button" onClick={() => setSpeed((v) => (v === 1 ? 2 : v === 2 ? 4 : 1))} className="h-9 w-12 rounded-full border border-line-subtle text-[13px] font-semibold text-secondary hover:bg-hover tnum" title={tx("Speed", "Sürət")}>
            {speed}×
          </button>
        </div>
      </div>

      <div className="h-1 bg-sunken">
        <div className="h-full bg-gradient-to-r from-[#3B82F6] to-[#6366F1] transition-[width] duration-500 ease-out" style={{ width: `${Math.round((done ? 1 : progress) * 100)}%` }} />
      </div>

      {allFiles.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 border-b border-line-subtle px-5 py-3 text-[12.5px]">
          <span className="text-muted">{tx("Sources touched:", "İstifadə olunan mənbələr:")}</span>
          {allFiles.map((f) => {
            const lit = steps.slice(0, shown).some((s) => files(s.evidence_ids, byId).includes(f));
            return (
              <span key={f} className={cn("rounded-full border px-2.5 py-0.5 transition-all duration-500", lit ? "border-[var(--nx-accent-fill)] bg-accent-subtle font-semibold text-accent-fg" : "border-line-subtle text-muted")}>
                {f}
              </span>
            );
          })}
        </div>
      )}

      <ol className="relative px-5 py-4">
        {shown === 0 && (
          <li className="py-6 text-center text-[14px] text-secondary">{tx("Press Play to watch the investigation step by step.", "Araşdırmanı addım-addım izləmək üçün “Oynat” düyməsini basın.")}</li>
        )}
        {steps.slice(0, shown).map((s, i) => {
          const st = stageOf(s);
          const active = playing && i === shown - 1;
          const f = files(s.evidence_ids, byId);
          const failed = s.status === "error" || s.kind === "error";
          return (
            <li key={s.step} className="nx-anim relative flex gap-3 pb-3 last:pb-0" style={{ "--i": 0 } as CSSProperties}>
              {i < shown - 1 && <span aria-hidden className="absolute left-[17px] top-10 h-[calc(100%-28px)] w-0.5 bg-line" />}
              <span className={cn("relative z-[1] mt-0.5", active && "animate-pulse")}>
                <IconTile name={st.icon} tone={failed ? "red" : st.tone} size={36} />
              </span>
              <div className={cn("min-w-0 flex-1 rounded-xl transition-colors", open === i ? "bg-sunken/60" : "hover:bg-hover", active && "bg-accent-subtle/60")}>
              <button type="button" onClick={() => setOpen(open === i ? null : i)} aria-expanded={open === i} className="block w-full px-3 py-2 text-left">
                <span className="flex flex-wrap items-center gap-2">
                  <span className="text-[14.5px] font-semibold text-primary">{tx(st.en, st.az)}</span>
                  {s.status && s.status !== "ok" && <span className={cn("rounded-full px-2 py-px text-[11.5px] font-semibold", failed ? "bg-[#FEE2E2] text-[#B91C1C]" : "bg-[#FEF3C7] text-[#B45309]")}>{s.status}</span>}
                  {typeof s.elapsed_ms === "number" && <span className="text-[12px] text-muted tnum">{formatDuration(s.elapsed_ms)}</span>}
                  <Icon name="chevronDown" size={14} className={cn("ml-auto text-muted transition-transform", open === i && "rotate-180")} />
                </span>
                {f.length > 0 && <span className="mt-0.5 block truncate text-[12.5px] text-secondary">{f.join(" · ")}</span>}
                {s.kind !== "tool_call" && s.output_summary && open !== i && s.name !== "offline_plan" && s.name !== "seed_plan" && (
                  <span className="mt-0.5 block truncate text-[12.5px] text-muted">{s.name === "understand" ? understandChips(s.output_summary).join(" · ") : friendly(s, tx)}</span>
                )}
              </button>
                {open === i && <div className="px-3 pb-3"><StepDetail s={s} byId={byId} answer={answer} tx={tx} /></div>}
              </div>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
