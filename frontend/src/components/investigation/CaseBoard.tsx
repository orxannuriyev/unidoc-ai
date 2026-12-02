"use client";


import { MethodologyPanel } from "./MethodologyPanel";
import { FilterBar } from "./FilterBar";
import { Icon } from "@/components/ui/Icon";
import { useMemo, useState } from "react";
import { Tabs } from "@/components/ui/Tabs";
import { useT, useTx } from "@/lib/i18n";
import type { Answer, ChartSpec, Finding, FindingStatus, ImpactStep, TimelineEvent, TraceStep } from "@/lib/api/types";
import { EvidenceScope, useEvidence } from "@/components/evidence/EvidenceContext";
import type { EvidenceRef } from "@/lib/api/types";
import { CitationList } from "@/components/evidence/CitationChip";
import { ChartFrame } from "@/components/charts/ChartFrame";
import { Pane, PaneGrid } from "@/components/ui/Pane";
import { Button } from "@/components/ui/Button";
import { CauseBasisBadge, EvidenceStatusBadge, SeverityBadge } from "@/components/ui/Badge";
import { EvidenceGlyph } from "@/components/ui/Glyph";
import { EmptyState } from "@/components/ui/States";
import { useCreateReport } from "@/lib/api/hooks";
import { saveBlob } from "@/lib/api/client";
import { formatDuration, formatNumber, formatTs } from "@/lib/format";
import { cn } from "@/lib/cn";
import { ResultSummary } from "./ResultSummary";
import { PrimaryVisual, SecondaryVisuals } from "./VisualPanel";
import { ConflictsBlock, GapsBlock } from "./IntegrityPanel";
import { InvestigationReplay } from "./InvestigationReplay";
import { LogoMark } from "@/components/brand/Logo";

const STATUS_ORDER: FindingStatus[] = ["verified", "inferred", "insufficient_evidence"];
const STATUS_TITLE: Record<FindingStatus, string> = {
  verified: "Verified by records",
  inferred: "Inferred (association, precedence or hypothesis)",
  insufficient_evidence: "Could not be established",
};
const STATUS_TITLE_AZ: Record<FindingStatus, string> = {
  verified: "Qeydlərlə təsdiqlənib",
  inferred: "Ehtimal (əlaqə, zaman ardıcıllığı və ya fərziyyə)",
  insufficient_evidence: "Müəyyən edilə bilmədi",
};
const STROKE: Record<FindingStatus, string> = {
  verified: "border-solid",
  inferred: "border-dashed",
  insufficient_evidence: "border-dotted",
};

/* ------------------------------------------------------------------ header */

function ReportButtons({ answer }: { answer: Answer }) {
  const { t } = useT();
  const report = useCreateReport();
  const [err, setErr] = useState<string | null>(null);
  const download = (format: "pdf" | "xlsx") => {
    if (!answer.answer_id) return;
    setErr(null);
    report.mutate(
      { kind: "investigation", answer_id: answer.answer_id, format },
      {
        onSuccess: ({ blob, filename }) => saveBlob(blob, filename ?? `investigation.${format}`),
        onError: (e) => setErr(e instanceof Error ? e.message : "Report failed"),
      },
    );
  };
  return (
    <div className="flex items-center gap-2">
      {err && <span className="text-meta text-sev-high-fg">{err}</span>}
      <Button variant="secondary" size="sm" onClick={() => download("pdf")} disabled={!answer.answer_id || report.isPending}>{t("ans.pdf")}</Button>
      <Button variant="secondary" size="sm" onClick={() => download("xlsx")} disabled={!answer.answer_id || report.isPending}>Excel</Button>
    </div>
  );
}

/* ------------------------------------------------------------------ timeline */

