"use client";

/**
 * "How it works" — the product flow for managers: a simplified architecture in two stages (data preparation,
 * question → answer). Every step opens a plain-language explanation; "Trace a real question" runs a real
 * investigation (Standard mode) and shows what actually happened at each step — nothing on this page is invented.
 */
import { useEffect, useMemo, useRef, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import * as ep from "@/lib/api/endpoints";
import { useSources, useStatus } from "@/lib/api/hooks";
import { Icon, IconTile, type IconName } from "@/components/ui/Icon";
import { ErrorState } from "@/components/ui/States";
import { useTx } from "@/lib/i18n";
import { useCountUp } from "@/lib/motion";
import { FlowHero } from "./FlowHero";
import { cn } from "@/lib/cn";
import type { Answer } from "@/lib/api/types";

type Tone = "blue" | "indigo" | "green" | "amber" | "red" | "violet" | "cyan" | "slate";
type Step = {
  id: string; icon: IconName; tone: Tone;
  title: [string, string]; short: [string, string]; what: [string, string]; why: [string, string];
};

const PREP: Step[] = [
  { id: "sources", icon: "folder", tone: "blue", title: ["Sources", "Mənbələr"],
    short: ["Excel, PDF, 1C, SAP, databases", "Excel, PDF, 1C, SAP, bazalar"],
    what: ["Files and systems are taken as they are: spreadsheets, CSV, PDF reports and manuals, 1C / SAP (OData), MS SQL / PostgreSQL databases and APIs. Connections are read-only — nothing is ever written back.",
      "Fayllar və sistemlər olduğu kimi qəbul edilir: Excel, CSV, PDF hesabat və təlimatlar, 1C / SAP (OData), MS SQL / PostgreSQL bazaları və API-lər. Qoşulmalar yalnız oxuma rejimindədir — geri heç nə yazılmır."],
    why: ["No migration project and no change to existing systems.", "Data köçürmə layihəsi və mövcud sistemlərdə dəyişiklik lazım deyil."] },
  { id: "read", icon: "compass", tone: "indigo", title: ["Reading & matching", "Oxuma və uyğunlaşdırma"],
    short: ["columns recognised, AI-assisted", "sütunlar tanınır, AI köməyi ilə"],
    what: ["Each file's columns are recognised (any language, SAP codes, abbreviations) and matched to one common model. AI proposes, the data confirms; anything uncertain goes to a person ('Needs decision').",
      "Hər faylın sütunları tanınır (istənilən dil, SAP kodları, qısaltmalar) və vahid modelə uyğunlaşdırılır. AI təklif edir, data təsdiqləyir; şübhəli olan hər şey insanın qərarına gedir («Qərar gözləyir»)."],
    why: ["Different departments' files become comparable without manual re-typing.", "Fərqli şöbələrin faylları əl ilə yenidən yazılmadan müqayisə oluna bilir."] },
  { id: "quality", icon: "shield", tone: "amber", title: ["Quality check", "Keyfiyyət yoxlaması"],
    short: ["duplicates, gaps, conflicts", "təkrarlar, boşluqlar, ziddiyyətlər"],
    what: ["Duplicates, missing values, impossible values, conflicting records and stale data are found and shown with their file and row. Personal data is masked.",
      "Təkrarlar, boş və mümkünsüz dəyərlər, ziddiyyətli qeydlər və köhnəlmiş data tapılır, fayl və sətri ilə göstərilir. Şəxsi məlumatlar gizlədilir."],
    why: ["You know how far the data can be trusted before deciding on it.", "Qərar verməzdən əvvəl dataya nə qədər güvənmək olacağını bilirsiniz."] },
  { id: "model", icon: "graph", tone: "green", title: ["One model + knowledge graph", "Vahid model + bilik qrafı"],
    short: ["machines ↔ lines ↔ orders", "avadanlıq ↔ xətt ↔ sifariş"],
    what: ["All records land in one versioned data model; a knowledge graph links machines, lines, products, batches, orders and documents, so a stop can be followed to the orders it put at risk.",
      "Bütün qeydlər vahid, versiyalı data modelinə düşür; bilik qrafı avadanlıq, xətt, məhsul, partiya, sifariş və sənədləri bağlayır — bir dayanmanın hansı sifarişləri riskə saldığı izlənə bilir."],
    why: ["Questions across departments get one consistent answer.", "Şöbələrarası suallara bir ardıcıl cavab verilir."] },
];

const ASK: Step[] = [
  { id: "question", icon: "search", tone: "blue", title: ["Question", "Sual"],
    short: ["plain language, AZ / EN", "sadə dildə, AZ / EN"],
    what: ["A manager asks in plain language: 'Did our sales fall last month?', 'Why did line 1 stop yesterday?'.", "Rəhbər sadə dildə soruşur: «Keçən ay satışlarımız düşdümü?», «1-ci xətt dünən niyə dayandı?»."],
    why: ["No reports to build, no SQL to know.", "Hesabat qurmaq və ya SQL bilmək lazım deyil."] },
  { id: "understand", icon: "compass", tone: "indigo", title: ["Understanding", "Anlama"],
    short: ["metric, period, filters", "göstərici, dövr, filtrlər"],
    what: ["The question is turned into a precise request: which measure, which period (and which period to compare with), which line / product / customer, which conditions.",
      "Sual dəqiq sorğuya çevrilir: hansı göstərici, hansı dövr (və nə ilə müqayisə), hansı xətt / məhsul / müştəri, hansı şərtlər."],
    why: ["Every filter is shown on the answer and can be changed.", "Hər filtr cavabda göstərilir və dəyişdirilə bilər."] },
  { id: "compute", icon: "computation", tone: "violet", title: ["Calculation", "Hesablama"],
    short: ["SQL + KPI engine, read-only", "SQL + KPI mühərriki, yalnız oxuma"],
    what: ["Numbers are calculated by the calculation engine with checked, read-only SQL — never by the AI. Cancelled records, duplicates and currencies are handled; incomplete periods are compared like-for-like.",
      "Rəqəmləri AI yox, hesablama mühərriki yoxlanılmış, yalnız oxuyan SQL ilə hesablayır. Ləğv edilmiş qeydlər, təkrarlar və valyutalar nəzərə alınır; natamam dövrlər bərabər şərtlə müqayisə olunur."],
    why: ["The same question always gives the same number.", "Eyni sual həmişə eyni rəqəmi verir."] },
  { id: "verify", icon: "checkCircle", tone: "amber", title: ["Evidence check", "Sübut yoxlaması"],
    short: ["every claim tied to a record", "hər iddia qeydə bağlıdır"],
    what: ["Every sentence and number in the answer is checked against the evidence it cites. Anything that cannot be confirmed is removed; if the data does not hold the answer, the system says so.",
      "Cavabdakı hər cümlə və rəqəm istinad etdiyi sübutla yoxlanılır. Təsdiqlənməyən silinir; data cavabı saxlamırsa, sistem bunu açıq deyir."],
    why: ["No invented numbers — the core rule of the product.", "Uydurma rəqəm yoxdur — məhsulun əsas qaydası."] },
  { id: "answer", icon: "investigation", tone: "green", title: ["Answer", "Cavab"],
    short: ["result, chart, sources", "nəticə, qrafik, mənbələr"],
    what: ["A short result, the right chart, the methodology (what was calculated and how) and a link from every number down to the original file row.",
      "Qısa nəticə, uyğun qrafik, metodologiya (nə və necə hesablandı) və hər rəqəmdən orijinal fayl sətrinə keçid."],
    why: ["Decisions can be defended — the source is one click away.", "Qərarı əsaslandırmaq olur — mənbə bir klik uzaqlıqdadır."] },
];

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

/** What really happened at each step of one investigation (from the answer itself). */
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

function Connector({ active, vertical }: { active: boolean; vertical?: boolean }) {
  return (
    <div aria-hidden className={cn("relative shrink-0", vertical ? "mx-auto h-6 w-0.5" : "h-0.5 w-full min-w-4 self-center")}>
      <div className={cn("absolute inset-0 rounded-full transition-colors duration-500", active ? "bg-gradient-to-r from-[#2563eb] to-[#22c55e]" : "bg-line")} />
      <span className={cn("nx-how-dot absolute h-2 w-2 rounded-full bg-accent-fg shadow-[0_0_8px_rgba(37,99,235,.8)]", vertical ? "left-1/2 -translate-x-1/2 nx-how-dot-y" : "top-1/2 -translate-y-1/2")} />
      <span style={{ animationDelay: "0.9s" }} className={cn("nx-how-dot absolute h-1.5 w-1.5 rounded-full bg-[#22d3ee]", vertical ? "left-1/2 -translate-x-1/2 nx-how-dot-y" : "top-1/2 -translate-y-1/2")} />
    </div>
  );
}

function StepCard({ s, lang, selected, lit, done, onClick, n, delay }: { s: Step; lang: 0 | 1; selected: boolean; lit: boolean; done: boolean; onClick: () => void; n: number; delay: number }) {
  return (
    <button type="button" onClick={onClick} aria-pressed={selected} style={{ animationDelay: `${delay}ms` }}
      className={cn("nx-how-card group relative flex w-full min-w-0 flex-col items-start gap-2 rounded-2xl border bg-surface p-4 text-left transition-all duration-300",
        selected ? "nx-how-ring border-transparent shadow-[0_14px_34px_rgba(37,99,235,0.22)] -translate-y-1" : "border-line-subtle hover:-translate-y-1 hover:border-accent-fg/40 hover:shadow-[0_10px_24px_rgba(15,29,49,0.10)]",
        lit && "nx-how-scan")}>
      <span className="flex w-full items-center justify-between">
        <span className="nx-how-icon inline-flex"><IconTile name={s.icon} tone={s.tone} size={38} /></span>
        {done ? (
          <span className="nx-how-pop grid h-6 w-6 place-items-center rounded-full bg-[#16a34a] text-[#ffffff]"><Icon name="check" size={13} /></span>
        ) : (
          <span className={cn("grid h-6 w-6 place-items-center rounded-full text-[12px] font-bold transition-colors", lit || selected ? "bg-accent-fill text-accent-on" : "bg-sunken text-muted")}>{n}</span>
        )}
      </span>
      <span className="text-[15px] font-semibold leading-5 text-primary">{s.title[lang]}</span>
      <span className="text-[12.5px] leading-4 text-secondary">{s.short[lang]}</span>
    </button>
  );
}

function Stage({ title, sub, steps, start, lang, sel, setSel, lit, done, progress }: {
  title: string; sub: string; steps: Step[]; start: number; lang: 0 | 1; sel: string; setSel: (id: string) => void; lit: string | null;
  done: Set<string>; progress?: number | null;
}) {
  const idx = steps.findIndex((s) => s.id === lit);
  return (
    <section className="nx-card nx-anim p-5 md:p-6">
      <div className="mb-4 flex flex-wrap items-baseline gap-x-3">
        <h2 className="text-[18px] font-semibold text-primary">{title}</h2>
        <span className="text-[13.5px] text-secondary">{sub}</span>
      </div>
      {progress != null && (
        <div className="-mt-2 mb-4 h-1.5 overflow-hidden rounded-full bg-sunken">
          <div className="h-full rounded-full bg-gradient-to-r from-[#2563eb] via-[#22d3ee] to-[#22c55e] transition-[width] duration-700 ease-out" style={{ width: `${progress}%` }} />
        </div>
      )}
      {/* desktop: a row with animated connectors; mobile: a column */}
      <div className="hidden items-stretch lg:flex">
        {steps.map((s, i) => (
          <div key={s.id} className="flex min-w-0 flex-1 items-stretch">
            <StepCard s={s} lang={lang} n={start + i} delay={i * 110} done={done.has(s.id)} selected={sel === s.id} lit={lit === s.id} onClick={() => setSel(s.id)} />
            {i < steps.length - 1 && <div className="flex w-8 shrink-0 items-center px-1"><Connector active={done.has(s.id) || (idx >= 0 && i < idx)} /></div>}
          </div>
        ))}
      </div>
      <div className="flex flex-col lg:hidden">
        {steps.map((s, i) => (
          <div key={s.id}>
            <StepCard s={s} lang={lang} n={start + i} delay={i * 110} done={done.has(s.id)} selected={sel === s.id} lit={lit === s.id} onClick={() => setSel(s.id)} />
            {i < steps.length - 1 && <Connector vertical active={done.has(s.id) || (idx >= 0 && i < idx)} />}
          </div>
        ))}
      </div>
    </section>
  );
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
  const [sel, setSelRaw] = useState("sources");
  const [playing, setPlaying] = useState(true);
  // a click on a step takes over from the automatic walk-through
  const setSel = (id: string) => { setPlaying(false); setSelRaw(id); };
  const [lit, setLit] = useState<string | null>(null);
  const [done, setDone] = useState<Set<string>>(new Set());
  const [q, setQ] = useState(EXAMPLES[0]![lang]);
  const timer = useRef<ReturnType<typeof setTimeout>[]>([]);
  const all = useMemo(() => [...PREP, ...ASK], []);
  const step: Step = all.find((s) => s.id === sel) ?? ASK[0]!;

  const run = useMutation({ mutationFn: (question: string) => ep.askCopilot({ question, mode: "offline" }) });
  const trace = run.data ? traceOf(run.data, tx) : null;

  useEffect(() => () => timer.current.forEach(clearTimeout), []);
  const stage = Math.max(0, all.findIndex((s) => s.id === sel));
  // automatic step-by-step walk-through of the whole flow
  useEffect(() => {
    if (!playing) return;
    const t = setTimeout(() => {
      if (stage >= all.length - 1) { setPlaying(false); return; }
      setSelRaw(all[stage + 1]!.id);
    }, stage === 0 ? 3600 : 3200);
    return () => clearTimeout(t);
  }, [playing, stage, all]);
  useEffect(() => { setQ(EXAMPLES[0]![lang]); }, [lang]);

  const play = () => {
    timer.current.forEach(clearTimeout);
    timer.current = [];
    run.reset();
    setDone(new Set());
    setPlaying(false);
    run.mutate(q.trim(), {
      onSuccess: () => {
        ASK.forEach((s, i) => {
          timer.current.push(setTimeout(() => {
            setLit(s.id); setSelRaw(s.id);
            if (i > 0) setDone((d) => new Set(d).add(ASK[i - 1]!.id));
          }, i * 1300));
        });
        timer.current.push(setTimeout(() => { setLit(null); setDone(new Set(ASK.map((s) => s.id))); }, ASK.length * 1300 + 900));
      },
    });
  };

  // live facts about this installation (from the API, never typed in)
  const st = status.data as unknown as { warehouse?: { counts?: Record<string, number>; version?: string }; graph?: Record<string, unknown> } | undefined;
  const counts = st?.warehouse?.counts ?? {};
  const rows = Object.values(counts).reduce((a, b) => a + (Number(b) || 0), 0);
  const nTables = Object.values(counts).filter((x) => Number(x) > 0).length;
  const nFiles = ((sources.data as unknown as { sources?: unknown[] } | undefined)?.sources ?? []).length;
  const g = (st?.graph ?? {}) as Record<string, unknown>;
  const nodes = Number(g.nodes ?? (g.stats as Record<string, unknown> | undefined)?.nodes ?? 0);
  const live: Record<string, string | null> = {
    sources: nFiles ? tx(`${nFiles} sources loaded`, `${nFiles} mənbə yüklənib`) : null,
    model: rows ? tx(`${rows.toLocaleString()} records in ${nTables} tables${nodes ? ` · ${nodes.toLocaleString()} graph nodes` : ""}`,
      `${rows.toLocaleString("az-AZ")} qeyd, ${nTables} cədvəl${nodes ? ` · qrafda ${nodes.toLocaleString("az-AZ")} düyün` : ""}`) : null,
  };

  return (
    <div className="mx-auto w-full max-w-[1280px] px-4 pb-14 pt-6 md:px-6">
      <header className="nx-anim mb-6">
        <h1 className="text-[28px] font-semibold tracking-tight text-primary md:text-[32px]">{tx("How it works", "Necə işləyir")}</h1>
        <p className="mt-1.5 max-w-3xl text-[15.5px] leading-6 text-secondary">{tx(
          "From scattered files to a verified answer in two stages. Click any step for a plain explanation, or trace a real question through the system.",
          "Dağınıq fayllardan təsdiqlənmiş cavaba qədər iki mərhələ. İzah üçün istənilən addıma klikləyin və ya real sualı sistem boyunca izləyin.")}</p>
      </header>

      <div className="nx-anim mb-4 hidden sm:block">
        <FlowHero stage={stage} labels={{
          gates: [tx("Reading · AI matching", "Oxuma · AI uyğunlaşdırma"), tx("Quality check", "Keyfiyyət yoxlaması")],
          core: ["UniDocAI", tx("one model + graph", "vahid model + qraf")], question: tx("Question", "Sual"), answer: tx("Verified answer", "Təsdiqlənmiş cavab"),
          understand: [tx("measure", "göstərici"), tx("period", "dövr"), tx("filters", "filtrlər")], compute: tx("Calculating", "Hesablanır"), verify: tx("Checking", "Yoxlanılır"),
        }} />
        <div className="mt-3 flex flex-wrap items-center gap-3 rounded-2xl border border-line-subtle bg-surface px-4 py-3">
          <div className="flex items-center gap-1">
            <button type="button" aria-label={tx("Previous step", "Əvvəlki addım")} disabled={stage === 0}
              onClick={() => { setPlaying(false); setSelRaw(all[Math.max(0, stage - 1)]!.id); }}
              className="grid h-9 w-9 place-items-center rounded-full border border-line-subtle text-secondary hover:text-primary disabled:opacity-40"><Icon name="chevronLeft" size={16} /></button>
            <button type="button" aria-label={playing ? tx("Pause", "Dayandır") : tx("Play", "Oynat")}
              onClick={() => { if (!playing && stage >= all.length - 1) setSelRaw(all[0]!.id); setPlaying((p) => !p); }}
              className="grid h-10 w-10 place-items-center rounded-full bg-accent-fill text-accent-on shadow-[0_6px_16px_rgba(37,99,235,.35)] hover:bg-accent-hover">
              <Icon name={playing ? "pause" : stage >= all.length - 1 ? "refresh" : "play"} size={16} />
            </button>
            <button type="button" aria-label={tx("Next step", "Növbəti addım")} disabled={stage >= all.length - 1}
              onClick={() => { setPlaying(false); setSelRaw(all[Math.min(all.length - 1, stage + 1)]!.id); }}
              className="grid h-9 w-9 place-items-center rounded-full border border-line-subtle text-secondary hover:text-primary disabled:opacity-40"><Icon name="chevronRight" size={16} /></button>
          </div>
          <div key={sel} className="nx-anim min-w-0 flex-1">
            <div className="text-[12px] font-semibold uppercase tracking-wide text-accent-fg">{tx(`Step ${stage + 1} of ${all.length}`, `Addım ${stage + 1} / ${all.length}`)} · {stage < PREP.length ? tx("data preparation", "data hazırlığı") : tx("question → answer", "sual → cavab")}</div>
            <div className="truncate text-[15px] font-semibold text-primary">{all[stage]!.title[lang]} <span className="font-normal text-secondary">— {all[stage]!.short[lang]}</span></div>
          </div>
          <div className="flex items-center gap-1.5">
            {all.map((s, i) => (
              <button key={s.id} type="button" aria-label={s.title[lang]} onClick={() => setSel(s.id)}
                className={cn("h-2.5 rounded-full transition-all duration-500", i === stage ? "w-7 bg-accent-fill" : i < stage ? "w-2.5 bg-accent-fill/50" : "w-2.5 bg-line")} />
            ))}
          </div>
          {playing && <div key={`p${sel}`} className="nx-how-timer h-1 w-full overflow-hidden rounded-full bg-sunken"><div className="h-full rounded-full bg-accent-fill" /></div>}
        </div>
      </div>
      <div className="mb-4 grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat icon="folder" tone="blue" label={tx("Sources", "Mənbə")} value={nFiles || null} />
        <Stat icon="rows" tone="indigo" label={tx("Records", "Qeyd")} value={rows || null} />
        <Stat icon="table" tone="violet" label={tx("Data tables", "Cədvəl")} value={nTables || null} />
        <Stat icon="graph" tone="green" label={tx("Graph nodes", "Qraf düyünü")} value={nodes || null} />
      </div>
      <div className="space-y-4">
        <Stage title={tx("1 · Data preparation", "1 · Data hazırlığı")} sub={tx("once, and on every data update", "bir dəfə və hər data yenilənməsində")}
          steps={PREP} start={1} lang={lang} sel={sel} setSel={setSel} lit={lit} done={new Set()} />
        <Stage title={tx("2 · Question → answer", "2 · Sual → cavab")} sub={tx("on every question, in seconds", "hər sualda, saniyələr ərzində")}
          steps={ASK} start={5} lang={lang} sel={sel} setSel={setSel} lit={lit} done={done}
          progress={run.isPending ? 6 : run.data ? Math.round((done.size / ASK.length) * 100) : null} />
      </div>

      <div className="mt-4 grid gap-4 lg:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]">
        {/* explanation of the selected step */}
        <section key={step.id} className="nx-card nx-anim min-w-0 p-5 md:p-6" aria-live="polite">
          <div className="flex items-center gap-3">
            <IconTile name={step.icon} tone={step.tone} size={40} />
            <h3 className="text-[19px] font-semibold text-primary">{step.title[lang]}</h3>
          </div>
          <p className="mt-3 text-[15px] leading-6 text-primary">{step.what[lang]}</p>
          <p className="mt-3 flex gap-2 rounded-xl bg-accent-subtle px-3.5 py-2.5 text-[14px] leading-5 text-primary">
            <Icon name="bulb" size={16} className="mt-0.5 shrink-0 text-accent-fg" />
            <span><strong>{tx("For management: ", "Rəhbərlik üçün: ")}</strong>{step.why[lang]}</span>
          </p>
          {live[step.id] && <p className="mt-3 text-[13.5px] text-secondary"><Icon name="activity" size={14} className="mr-1 inline text-accent-fg" />{tx("Now in this system: ", "Hazırda bu sistemdə: ")}{live[step.id]}</p>}
          {trace?.[step.id] && (
            <dl className="mt-4 divide-y divide-line-subtle rounded-xl border border-line-subtle">
              <div className="bg-sunken/60 px-3.5 py-2 text-[12px] font-semibold uppercase tracking-wide text-muted">{tx("What happened with your question", "Sualınızla nə baş verdi")}</div>
              {(trace[step.id] ?? []).map((r, i) => (
                <div key={i} className="grid gap-0.5 px-3.5 py-2 sm:grid-cols-[minmax(7rem,10rem)_minmax(0,1fr)] sm:gap-3">
                  <dt className="text-[13px] text-secondary">{r.label}</dt>
                  <dd className="min-w-0 break-words text-[14px] font-medium text-primary">{r.value}</dd>
                </div>
              ))}
            </dl>
          )}
        </section>

        {/* trace a real question */}
        <section className="nx-card nx-anim min-w-0 p-5 md:p-6">
          <h3 className="flex items-center gap-2 text-[17px] font-semibold text-primary"><Icon name="play" size={16} className="text-accent-fg" />{tx("Trace a real question", "Real sualı izlə")}</h3>
          <p className="mt-1 text-[13.5px] leading-5 text-secondary">{tx("Runs a real investigation on the loaded data (Standard mode, no AI cost) and lights up each step.",
            "Yüklənmiş data üzərində real araşdırma aparır (Standart rejim, AI xərci yoxdur) və hər addımı işıqlandırır.")}</p>
          <form className="mt-3 flex gap-2" onSubmit={(e) => { e.preventDefault(); if (q.trim()) play(); }}>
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
          {run.data && (
            <ol className="mt-4 space-y-1.5">
              {ASK.map((s, i) => (
                <li key={s.id}>
                  <button type="button" onClick={() => setSel(s.id)}
                    className={cn("flex w-full items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-left text-[13.5px] transition-colors",
                      lit === s.id ? "bg-accent-subtle font-semibold text-accent-fg" : "text-primary hover:bg-hover")}>
                    <span className={cn("grid h-5 w-5 place-items-center rounded-full text-[11px] font-bold",
                      lit === s.id ? "bg-accent-fill text-accent-on" : "bg-sunken text-muted")}>{5 + i}</span>
                    <span className="min-w-0 flex-1 truncate">{s.title[lang]}: <span className="font-normal text-secondary">{trace?.[s.id]?.[0]?.value}</span></span>
                  </button>
                </li>
              ))}
            </ol>
          )}
          {run.data && (
            <a href={`/investigations/${run.data.answer_id}`} className="mt-3 inline-flex items-center gap-1.5 text-[13.5px] font-semibold text-accent-fg hover:underline">
              {tx("Open the full answer", "Tam cavabı aç")}<Icon name="arrowRight" size={14} />
            </a>
          )}
          <ul className="mt-5 grid gap-2 border-t border-line-subtle pt-4 text-[13.5px] text-primary sm:grid-cols-2">
            {[["shield", tx("Read-only: source systems are never changed", "Yalnız oxuma: mənbə sistemlər dəyişmir")],
              ["computation", tx("Numbers come from calculation, not from AI", "Rəqəmlər AI-dan yox, hesablamadan gəlir")],
              ["checkCircle", tx("Every claim is checked against evidence", "Hər iddia sübutla yoxlanılır")],
              ["eyeOff", tx("Personal data is masked", "Şəxsi məlumatlar gizlədilir")]].map(([ic, t]) => (
              <li key={t} className="flex items-start gap-2"><Icon name={ic as IconName} size={15} className="mt-0.5 shrink-0 text-accent-fg" />{t}</li>
            ))}
          </ul>
        </section>
      </div>
    </div>
  );
}
