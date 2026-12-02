"use client";

/**
 * "How it works" as a story: ONE step on screen at a time, each with its own animated picture, what goes in and
 * what comes out, and a clear hand-over to the next step. A stepper on top shows where you are in the whole flow.
 * Example values in the pictures are marked as examples; real values come from "Trace a real question".
 */
import { useEffect, useState } from "react";
import { Icon, IconTile, type IconName } from "@/components/ui/Icon";
import { cn } from "@/lib/cn";

type Tone = "blue" | "indigo" | "green" | "amber" | "red" | "violet" | "cyan" | "slate";
export type StoryStep = {
  id: string; icon: IconName; tone: Tone; group: 0 | 1;
  title: [string, string]; what: [string, string]; why: [string, string]; input: [string, string]; output: [string, string];
};

export const STORY: StoryStep[] = [
  { id: "sources", icon: "folder", tone: "blue", group: 0, title: ["Sources", "Mənbələr"],
    what: ["Files and systems are taken as they are — Excel, CSV, PDF reports, 1C, SAP, databases, APIs. Read-only: nothing is written back.",
      "Fayllar və sistemlər olduğu kimi qəbul edilir — Excel, CSV, PDF hesabatlar, 1C, SAP, bazalar, API-lər. Yalnız oxuma: geri heç nə yazılmır."],
    why: ["No migration project, no change to existing systems.", "Data köçürmə layihəsi və mövcud sistemlərdə dəyişiklik lazım deyil."],
    input: ["files and systems of every department", "bütün şöbələrin fayl və sistemləri"], output: ["raw tables", "xam cədvəllər"] },
  { id: "read", icon: "compass", tone: "indigo", group: 0, title: ["Reading & matching", "Oxuma və uyğunlaşdırma"],
    what: ["Every column is recognised — any language, SAP codes, abbreviations — and matched to one common model. AI proposes, the data confirms; unclear cases go to a person.",
      "Hər sütun tanınır — istənilən dil, SAP kodları, qısaltmalar — və vahid modelə uyğunlaşdırılır. AI təklif edir, data təsdiqləyir; aydın olmayan hallar insana göndərilir."],
    why: ["Different departments' files become comparable without re-typing.", "Fərqli şöbələrin faylları əl ilə yenidən yazılmadan müqayisə oluna bilir."],
    input: ["raw tables", "xam cədvəllər"], output: ["recognised columns", "tanınmış sütunlar"] },
  { id: "quality", icon: "shield", tone: "amber", group: 0, title: ["Quality check", "Keyfiyyət yoxlaması"],
    what: ["Every row is checked: duplicates, empty or impossible values, conflicts, stale data. Problems are listed with file and row; personal data is masked.",
      "Hər sətir yoxlanılır: təkrarlar, boş və ya mümkünsüz dəyərlər, ziddiyyətlər, köhnəlmiş data. Problemlər fayl və sətri ilə göstərilir; şəxsi məlumatlar gizlədilir."],
    why: ["You know how far the data can be trusted.", "Dataya nə qədər güvənmək olacağını bilirsiniz."],
    input: ["recognised columns", "tanınmış sütunlar"], output: ["clean records + problem list", "təmiz qeydlər + problem siyahısı"] },
  { id: "model", icon: "graph", tone: "green", group: 0, title: ["One model + knowledge graph", "Vahid model + bilik qrafı"],
    what: ["All records land in one model; a knowledge graph links plants, lines, machines, products, orders and documents.",
      "Bütün qeydlər vahid modelə düşür; bilik qrafı zavod, xətt, avadanlıq, məhsul, sifariş və sənədləri bir-birinə bağlayır."],
    why: ["A stop can be followed all the way to the orders it put at risk.", "Bir dayanmanın hansı sifarişləri riskə saldığını sona qədər izləmək olur."],
    input: ["clean records", "təmiz qeydlər"], output: ["connected company data", "əlaqələndirilmiş şirkət datası"] },
  { id: "question", icon: "search", tone: "blue", group: 1, title: ["Question", "Sual"],
    what: ["A manager asks in plain language, Azerbaijani or English. No reports to build, no SQL to know.",
      "Rəhbər sadə dildə — Azərbaycan və ya ingilis dilində — soruşur. Hesabat qurmaq və ya SQL bilmək lazım deyil."],
    why: ["Anyone can get an answer in seconds.", "Hər kəs saniyələr ərzində cavab ala bilir."],
    input: ["a question in plain language", "sadə dildə sual"], output: ["question text", "sualın mətni"] },
  { id: "understand", icon: "compass", tone: "indigo", group: 1, title: ["Understanding", "Anlama"],
    what: ["The question becomes a precise request: which measure, which period, compared with what, which line / product / customer, which conditions.",
      "Sual dəqiq sorğuya çevrilir: hansı göstərici, hansı dövr, nə ilə müqayisə, hansı xətt / məhsul / müştəri, hansı şərtlər."],
    why: ["Every filter is shown on the answer and can be changed.", "Hər filtr cavabda göstərilir və dəyişdirilə bilər."],
    input: ["question text", "sualın mətni"], output: ["precise request", "dəqiq sorğu"] },
  { id: "compute", icon: "computation", tone: "violet", group: 1, title: ["Calculation", "Hesablama"],
    what: ["The calculation engine runs checked, read-only SQL. Numbers come from the data — never from the AI. Cancelled records, duplicates and currencies are handled.",
      "Hesablama mühərriki yoxlanılmış, yalnız oxuyan SQL icra edir. Rəqəmlər datadan gəlir — heç vaxt AI-dan yox. Ləğv edilmiş qeydlər, təkrarlar və valyutalar nəzərə alınır."],
    why: ["The same question always gives the same number.", "Eyni sual həmişə eyni rəqəmi verir."],
    input: ["precise request", "dəqiq sorğu"], output: ["numbers + the records behind them", "rəqəmlər + arxasındakı qeydlər"] },
  { id: "verify", icon: "checkCircle", tone: "amber", group: 1, title: ["Evidence check", "Sübut yoxlaması"],
    what: ["Every sentence and number of the answer is checked against its evidence. What cannot be confirmed is removed; if the data has no answer, the system says so.",
      "Cavabın hər cümləsi və rəqəmi sübutu ilə yoxlanılır. Təsdiqlənməyən silinir; datada cavab yoxdursa, sistem bunu açıq deyir."],
    why: ["No invented numbers — the core rule of the product.", "Uydurma rəqəm yoxdur — məhsulun əsas qaydası."],
    input: ["numbers and claims", "rəqəmlər və iddialar"], output: ["confirmed claims only", "yalnız təsdiqlənmiş iddialar"] },
  { id: "answer", icon: "investigation", tone: "green", group: 1, title: ["Answer", "Cavab"],
    what: ["A short result, the right chart, the methodology and a link from every number down to the original file row.",
      "Qısa nəticə, uyğun qrafik, metodologiya və hər rəqəmdən orijinal fayl sətrinə keçid."],
    why: ["Decisions can be defended — the source is one click away.", "Qərarı əsaslandırmaq olur — mənbə bir klik uzaqlıqdadır."],
    input: ["confirmed claims", "təsdiqlənmiş iddialar"], output: ["answer for the manager", "rəhbər üçün cavab"] },
];