function timelineSpec(events: TimelineEvent[]): ChartSpec | null {
  if (!events.length) return null;
  const data = events.map((e) => {
    const start = e.ts;
    const end = e.end_ts && e.end_ts > e.ts ? e.end_ts : new Date(new Date(e.ts + "Z").getTime() + 45 * 60_000).toISOString().slice(0, 19);
    return {
      lane: (e.entity_id ?? e.kind).replace(/^[A-Za-z]+:/, ""),
      start,
      end,
      label: e.label,
      severity: e.severity ?? undefined,
      status: e.status,
    };
  });
  return {
    type: "gantt",
    title: "Event timeline",
    x: "lane",
    y: ["start", "end"],
    data,
    evidence_ids: Array.from(new Set(events.flatMap((e) => e.evidence_ids))).slice(0, 12),
    annotations: [],
    point_evidence: Object.fromEntries(events.map((e, i) => [String(i), e.evidence_ids])),
  } as unknown as ChartSpec;
}

function TimelineList({ events }: { events: TimelineEvent[] }) {
  return (
    <ol className="divide-y divide-line-subtle">
      {events.map((e) => (
        <li key={e.id} className="flex flex-wrap items-baseline gap-x-3 gap-y-1 px-3 py-1.5 text-dense">
          <span className="w-36 shrink-0 font-mono text-locator text-secondary tnum">{formatTs(e.ts)}</span>
          <EvidenceGlyph status={e.status} label={e.status} />
          {e.severity && <SeverityBadge severity={e.severity} />}
          <span className="min-w-0 flex-1 text-primary">{e.label}</span>
          <span className="text-meta text-muted">{e.kind.replace(/_/g, " ")}</span>
          <CitationList ids={e.evidence_ids} />
        </li>
      ))}
    </ol>
  );
}

/* ------------------------------------------------------------------ findings */

function FindingLine({ f }: { f: Finding }) {
  return (
    <li className={cn("border-l-2 py-1.5 pl-3", STROKE[f.status], f.status === "verified" ? "border-ev-verified-glyph" : f.status === "inferred" ? "border-ev-inferred-glyph" : "border-ev-insufficient-glyph")}>
      <div className="flex flex-wrap items-center gap-2">
        <EvidenceStatusBadge status={f.status} compact />
        {f.basis && <CauseBasisBadge basis={f.basis} />}
      </div>
      <p className="mt-1 text-body text-primary">{f.claim}</p>
      {f.notes && <p className="text-meta text-muted">{f.notes}</p>}
      <CitationList ids={f.evidence_ids} className="mt-1" />
    </li>
  );
}

function FindingsByStatus({ findings }: { findings: Finding[] }) {
  const tx = useTx();
  if (!findings.length) return <EmptyState title={tx("No findings", "Nəticə yoxdur")}>{tx("No statement-level findings for this question.", "Bu sual üçün iddia səviyyəsində nəticə yoxdur.")}</EmptyState>;
  return (
    <div className="space-y-4">
      {STATUS_ORDER.map((s) => {
        const items = findings.filter((f) => f.status === s);
        if (!items.length) return null;
        return (
          <section key={s} aria-label={tx(STATUS_TITLE[s], STATUS_TITLE_AZ[s])}>
            <h4 className="mb-1 flex items-center gap-2 text-label text-secondary">
              <EvidenceGlyph status={s} /> {tx(STATUS_TITLE[s], STATUS_TITLE_AZ[s])} <span className="tnum text-muted">({items.length})</span>
            </h4>
            <ul className="space-y-1">{items.map((f, i) => <FindingLine key={f.id ?? `${s}-${i}`} f={f} />)}</ul>
          </section>
        );
      })}
    </div>
  );
}

/* ------------------------------------------------------------------ impact chain */

const STAGE_LABEL: Record<string, string> = {
  equipment: "machines affected", line: "production lines", production: "production", production_run: "production runs",
  product: "products", inventory: "stock positions", order: "customer orders", sales_order: "customer orders",
  customer: "customers", financial: "money", cost: "cost", revenue: "revenue at risk",
};

