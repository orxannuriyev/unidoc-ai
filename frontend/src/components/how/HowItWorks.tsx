"use client";

/**
 * "How it works" for managers: the product flow told one step at a time (StepStory), live facts about this
 * installation, and "Trace a real question", which runs a real investigation and shows what happened at each
 * question step — nothing on this page is invented.
 */
import { useEffect, useRef, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import * as ep from "@/lib/api/endpoints";
import { useSources, useStatus } from "@/lib/api/hooks";
import { Icon, IconTile, type IconName } from "@/components/ui/Icon";
import { ErrorState } from "@/components/ui/States";
import { useTx } from "@/lib/i18n";
import { useCountUp } from "@/lib/motion";
import { cn } from "@/lib/cn";
import type { Answer } from "@/lib/api/types";
import { STORY, StepStory } from "./StepStory";

type Tone = "blue" | "indigo" | "green" | "amber" | "red" | "violet" | "cyan" | "slate";
const STEP_MS = 6500;

const EXAMPLES: [string, string][] = [
  ["Did our sales fall last month?", "Keçən ay satışlarımız düşdümü?"],
  ["Why did production stop yesterday?", "Dünən istehsal niyə dayandı?"],
  ["Did OEE fall last month?", "Ötən ay OEE düşdü?"],
];

function clean(md?: string | null) {
  const line = (md ?? "").split("\n").find((l) => l.trim()) ?? "";
  return line.replace(/\*\*/g, "").replace(/\[E\d+\]/g, "").trim();
}

function fmt(n: unknown) {
  return typeof n === "number" ? n.toLocaleString("az-AZ") : "—";
}

function traceOf(a: Answer, tx: (en: string, az: string) => string): Record<string, { label: string; value: string }[]> {
  const m = a.methodology?.[0];
  const v = (a.verification ?? {}) as Record<string, number>;
  const ev = a.evidence ?? [];
  const tables = Array.from(new Set(ev.map((e) => e.table).filter(Boolean))) as string[];
  const sql = ev.filter((e) => e.kind === "sql").length;
  const recs = ev.filter((e) => e.kind === "record").reduce((s, e) => s + (e.row_count ?? e.record_ids?.length ?? 0), 0);
  const steps = (a.trace ?? []) as { at_ms?: number }[];
  const ms = steps.length ? Math.max(...steps.map((s) => s.at_ms ?? 0)) : null;
  const filt = (a.filters ?? []).filter((f) => f.kind !== "quality").map((f) => f.label);
  return {
    question: [{ label: tx("Question", "Sual"), value: a.question }],
    understand: [
      { label: tx("Measure", "Göstərici"), value: m?.metric ?? (a.intent ?? "—") },
      ...(m?.period?.label ? [{ label: tx("Period", "Dövr"), value: m.period.label }] : []),
      ...(m?.comparison?.label ? [{ label: tx("Compared with", "Müqayisə"), value: m.comparison.label }] : []),
      ...(filt.length ? [{ label: tx("Filters", "Filtrlər"), value: filt.join(", ") }] : []),
    ],
    compute: [
      ...(m?.formula ? [{ label: tx("Formula", "Düstur"), value: m.formula }] : []),
      { label: tx("Read-only queries", "Yalnız oxuyan sorğular"), value: String(sql || a.trace?.filter((t) => (t as { kind?: string }).kind === "tool_call").length || 0) },
      ...(tables.length ? [{ label: tx("Data used", "İstifadə olunan data"), value: tables.slice(0, 4).join(", ") }] : []),
      ...(m?.coverage?.rows != null ? [{ label: tx("Records in the calculation", "Hesablamadakı qeydlər"), value: fmt(m.coverage.rows) }] : []),
    ],
    verify: [
      { label: tx("Claims confirmed", "Təsdiqlənən iddialar"), value: `${v.supported ?? "—"} / ${v.claims_total ?? "—"}` },
      { label: tx("Numbers matched to evidence", "Sübutla üst-üstə düşən rəqəmlər"), value: `${v.numbers_matched ?? "—"} / ${v.numbers_checked ?? "—"}` },
      { label: tx("Evidence items", "Sübut elementləri"), value: String(ev.length) },
      ...(recs ? [{ label: tx("Source rows linked", "Bağlı mənbə sətirləri"), value: fmt(recs) }] : []),
    ],
    answer: [
      { label: tx("Result", "Nəticə"), value: a.abstained ? tx("The data does not support an answer — said openly", "Data cavab üçün kifayət etmir — açıq deyilir") : clean(a.answer_markdown) },
      ...(ms != null ? [{ label: tx("Time", "Vaxt"), value: `${(ms / 1000).toFixed(1)} ${tx("s", "san")}` }] : []),
    ],
  };
}

function Stat({ icon, tone, label, value }: { icon: IconName; tone: Tone; label: string; value: number | null }) {
  const v = useCountUp(value, 1400);
  return (
    <div className="nx-card nx-how-card flex items-center gap-3 p-4">
      <IconTile name={icon} tone={tone} size={38} />
      <div className="min-w-0">
        <div className="text-[22px] font-bold tabular-nums leading-6 text-primary">{v == null ? "—" : Math.round(v).toLocaleString("az-AZ")}</div>
        <div className="text-[12.5px] text-secondary">{label}</div>
      </div>
    </div>
  );
}

export function HowItWorks() {
  const tx = useTx();
  const lang: 0 | 1 = tx("en", "az") === "az" ? 1 : 0;
  const status = useStatus();
  const sources = useSources();
  const [index, setIndex] = useState(0);
  const [playing, setPlaying] = useState(true);
  const [q, setQ] = useState(EXAMPLES[0]![lang]);
  const timers = useRef<ReturnType<typeof setTimeout>[]>([]);
  const story = useRef<HTMLDivElement>(null);
  const run = useMutation({ mutationFn: (question: string) => ep.askCopilot({ question, mode: "offline" }) });
  const real = run.data ? traceOf(run.data, tx) : null;

  useEffect(() => { setQ(EXAMPLES[0]![lang]); }, [lang]);
  useEffect(() => () => timers.current.forEach(clearTimeout), []);
  // automatic walk-through, one step at a time
  useEffect(() => {
    if (!playing) return;
    const t = setTimeout(() => {
      if (index >= STORY.length - 1) { setPlaying(false); return; }
      setIndex(index + 1);
    }, STEP_MS);
    return () => clearTimeout(t);
  }, [playing, index]);

  const trace = () => {
    timers.current.forEach(clearTimeout);
    timers.current = [];
    setPlaying(false);
    run.mutate(q.trim(), {
      onSuccess: () => {
        story.current?.scrollIntoView({ behavior: "smooth", block: "start" });
        const first = STORY.findIndex((s) => s.id === "question");
        for (let i = first; i < STORY.length; i++) timers.current.push(setTimeout(() => setIndex(i), (i - first) * 2600));
      },
    });
  };

  const st = status.data as unknown as { warehouse?: { counts?: Record<string, number> }; graph?: Record<string, unknown> } | undefined;
  const counts = st?.warehouse?.counts ?? {};
  const rows = Object.values(counts).reduce((a, b) => a + (Number(b) || 0), 0);
  const nTables = Object.values(counts).filter((x) => Number(x) > 0).length;
  const nFiles = ((sources.data as unknown as { sources?: unknown[] } | undefined)?.sources ?? []).length;
  const nodes = Number((st?.graph ?? {}).nodes ?? 0);

  return (
    <div className="mx-auto w-full max-w-[1200px] px-4 pb-14 pt-6 md:px-6">
      <header className="nx-anim mb-5">
        <h1 className="text-[28px] font-semibold tracking-tight text-primary md:text-[32px]">{tx("How it works", "Necə işləyir")}</h1>
        <p className="mt-1.5 max-w-3xl text-[15.5px] leading-6 text-secondary">{tx(
          "Nine steps from scattered files to a verified answer — one at a time. Use Next, click a step number, or let it play.",
          "Dağınıq fayllardan təsdiqlənmiş cavaba 9 addım — bir-bir. «Növbəti» düyməsini basın, addım nömrəsinə klikləyin və ya avtomatik izləyin.")}</p>
      </header>

      <div className="mb-4 grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat icon="folder" tone="blue" label={tx("Sources", "Mənbə")} value={nFiles || null} />
        <Stat icon="rows" tone="indigo" label={tx("Records", "Qeyd")} value={rows || null} />
        <Stat icon="table" tone="violet" label={tx("Data tables", "Cədvəl")} value={nTables || null} />
        <Stat icon="graph" tone="green" label={tx("Graph nodes", "Qraf düyünü")} value={nodes || null} />
      </div>

      <div ref={story} className="scroll-mt-24">
        <StepStory index={index} onIndex={setIndex} playing={playing} onPlaying={setPlaying} lang={lang} real={real} />
      </div>

      <section className="nx-card nx-anim mt-4 p-5 md:p-6">
        <div className="flex flex-wrap items-start gap-4">
          <div className="min-w-0 flex-1">
            <h3 className="flex items-center gap-2 text-[17px] font-semibold text-primary"><Icon name="play" size={16} className="text-accent-fg" />{tx("Trace a real question", "Real sualı izlə")}</h3>
            <p className="mt-1 text-[13.5px] leading-5 text-secondary">{tx("Runs a real investigation on the loaded data (Standard mode, no AI cost) and walks through steps 5–9 with the real values.",
              "Yüklənmiş data üzərində real araşdırma aparır (Standart rejim, AI xərci yoxdur) və 5–9-cu addımları real dəyərlərlə göstərir.")}</p>
          </div>
          {run.data && (
            <a href={`/investigations/${run.data.answer_id}`} className="inline-flex items-center gap-1.5 text-[13.5px] font-semibold text-accent-fg hover:underline">
              {tx("Open the full answer", "Tam cavabı aç")}<Icon name="arrowRight" size={14} />
            </a>
          )}
        </div>
        <form className="mt-3 flex gap-2" onSubmit={(e) => { e.preventDefault(); if (q.trim()) trace(); }}>
          <input value={q} onChange={(e) => setQ(e.target.value)} aria-label={tx("Question", "Sual")}
            className="h-11 min-w-0 flex-1 rounded-xl border border-line bg-surface px-3.5 text-[14.5px] text-primary" />
          <button type="submit" disabled={run.isPending || !q.trim()}
            className="inline-flex h-11 shrink-0 items-center gap-2 rounded-xl bg-accent-fill px-4 text-[14px] font-semibold text-accent-on hover:bg-accent-hover disabled:opacity-50">
            <Icon name={run.isPending ? "refresh" : "play"} size={15} className={run.isPending ? "animate-spin" : ""} />{tx("Trace", "İzlə")}
          </button>
        </form>
        <div className="mt-2 flex flex-wrap gap-1.5">
          {EXAMPLES.map((e) => (
            <button key={e[1]} type="button" onClick={() => setQ(e[lang])} className="rounded-full border border-line-subtle px-2.5 py-1 text-[12.5px] text-secondary hover:border-accent-fg hover:text-accent-fg">{e[lang]}</button>
          ))}
        </div>
        {run.isError && <div className="mt-3"><ErrorState error={run.error} /></div>}
        <ul className="mt-5 grid gap-2 border-t border-line-subtle pt-4 text-[13.5px] text-primary sm:grid-cols-2 lg:grid-cols-4">
          {[["shield", tx("Read-only: source systems are never changed", "Yalnız oxuma: mənbə sistemlər dəyişmir")],
            ["computation", tx("Numbers come from calculation, not from AI", "Rəqəmlər AI-dan yox, hesablamadan gəlir")],
            ["checkCircle", tx("Every claim is checked against evidence", "Hər iddia sübutla yoxlanılır")],
            ["eyeOff", tx("Personal data is masked", "Şəxsi məlumatlar gizlədilir")]].map(([ic, t]) => (
            <li key={t} className={cn("flex items-start gap-2")}><Icon name={ic as IconName} size={15} className="mt-0.5 shrink-0 text-accent-fg" />{t}</li>
          ))}
        </ul>
      </section>
    </div>
  );
}