/* ------------------------------------------------------------------ one picture per step */
function Pop({ i, children, className }: { i: number; children: React.ReactNode; className?: string }) {
  return <div className={cn("nx-how-card", className)} style={{ animationDelay: `${i * 260}ms` }}>{children}</div>;
}

function VSources({ l }: { l: 0 | 1 }) {
  const files: [string, string][] = [["Excel", "#16a34a"], ["CSV", "#0d9488"], ["PDF", "#dc2626"], ["1C", "#f59e0b"], ["SAP", "#2563eb"], ["SQL", "#7c3aed"], ["API", "#0891b2"]];
  return (
    <div className="flex h-full items-center gap-6">
      <div className="grid flex-1 grid-cols-2 gap-2.5 sm:grid-cols-3">
        {files.map(([n, c], i) => (
          <Pop key={n} i={i}>
            <div className="nx-how-fly flex items-center gap-2 rounded-xl border bg-surface px-3 py-2.5 shadow-sm" style={{ borderColor: c, animationDelay: `${1.8 + i * 0.25}s` }}>
              <span className="grid h-7 w-7 place-items-center rounded-lg text-[11px] font-bold text-[#ffffff]" style={{ background: c }}>{n.slice(0, 3)}</span>
              <span className="text-[13.5px] font-semibold text-primary">{n}</span>
            </div>
          </Pop>
        ))}
      </div>
      <Icon name="arrowRight" size={26} className="nx-how-nudge shrink-0 text-accent-fg" />
      <Pop i={7} className="shrink-0">
        <div className="grid h-28 w-28 place-items-center rounded-3xl bg-gradient-to-br from-[#3b82f6] to-[#1e40af] text-center text-[13px] font-bold text-[#ffffff] shadow-[0_12px_30px_rgba(37,99,235,.4)]">
          UniDocAI<br /><span className="text-[11px] font-medium opacity-80">{l ? "qəbul edir" : "takes in"}</span>
        </div>
      </Pop>
    </div>
  );
}