function ImpactNode({ s }: { s: ImpactStep }) {
  return (
    <li
      className={cn(
        "min-w-[9.5rem] max-w-[14rem] border-2 bg-surface px-2 py-1.5",
        STROKE[s.status],
        s.realized ? "border-ev-verified-glyph" : "border-ev-inferred-glyph",
      )}
    >
      <p className="text-meta text-muted">{STAGE_LABEL[s.stage] ?? s.stage.replace(/_/g, " ")}</p>
      <p className="type-readout text-readout text-primary tnum">
        {s.missing_inputs.length && s.quantity == null ? "?" : s.unit === "entities" ? formatNumber(s.quantity ?? null) : formatNumber(s.quantity ?? null, { unit: s.unit ?? undefined })}
      </p>
      {s.entity_id && <p className="truncate font-mono text-locator text-secondary" title={s.entity_id}>{s.entity_id.replace(/^[A-Za-z]+:/, "")}</p>}
      {s.missing_inputs.length > 0 && <p className="text-meta text-sev-medium-fg">Missing: {s.missing_inputs.join(", ")}</p>}
      <CitationList ids={s.evidence_ids} className="mt-1" />
    </li>
  );
}

function ImpactRow({ title, items, note }: { title: string; items: ImpactStep[]; note: string }) {
  if (!items.length) return null;
  return (
    <section className="mb-3">
      <h4 className="text-label text-secondary">{title}</h4>
      <p className="mb-1 text-meta text-muted">{note}</p>
      <ol className="flex flex-wrap items-stretch gap-2" aria-label={title}>
        {items.map((s, i) => (
          <div key={s.id} className="flex items-center gap-2">
            {i > 0 && <span aria-hidden className={cn("w-4 border-t-2", s.realized ? "border-ev-verified-glyph" : "border-ev-inferred-glyph", STROKE[s.status])} />}
            <ImpactNode s={s} />
          </div>
        ))}
      </ol>
    </section>
  );
}

function ImpactChain({ steps }: { steps: ImpactStep[] }) {
  const tx = useTx();
  if (!steps.length) return <EmptyState title={tx("No impact chain", "Təsir zənciri yoxdur")}>{tx("This question did not need a business-impact analysis.", "Bu sual biznes təsiri təhlili tələb etmədi.")}</EmptyState>;
  return (
    <div>
      <ImpactRow title={tx("Real impact", "Faktiki təsir")} items={steps.filter((s) => s.realized)} note={tx("Losses that already happened (solid = confirmed by records).", "Artıq baş vermiş itkilər (bütöv xətt = qeydlərlə təsdiqlənib).")} />
      <ImpactRow title={tx("Possible exposure", "Mümkün risk")} items={steps.filter((s) => !s.realized)} note={tx("Values at risk; never added to real losses (dashed = inferred).", "Risk altındakı dəyərlər; faktiki itkilərə əlavə edilmir (qırıq xətt = ehtimal).")} />
    </div>
  );
}

/* ------------------------------------------------------------------ run log */

function RunLog({ trace, verification, usage }: { trace: TraceStep[]; verification: Record<string, unknown>; usage: Record<string, unknown> }) {
  const v = verification as Record<string, number | unknown[]>;
  const tools = trace.filter((t) => t.kind === "tool_call" || t.kind === "tool_result").length;
  const elapsed = typeof usage.elapsed_ms === "number" ? usage.elapsed_ms : null;
  return (
    <details className="border-t border-line bg-sunken">
      <summary className="cursor-pointer px-4 py-2 text-meta text-secondary">
        Run log · {trace.length} steps · {tools} tool events · {formatDuration(elapsed)} · claims supported{" "}
        <span className="tnum">{String(v.supported ?? "–")}/{String(v.claims_total ?? "–")}</span> · numbers matched{" "}
        <span className="tnum">{String(v.numbers_matched ?? "–")}/{String(v.numbers_checked ?? "–")}</span>
        {Array.isArray(v.contradictions) && v.contradictions.length > 0 && <> · <span className="text-sev-high-fg">{v.contradictions.length} contradiction(s)</span></>}
        {typeof usage.cost_usd === "number" && <> · est. cost ${usage.cost_usd.toFixed(4)}</>}
      </summary>
      <ol className="max-h-80 overflow-auto px-4 pb-3">
        {trace.map((t) => (
          <li key={t.step} className="grid grid-cols-[3rem_7rem_12rem_1fr_5rem] gap-2 border-b border-line-subtle py-1 text-dense">
            <span className="tnum text-muted">{t.step}</span>
            <span className="text-secondary">{t.kind.replace(/_/g, " ")}</span>
            <span className="truncate font-mono text-locator">{t.name}</span>
            <span className="truncate text-secondary" title={t.output_summary ?? ""}>{t.output_summary ?? ""}</span>
            <span className="text-right tnum text-muted">{t.elapsed_ms != null ? formatDuration(t.elapsed_ms) : ""}</span>
          </li>
        ))}
      </ol>
    </details>
  );
}