function VRead({ l }: { l: 0 | 1 }) {
  const rows: [string, string, "ai" | "rule" | "human"][] = [
    ["Tarix", l ? "tarix" : "date", "rule"], ["Avad. kodu", l ? "avadanlıq" : "equipment", "ai"],
    ["Dayanma, dəq", l ? "müddət (dəq)" : "duration (min)", "rule"], ["EQUNR", l ? "avadanlıq" : "equipment", "ai"], ["Kol5", "?", "human"],
  ];
  const badge = { ai: ["AI", "#4f46e5"], rule: [l ? "qayda" : "rule", "#0d9488"], human: [l ? "insan qərarı" : "person decides", "#d97706"] } as const;
  return (
    <div className="space-y-2">
      <div className="grid grid-cols-[1fr_auto_1fr_auto] gap-x-3 px-1 text-[11.5px] font-semibold uppercase tracking-wide text-muted">
        <span>{l ? "Fayldakı sütun" : "Column in the file"}</span><span /><span>{l ? "Vahid model" : "Common model"}</span><span />
      </div>
      {rows.map(([a, b, k], i) => (
        <Pop key={a} i={i}>
          <div className="grid grid-cols-[1fr_auto_1fr_auto] items-center gap-x-3 rounded-xl border border-line-subtle bg-surface px-3 py-2">
            <code className="truncate font-mono text-[13px] text-primary">{a}</code>
            <Icon name="arrowRight" size={16} className="text-accent-fg" />
            <span className={cn("truncate text-[13.5px] font-semibold", b === "?" ? "text-[#d97706]" : "text-primary")}>{b}</span>
            <span className="rounded-full px-2 py-0.5 text-[11px] font-bold text-[#ffffff]" style={{ background: badge[k][1] }}>{badge[k][0]}</span>
          </div>
        </Pop>
      ))}
    </div>
  );
}

function VQuality({ l }: { l: 0 | 1 }) {
  const rows: [string, "ok" | "dup" | "empty"][] = [
    ["BKU-L1 · 2026-10-03 · 45 " + (l ? "dəq" : "min"), "ok"], ["BKU-L1 · 2026-10-03 · 45 " + (l ? "dəq" : "min"), "dup"],
    ["BKU-L2 · 2026-10-04 · 30 " + (l ? "dəq" : "min"), "ok"], ["SMQ-L1 · 2026-10-05 · —", "empty"], ["SMQ-L2 · 2026-10-06 · 120 " + (l ? "dəq" : "min"), "ok"],
  ];
  const tag = { ok: [l ? "təmiz" : "clean", "#16a34a", "check"], dup: [l ? "təkrar" : "duplicate", "#dc2626", "close"], empty: [l ? "boş dəyər" : "empty value", "#d97706", "alertCircle"] } as const;
  return (
    <div className="relative overflow-hidden rounded-2xl border border-line-subtle bg-surface p-2">
      <div className="nx-how-scanbar pointer-events-none absolute inset-x-0 h-10 bg-gradient-to-b from-transparent via-[#f59e0b]/25 to-transparent" />
      {rows.map(([t, k], i) => (
        <div key={i} className="flex items-center gap-3 border-b border-line-subtle px-2 py-2.5 last:border-0">
          <code className="flex-1 truncate font-mono text-[13px] text-primary">{t}</code>
          <span className="nx-how-pop inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11.5px] font-bold text-[#ffffff]" style={{ background: tag[k][1], animationDelay: `${0.5 + i * 0.45}s` }}>
            <Icon name={tag[k][2]} size={11} />{tag[k][0]}
          </span>
        </div>
      ))}
    </div>
  );
}