/* ------------------------------------------------------------------ board */

type TabId = "timeline" | "impact" | "proof" | "charts" | "log";


type SourceItem = { key: string; ref: EvidenceRef; title: string; where: string };

function collectSources(answer: Answer, tx: (en: string, az: string) => string): SourceItem[] {
  const seen = new Set<string>();
  const items: SourceItem[] = [];
  for (const ref of answer.evidence ?? []) {
    const loc = ref.locators?.[0];
    const file = loc?.source_file ?? undefined;
    if (!file) continue;
    const isDoc = ref.kind === "document" || loc?.page != null;
    const where = isDoc
      ? `${tx("page", "səhifə")} ${loc?.page ?? "–"}${loc?.section ? ` · ${loc.section.split(">").pop()?.trim()}` : ""}`
      : `${loc?.sheet && loc.sheet !== "-" ? `${loc.sheet} · ` : ""}${tx("row", "sətir")} ${loc?.row ?? "–"}${ref.locators.length > 1 ? ` +${ref.locators.length - 1}` : ""}`;
    const key = `${file}|${where}`;
    if (seen.has(key)) continue;
    seen.add(key);
    items.push({ key, ref, title: file, where });
    if (items.length >= 6) break;
  }
  return items;
}

/** The single AI analysis card: understood question → result with citations → references → details. */
const INTENT_LABEL: Record<string, [string, string]> = {
  kpi_query: ["metric", "göstərici"], comparison: ["comparison", "müqayisə"], root_cause: ["root cause", "kök səbəb"],
  impact: ["impact", "təsir"], timeline: ["timeline", "zaman xətti"], lookup: ["records", "qeydlər"],
  document_question: ["documents", "sənədlər"], relationship: ["relations", "əlaqələr"], anomaly: ["anomaly", "anomaliya"],
  data_quality: ["data quality", "data keyfiyyəti"], data_gap: ["missing data", "çatışmayan data"],
  out_of_scope: ["out of scope", "əhatədən kənar"], unsupported: ["not supported", "dəstəklənmir"], clarify: ["clarification", "dəqiqləşdirmə"],
};