function VModel({ l }: { l: 0 | 1 }) {
  const nodes: [string, number, number, string][] = [
    [l ? "Zavod" : "Plant", 60, 50, "#2563eb"], [l ? "Xətt" : "Line", 200, 50, "#4f46e5"], [l ? "Avadanlıq" : "Machine", 340, 50, "#0891b2"],
    [l ? "Məhsul" : "Product", 130, 170, "#16a34a"], [l ? "Sifariş" : "Order", 280, 170, "#f59e0b"], [l ? "Sənəd" : "Document", 420, 170, "#7c3aed"],
  ];
  const edges: [number, number][] = [[0, 1], [1, 2], [1, 3], [3, 4], [2, 5], [2, 4]];
  return (
    <svg viewBox="0 0 480 220" className="h-full w-full">
      {edges.map(([a, b], i) => (
        <line key={i} x1={nodes[a]![1]} y1={nodes[a]![2]} x2={nodes[b]![1]} y2={nodes[b]![2]} stroke="var(--nx-accent-fill)" strokeWidth="2.5" strokeOpacity="0.5"
          strokeDasharray="300" strokeDashoffset="300" className="nx-how-draw" style={{ animationDelay: `${1.4 + i * 0.35}s` }} />
      ))}
      {nodes.map(([n, x, y, c], i) => (
        <g key={n} className="nx-how-node" style={{ animationDelay: `${i * 0.2}s` }}>
          <circle cx={x} cy={y} r="26" fill={c} opacity="0.14" />
          <circle cx={x} cy={y} r="17" fill={c} />
          <text x={x} y={y + 44} textAnchor="middle" fontSize="13" fontWeight="600" fill="currentColor">{n}</text>
        </g>
      ))}
    </svg>
  );
}

function VQuestion({ l }: { l: 0 | 1 }) {
  const q = l ? "Keçən ay satışlarımız düşdümü?" : "Did our sales fall last month?";
  const [n, setN] = useState(0);
  useEffect(() => {
    setN(0);
    const t = setInterval(() => setN((x) => (x >= q.length ? x : x + 1)), 55);
    return () => clearInterval(t);
  }, [q]);
  return (
    <div className="flex h-full flex-col justify-center gap-4">
      <div className="flex items-center gap-3 rounded-2xl border-2 border-accent-fg bg-surface px-4 py-4 shadow-[0_10px_30px_rgba(37,99,235,.15)]">
        <Icon name="search" size={20} className="text-accent-fg" />
        <span className="text-[17px] font-medium text-primary">{q.slice(0, n)}<span className="nx-caret ml-0.5 inline-block h-5 w-0.5 translate-y-1 bg-accent-fg" /></span>
      </div>
      <div className="flex flex-wrap gap-2 text-[13px] text-secondary">
        {(l ? ["Dünən 1-ci xətt niyə dayandı?", "Ən çox satılan məhsul hansıdır?", "Ötən ay OEE nə qədər olub?"] : ["Why did line 1 stop yesterday?", "Which product sold the most?", "What was OEE last month?"]).map((x, i) => (
          <Pop key={x} i={i + 3}><span className="rounded-full border border-line-subtle bg-surface px-3 py-1">{x}</span></Pop>
        ))}
      </div>
    </div>
  );
}

function VUnderstand({ l }: { l: 0 | 1 }) {
  const chips: [string, string, string][] = [
    [l ? "Göstərici" : "Measure", l ? "satış dəyəri (miqdar × qiymət)" : "sales value (qty × price)", "#2563eb"],
    [l ? "Dövr" : "Period", l ? "ötən ay" : "last month", "#4f46e5"],
    [l ? "Müqayisə" : "Compared with", l ? "əvvəlki ay" : "the month before", "#0891b2"],
    [l ? "Şərt" : "Condition", l ? "ləğv edilmişlər çıxarılır" : "cancelled excluded", "#d97706"],
  ];
  return (
    <div className="flex h-full flex-col justify-center gap-3">
      <div className="rounded-xl bg-sunken px-4 py-2.5 text-[15px] text-secondary">“{l ? "Keçən ay satışlarımız düşdümü?" : "Did our sales fall last month?"}”</div>
      <Icon name="chevronDown" size={20} className="nx-how-nudge-y mx-auto text-accent-fg" />
      <div className="grid gap-2 sm:grid-cols-2">
        {chips.map(([k, v, c], i) => (
          <Pop key={k} i={i + 1}>
            <div className="rounded-xl border-l-4 bg-surface px-3 py-2 shadow-sm ring-1 ring-line-subtle" style={{ borderLeftColor: c }}>
              <div className="text-[11.5px] font-semibold uppercase tracking-wide" style={{ color: c }}>{k}</div>
              <div className="text-[14px] font-semibold text-primary">{v}</div>
            </div>
          </Pop>
        ))}
      </div>
    </div>
  );
}