function AnalysisCard({ answer, detailsOpen, onToggleDetails }: {
  answer: Answer; detailsOpen: boolean; onToggleDetails: () => void;
}) {
  const { t } = useT();
  const tx = useTx();
  const ev = useEvidence();
  const v = (answer.verification ?? {}) as Record<string, number>;
  const usage = (answer.usage ?? {}) as Record<string, unknown>;
  const recs = (answer.recommendations ?? []) as { text?: string; evidence_ids?: string[] }[];
  const sources = collectSources(answer, tx);
  const chips = [
    answer.intent ? { k: "intent", label: tx(INTENT_LABEL[answer.intent]?.[0] ?? answer.intent.replace(/_/g, " "), INTENT_LABEL[answer.intent]?.[1] ?? answer.intent.replace(/_/g, " ")) } : null,
    answer.methodology?.[0]?.period?.label
      ? { k: "time", label: answer.methodology[0].period.label }
      : answer.time_window?.start ? { k: "time", label: `${formatTs(answer.time_window.start).slice(0, 12)} – ${formatTs(answer.time_window.end ?? null).slice(0, 12)}` } : null,
    ...(answer.entities ?? []).slice(0, 4).map((e) => ({ k: e, label: e.replace(/^[A-Za-z]+:/, "") })),
  ].filter(Boolean) as { k: string; label: string }[];
  return (
    <section className="nx-ai-card nx-anim mx-4 mt-5 md:mx-6" aria-label={tx("AI analysis", "Süni intellekt əsaslı təhlil")}>
      <div className="rounded-[18px] bg-surface p-6 md:p-7">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="flex items-center gap-2 text-label font-semibold text-primary">
            <LogoMark size={28} />
            {tx("AI analysis", "Süni intellekt əsaslı təhlil")}
            <span className={cn("nx-tone-chip", answer.mode === "llm" ? "nx-tone-good" : "nx-tone-neutral")}>
              {answer.mode === "llm" ? "AI" : tx("rule-based", "qayda əsaslı")}
            </span>
          </p>
          <ReportButtons answer={answer} />
        </div>

        <h3 className="mt-5 text-title-section text-primary">{tx("Question", "Sual")}:</h3>
        <p className="mt-1 text-body-long text-primary">{answer.question}</p>
{answer.filters?.length ? (
          <div className="mt-2 flex flex-wrap items-start gap-1.5">
            {answer.intent && <span className="rounded-md bg-[var(--nx-teal)] px-2 py-0.5 text-meta font-semibold text-white">{chips[0]?.label}</span>}
            <div className="min-w-0 flex-1"><FilterBar answer={answer} /></div>
          </div>
        ) : chips.length > 0 && (
          <div className="mt-2 flex flex-wrap gap-1.5">
            {chips.map((c, i) => (
              <span key={c.k} className={cn("rounded-md px-2 py-0.5 text-meta font-semibold text-white", i % 3 === 0 ? "bg-[var(--nx-teal)]" : i % 3 === 1 ? "bg-[#6366F1]" : "bg-[#F97316]")}>{c.label}</span>
            ))}
          </div>
        )}

        <MethodologyPanel items={answer.methodology ?? []} />

        <div className="nx-result-box mt-5 rounded-2xl p-5">
          <h3 className="text-title-section text-primary">{tx("Result", "Nəticə")}:</h3>
          {answer.abstained && answer.intent !== "data_gap" ? (
            <p className="mt-2 text-body-long text-primary">{t("ans.abstain")}</p>
          ) : (
            <div className="mt-4">
              <ResultSummary markdown={answer.answer_markdown ?? ""} />
            </div>
          )}
          {v.claims_total != null && (
          <p className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-meta text-secondary">
            <span className="inline-flex items-center gap-1.5"><Icon name="checkCircle" size={14} className="text-[#16A34A]" /> {t("ans.checked", { a: v.supported ?? "–", b: v.claims_total ?? "–" })}</span>
            <span className="inline-flex items-center gap-1.5"><Icon name="checkCircle" size={14} className="text-[#16A34A]" /> {t("ans.numbers", { a: v.numbers_matched ?? "–", b: v.numbers_checked ?? "–" })}</span>
            {typeof usage.elapsed_ms === "number" && <span>{formatDuration(usage.elapsed_ms)}</span>}
          </p>
          )}
        </div>

        <ConflictsBlock answer={answer} />
        <PrimaryVisual answer={answer} />
        <GapsBlock answer={answer} />
        <SecondaryVisuals answer={answer} />
        <InvestigationReplay answer={answer} />

        {recs.length > 0 && (
          <section className="mt-5 rounded-2xl bg-accent-subtle p-5">
            <h4 className="text-label font-semibold text-primary">{t("ans.actions")} <span className="font-normal text-secondary">{t("ans.actions.note")}</span></h4>
            <ul className="mt-2 space-y-1.5">
              {recs.map((r, i) => (
                <li key={i} className="text-[16px] leading-7 text-primary">→ {r.text}</li>
              ))}
            </ul>
          </section>
        )}
        {answer.uncertainty?.length > 0 && (
          <details className="mt-3 rounded-xl bg-sunken px-4 py-2.5">
            <summary className="cursor-pointer text-[14px] font-semibold text-secondary">{t("ans.unknown")} ({answer.uncertainty.length})</summary>
            <ul className="mt-2 list-disc pl-5 text-[14px] text-secondary">{answer.uncertainty.map((u, i) => <li key={i}>{u}</li>)}</ul>
          </details>
        )}

        {sources.length > 0 && (
          <>
            <h3 className="mt-7 flex items-center gap-2 text-title-section text-primary">{tx("References", "İstinadlar")} <span className="rounded-full bg-sunken px-2.5 py-0.5 text-[13px] font-semibold text-secondary">{sources.length}</span></h3>
            <ul className="mt-3 grid grid-cols-1 gap-2.5 md:grid-cols-2">
              {sources.map((it) => {
                const kind = /\.pdf$|\.md$|\.txt$|\.docx$/i.test(it.title) ? "doc" : /\.xlsx?$/i.test(it.title) ? "sheet" : "data";
                const tone = kind === "doc" ? "bg-[#FEE2E2] text-[#B91C1C]" : kind === "sheet" ? "bg-[#DCFCE7] text-[#15803D]" : "bg-[#E0E7FF] text-[#4338CA]";
                const label = kind === "doc" ? "PDF" : kind === "sheet" ? "XLS" : "JSON";
                return (
                  <li key={it.key} className="group relative">
                    <button
                      type="button"
                      onClick={() => ev.openRef(it.ref, answer.evidence, answer.answer_id ?? null)}
                      className="flex w-full items-center gap-3 rounded-2xl border border-line-subtle bg-surface p-3.5 text-left transition-all hover:-translate-y-0.5 hover:border-[var(--nx-accent-fill)] hover:shadow-[0_8px_22px_rgba(37,99,235,0.12)]"
                    >
                      <span className={cn("flex size-11 shrink-0 items-center justify-center rounded-xl text-[11px] font-bold tracking-wide", tone)}>{label}</span>
                      <span className="min-w-0 flex-1">
                        <span className="block truncate text-[15px] font-semibold text-primary" title={it.title}>{it.title}</span>
                        <span className="block truncate text-[13px] text-secondary">{it.where}</span>
                      </span>
                      <span className="shrink-0 pr-1 text-[14px] font-semibold text-accent-fg">{tx("Open", "Aç")} →</span>
                    </button>
                    <button
                      type="button"
                      title={tx("Copy reference", "İstinadı kopyala")}
                      onClick={() => void navigator.clipboard?.writeText(`${it.title} — ${it.where} (${it.ref.id})`)}
                      className="absolute -right-2 -top-2 hidden size-7 items-center justify-center rounded-full border border-line-subtle bg-surface text-[12px] shadow-sm group-hover:inline-flex"
                    >
                      <Icon name="link" size={13} />
                    </button>
                  </li>
                );
              })}
            </ul>
          </>
        )}

        <button type="button" onClick={onToggleDetails} className="mt-6 w-full rounded-xl border border-line py-3 text-label font-semibold text-accent-fg hover:bg-accent-subtle">
          {detailsOpen ? tx("Hide details", "Təfərrüatları gizlət") : tx("More detailed explanation", "Daha ətraflı izah")} {detailsOpen ? "↑" : "→"}
        </button>
      </div>
    </section>
  );
}