function VCompute({ l }: { l: 0 | 1 }) {
  const lines = ["SELECT sum(qty * unit_price)", "FROM sales_order", "WHERE order_date in <period>", "  AND status NOT IN ('cancelled')"];
  return (
    <div className="flex h-full flex-col justify-center gap-3">
      <div className="rounded-xl bg-[#0f172a] p-4 font-mono text-[13px] leading-6 text-[#e2e8f0]">
        {lines.map((x, i) => (
          <div key={i} className="nx-how-type overflow-hidden whitespace-nowrap" style={{ animationDelay: `${i * 0.55}s` }}>
            <span className="text-[#60a5fa]">{x.split(" ")[0]}</span> {x.split(" ").slice(1).join(" ")}
          </div>
        ))}
      </div>
      <div className="grid grid-cols-3 gap-2 text-center">
        {[[l ? "yalnız oxuma" : "read-only", "shield"], [l ? "SQL qoruyucusu" : "SQL guard", "check"], [l ? "qeyd izi saxlanılır" : "row lineage kept", "link"]].map(([t, ic], i) => (
          <Pop key={t} i={i + 5}>
            <div className="flex items-center justify-center gap-1.5 rounded-xl bg-[#7c3aed]/10 px-2 py-2 text-[12.5px] font-semibold text-[#6d28d9]"><Icon name={ic as IconName} size={13} />{t}</div>
          </Pop>
        ))}
      </div>
    </div>
  );
}

function VVerify({ l }: { l: 0 | 1 }) {
  const claims: [string, string, boolean][] = [
    [l ? "Oktyabrda satış dəyəri artıb" : "Sales value rose in October", "E2 · E3", true],
    [l ? "Dəyişiklik +1,6%" : "Change +1.6%", "E4", true],
    [l ? "Artım reklam kampaniyası sayəsində olub" : "The rise was due to an ad campaign", l ? "sübut yoxdur" : "no evidence", false],
  ];
  return (
    <div className="flex h-full flex-col justify-center gap-2.5">
      {claims.map(([t, e, ok], i) => (
        <Pop key={t} i={i}>
          <div className={cn("flex items-center gap-3 rounded-xl border px-3 py-2.5", ok ? "border-[#16a34a]/40 bg-[#16a34a]/5" : "border-[#dc2626]/40 bg-[#dc2626]/5")}>
            <span className={cn("nx-how-pop grid h-6 w-6 shrink-0 place-items-center rounded-full text-[#ffffff]", ok ? "bg-[#16a34a]" : "bg-[#dc2626]")} style={{ animationDelay: `${0.8 + i * 0.5}s` }}>
              <Icon name={ok ? "check" : "close"} size={13} />
            </span>
            <span className={cn("flex-1 text-[14px]", ok ? "text-primary" : "nx-how-strike text-secondary")} style={{ animationDelay: `${1.2 + i * 0.5}s` }}>{t}</span>
            <span className={cn("rounded-md px-2 py-0.5 font-mono text-[11.5px] font-semibold", ok ? "bg-[#2563eb]/10 text-[#1d4ed8]" : "bg-[#dc2626]/10 text-[#b91c1c]")}>{e}</span>
          </div>
        </Pop>
      ))}
      <Pop i={4}><p className="text-[12.5px] text-secondary">{l ? "Təsdiqlənməyən iddia cavabdan silinir." : "A claim without evidence is removed from the answer."}</p></Pop>
    </div>
  );
}

function VAnswer({ l }: { l: 0 | 1 }) {
  const bars = [62, 74, 77, 79, 76, 78];
  return (
    <div className="flex h-full flex-col justify-center gap-3 rounded-2xl border border-[#16a34a]/40 bg-surface p-4 shadow-[0_12px_30px_rgba(22,163,74,.12)]">
      <Pop i={0}><div className="flex items-center gap-2 text-[16px] font-semibold text-primary"><Icon name="checkCircle" size={18} className="text-[#16a34a]" />{l ? "Xeyr, düşməyib — satış artıb" : "No — sales rose"}</div></Pop>
      <div className="flex h-24 items-end gap-2 px-1">
        {bars.map((h, i) => (
          <div key={i} className="nx-how-bar flex-1 rounded-t-md bg-gradient-to-t from-[#2563eb] to-[#60a5fa]" style={{ height: `${h}%`, animationDelay: `${0.3 + i * 0.12}s`, opacity: i === bars.length - 1 ? 1 : 0.55 }} />
        ))}
      </div>
      <Pop i={3}>
        <div className="flex flex-wrap gap-1.5 text-[12px]">
          <span className="rounded-full bg-[#2563eb]/10 px-2 py-0.5 font-semibold text-[#1d4ed8]">{l ? "Metodologiya" : "Methodology"}</span>
          <span className="rounded-full bg-[#16a34a]/10 px-2 py-0.5 font-semibold text-[#15803d]">{l ? "Mənbə: erp_sales_orders.csv, sətir 214" : "Source: erp_sales_orders.csv, row 214"}</span>
        </div>
      </Pop>
    </div>
  );
}

const PICTURES: Record<string, (p: { l: 0 | 1 }) => React.ReactElement> = {
  sources: VSources, read: VRead, quality: VQuality, model: VModel, question: VQuestion,
  understand: VUnderstand, compute: VCompute, verify: VVerify, answer: VAnswer,
};