function Notice() {
  const tx = useTx();
  const [open, setOpen] = useState(true);
  if (!open) return null;
  return (
    <div role="note" className="nx-anim mx-4 mt-4 flex items-start gap-3 rounded-xl bg-[#FEF3C7] px-4 py-3 text-[#78350F] md:mx-6">
      <Icon name="info" size={18} className="mt-0.5 shrink-0" />
      <p className="flex-1 text-meta">
        <strong className="block uppercase tracking-wide">{tx("Important", "Vacib qeyd")}</strong>
        {tx(
          "Answers are calculated from the loaded data (here: synthetic demo data). Recommendations are advisory; the system never changes equipment or business systems.",
          "Cavablar yüklənmiş datadan hesablanır (burada: sintetik demo data). Tövsiyələr məsləhət xarakterlidir; sistem avadanlığı və ya biznes sistemlərini dəyişmir.",
        )}
      </p>
      <button type="button" aria-label="Close" onClick={() => setOpen(false)} className="rounded-full p-1 hover:bg-black/5"><Icon name="close" size={14} /></button>
    </div>
  );
}

export function CaseBoard({ answer }: { answer: Answer }) {
  const { t } = useT();
  const tx = useTx();
  const tlSpec = useMemo(() => timelineSpec(answer.timeline ?? []), [answer.timeline]);
  const [details, setDetails] = useState(false);
  const firstTab: TabId = answer.timeline?.length ? "timeline" : answer.impact_chain?.length ? "impact" : "proof";
  const [tab, setTab] = useState<TabId>(firstTab);
  const items: { id: TabId; label: string; count?: number; disabled?: boolean }[] = [
    { id: "timeline", label: t("ans.tab.timeline"), count: answer.timeline?.length || undefined, disabled: !answer.timeline?.length },
    { id: "impact", label: t("ans.tab.impact"), disabled: !answer.impact_chain?.length },
    { id: "proof", label: t("ans.tab.proof"), count: answer.findings.length || undefined },
    { id: "charts", label: t("ans.tab.charts"), count: answer.charts?.length || undefined, disabled: !answer.charts?.length },
    { id: "log", label: t("ans.tab.log") },
  ];
  return (
    <EvidenceScope refs={answer.evidence} answerId={answer.answer_id ?? null}>
      <article aria-label="Investigation" className="flex min-h-0 flex-col pb-4">
        <Notice />
        <AnalysisCard answer={answer} detailsOpen={details} onToggleDetails={() => setDetails((d) => !d)} />
        {details && (
          <>
            <div className="mx-4 mt-6 md:mx-6">
              <Tabs<TabId> label="Answer sections" value={tab} onChange={setTab} items={items} />
            </div>
            {tab === "timeline" && tlSpec && (
              <Pane title={t("ans.tab.timeline")} meta={tx("Events in time order. Solid = confirmed by records, dashed = inferred (e.g. a sensor trend before a failure).", "Hadisələr zaman ardıcıllığı ilə. Bütöv = qeydlərlə təsdiqlənib, qırıq = ehtimal (məs. nasazlıqdan əvvəl sensor meyli).")}>
                <ChartFrame spec={tlSpec} height={Math.min(360, 80 + 30 * new Set(tlSpec.data.map((d) => d.lane)).size)} group="case" bare />
                <div className="mt-3 border-t border-line-subtle pt-2">
                  <TimelineList events={answer.timeline} />
                </div>
              </Pane>
            )}
            {tab === "impact" && (
              <Pane title={t("ans.tab.impact")} meta={tx("From the machine to production, stock, orders and customers. Real losses and possible exposure are kept separate so nothing is counted twice.", "Avadanlıqdan istehsala, anbara, sifarişlərə və müştərilərə qədər. Faktiki itki və mümkün risk ayrı saxlanılır ki, heç nə iki dəfə sayılmasın.")}>
                <ImpactChain steps={answer.impact_chain ?? []} />
              </Pane>
            )}
            {tab === "proof" && (
              <Pane title={tx("Proof for each statement", "Hər iddianın sübutu")} meta={tx("Verified = directly supported by records. Inferred = a pattern, timing or hypothesis — not a proven cause.", "Təsdiqlənib = birbaşa qeydlərlə dəstəklənir. Ehtimal = meyl, zaman ardıcıllığı və ya fərziyyə — sübut olunmuş səbəb deyil.")}>
                <FindingsByStatus findings={answer.findings} />
              </Pane>
            )}
            {tab === "charts" && (
              <PaneGrid className="grid-cols-1 lg:grid-cols-2">
                {answer.charts.map((c, i) => (
                  <Pane key={i} flush>
                    <ChartFrame spec={c} group="case" />
                  </Pane>
                ))}
              </PaneGrid>
            )}
            {tab === "log" && (
              <div className="nx-card nx-pane overflow-hidden">
                <RunLog trace={answer.trace ?? []} verification={answer.verification ?? {}} usage={answer.usage ?? {}} />
              </div>
            )}
          </>
        )}
      </article>
    </EvidenceScope>
  );
}