/* ------------------------------------------------------------------ the story */
export function StepStory({ index, onIndex, playing, onPlaying, lang, real }: {
  index: number; onIndex: (i: number) => void; playing: boolean; onPlaying: (p: boolean) => void; lang: 0 | 1;
  real?: Record<string, { label: string; value: string }[]> | null;
}) {
  const s = STORY[index]!;
  const next = STORY[index + 1];
  const Pic = PICTURES[s.id]!;
  const T = (en: string, az: string) => (lang ? az : en);
  const groups = [T("Data preparation", "Data hazırlığı"), T("Question → answer", "Sual → cavab")];

  return (
    <section className="nx-card overflow-hidden">
      {/* stepper */}
      <div className="border-b border-line-subtle px-4 pb-3 pt-4 md:px-6">
        <div className="mb-2 grid grid-cols-[4fr_5fr] gap-3 text-[11.5px] font-semibold uppercase tracking-wide">
          {groups.map((g, gi) => <span key={g} className={cn(s.group === gi ? "text-accent-fg" : "text-muted")}>{gi + 1} · {g}</span>)}
        </div>
        <div className="relative flex items-center justify-between">
          <div className="absolute inset-x-3 top-1/2 h-1 -translate-y-1/2 rounded-full bg-line" />
          <div className="absolute left-3 top-1/2 h-1 -translate-y-1/2 rounded-full bg-gradient-to-r from-[#2563eb] via-[#22d3ee] to-[#22c55e] transition-[width] duration-700"
            style={{ width: `calc(${(index / (STORY.length - 1)) * 100}% - ${(index / (STORY.length - 1)) * 24}px)` }} />
          {STORY.map((x, i) => (
            <button key={x.id} type="button" onClick={() => { onPlaying(false); onIndex(i); }} aria-label={x.title[lang]} aria-current={i === index ? "step" : undefined}
              className={cn("relative z-[1] grid h-8 w-8 place-items-center rounded-full border-2 text-[12px] font-bold transition-all duration-300",
                i === index ? "scale-125 border-accent-fg bg-accent-fill text-accent-on shadow-[0_0_0_6px_rgba(37,99,235,.15)]"
                  : i < index ? "border-[#16a34a] bg-[#16a34a] text-[#ffffff]" : "border-line bg-surface text-muted hover:border-accent-fg")}>
              {i < index ? <Icon name="check" size={13} /> : i + 1}
            </button>
          ))}
        </div>
      </div>

      {/* the current step, on its own */}
      <div key={s.id} className="grid gap-6 p-5 md:grid-cols-[minmax(0,1.1fr)_minmax(0,1fr)] md:p-7">
        <div className="nx-anim min-h-[260px] rounded-2xl bg-sunken/50 p-4 text-primary md:p-5">
          <Pic l={lang} />
          {s.group === 1 && !real && <p className="mt-3 text-right text-[11.5px] text-muted">{T("illustration — real values: 'Trace a real question' below", "nümunə — real dəyərlər üçün aşağıda «Real sualı izlə»")}</p>}
        </div>
        <div className="nx-anim flex min-w-0 flex-col">
          <div className="flex items-center gap-3">
            <IconTile name={s.icon} tone={s.tone} size={44} />
            <div>
              <div className="text-[12px] font-semibold uppercase tracking-wide text-accent-fg">{T(`Step ${index + 1} of ${STORY.length}`, `Addım ${index + 1} / ${STORY.length}`)}</div>
              <h2 className="text-[22px] font-semibold leading-7 text-primary">{s.title[lang]}</h2>
            </div>
          </div>
          <p className="mt-3 text-[15.5px] leading-6 text-primary">{s.what[lang]}</p>
          <p className="mt-3 flex gap-2 rounded-xl bg-accent-subtle px-3.5 py-2.5 text-[14px] leading-5 text-primary">
            <Icon name="bulb" size={16} className="mt-0.5 shrink-0 text-accent-fg" />
            <span><strong>{T("For management: ", "Rəhbərlik üçün: ")}</strong>{s.why[lang]}</span>
          </p>
          {/* in -> out: how this step connects to its neighbours */}
          <div className="mt-4 flex flex-wrap items-center gap-2 text-[13px]">
            <span className="rounded-lg bg-sunken px-2.5 py-1.5 text-secondary"><b className="text-primary">{T("In", "Giriş")}:</b> {s.input[lang]}</span>
            <Icon name="arrowRight" size={16} className="nx-how-nudge text-accent-fg" />
            <span className="rounded-lg bg-[#16a34a]/10 px-2.5 py-1.5 text-[#166534] dark:text-[#86efac]"><b>{T("Out", "Çıxış")}:</b> {s.output[lang]}</span>
          </div>
          {real?.[s.id] && (
            <dl className="mt-4 divide-y divide-line-subtle rounded-xl border border-line-subtle">
              <div className="bg-sunken/60 px-3.5 py-1.5 text-[11.5px] font-semibold uppercase tracking-wide text-muted">{T("With your question", "Sizin sualınızla")}</div>
              {real[s.id]!.map((r, i) => (
                <div key={i} className="grid gap-0.5 px-3.5 py-1.5 sm:grid-cols-[minmax(6rem,9rem)_minmax(0,1fr)] sm:gap-3">
                  <dt className="text-[12.5px] text-secondary">{r.label}</dt>
                  <dd className="min-w-0 break-words text-[13.5px] font-medium text-primary">{r.value}</dd>
                </div>
              ))}
            </dl>
          )}
          <div className="mt-auto flex flex-wrap items-center gap-2 pt-5">
            <button type="button" disabled={index === 0} onClick={() => { onPlaying(false); onIndex(index - 1); }}
              className="inline-flex h-10 items-center gap-1.5 rounded-xl border border-line-subtle px-3 text-[13.5px] text-secondary hover:text-primary disabled:opacity-40">
              <Icon name="chevronLeft" size={15} />{T("Back", "Geri")}
            </button>
            <button type="button" onClick={() => { if (!playing && index >= STORY.length - 1) onIndex(0); onPlaying(!playing); }}
              className="inline-flex h-10 items-center gap-1.5 rounded-xl border border-line-subtle px-3 text-[13.5px] text-secondary hover:text-primary">
              <Icon name={playing ? "pause" : "play"} size={15} />{playing ? T("Pause", "Dayandır") : index >= STORY.length - 1 ? T("Replay", "Yenidən") : T("Auto-play", "Avtomatik")}
            </button>
            {next ? (
              <button type="button" onClick={() => { onPlaying(false); onIndex(index + 1); }}
                className="ml-auto inline-flex h-10 items-center gap-2 rounded-xl bg-accent-fill px-4 text-[14px] font-semibold text-accent-on hover:bg-accent-hover">
                {T("Next", "Növbəti")}: {next.title[lang]}<Icon name="arrowRight" size={15} />
              </button>
            ) : (
              <span className="ml-auto inline-flex items-center gap-1.5 text-[14px] font-semibold text-[#16a34a]"><Icon name="checkCircle" size={16} />{T("That is the whole flow", "Bütün axın budur")}</span>
            )}
          </div>
          {playing && <div key={`t${s.id}`} className="nx-how-timer nx-how-timer-long mt-3 h-1 overflow-hidden rounded-full bg-sunken"><div className="h-full rounded-full bg-accent-fill" /></div>}
        </div>
      </div>
    </section>
  );
}
