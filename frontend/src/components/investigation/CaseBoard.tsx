"use client";


import { useMemo, useState } from "react";
import { Tabs } from "@/components/ui/Tabs";
import { useT, useTx } from "@/lib/i18n";
import type { Answer, ChartSpec, Finding, FindingStatus, ImpactStep, TimelineEvent, TraceStep } from "@/lib/api/types";
import { EvidenceScope } from "@/components/evidence/EvidenceContext";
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
import { Markdown } from "./Markdown";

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

function CaseHeader({ answer }: { answer: Answer }) {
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
    <header className="nx-anim flex flex-wrap items-end justify-between gap-3 px-4 pt-6 md:px-6">
      <div className="min-w-0">
        <p className="text-label text-muted">{t("ans.question")}</p>
        <h2 className="text-title-page text-primary">{answer.question}</h2>
        {answer.time_window?.start && (
          <p className="mt-1 text-meta text-secondary tnum">
            {t("ans.period")}: {formatTs(answer.time_window.start)} – {formatTs(answer.time_window.end ?? null)} · {t("ans.version")} {answer.warehouse_version ?? "–"}
          </p>
        )}
      </div>
      <div className="flex items-center gap-2">
        {err && <span className="text-meta text-sev-high-fg">{err}</span>}
        <Button variant="secondary" onClick={() => download("pdf")} disabled={!answer.answer_id || report.isPending}>
          {t("ans.pdf")}
        </Button>
        <Button variant="secondary" onClick={() => download("xlsx")} disabled={!answer.answer_id || report.isPending}>
          Excel
        </Button>
      </div>
    </header>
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

type TabId = "answer" | "timeline" | "impact" | "proof" | "charts" | "log";

function splitHeadline(md: string): { headline: string | null; body: string } {
  const lines = md.split("\n");
  const i = lines.findIndex((l) => l.trim());
  if (i >= 0 && /^\*\*.+\*\*/.test(lines[i]!.trim())) return { headline: lines[i]!.trim(), body: lines.slice(i + 1).join("\n") };
  return { headline: null, body: md };
}

function SummaryCard({ answer, headline }: { answer: Answer; headline: string | null }) {
  const { t } = useT();
  const v = (answer.verification ?? {}) as Record<string, number>;
  const usage = (answer.usage ?? {}) as Record<string, unknown>;
  return (
    <section className="nx-card nx-pane nx-anim nx-tone-bar nx-tone-good p-6 pl-7" aria-label="Short answer">
      <span className="nx-tone-chip nx-tone-good">✓ {t("ans.short")}</span>
      {answer.abstained ? (
        <p className="mt-1 text-title-section text-primary">{t("ans.abstain")}</p>
      ) : headline ? (
        <Markdown text={headline} className="mt-1 text-title-section leading-8 text-primary" />
      ) : (
        <p className="mt-1 text-body-long text-primary">{t("ans.tab.answer")} ↓</p>
      )}
      <p className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-meta text-secondary">
        <span>✓ {t("ans.checked", { a: v.supported ?? "–", b: v.claims_total ?? "–" })}</span>
        <span>✓ {t("ans.numbers", { a: v.numbers_matched ?? "–", b: v.numbers_checked ?? "–" })}</span>
        <span>{answer.mode === "llm" ? t("ans.byAi") : t("ans.byRules")}</span>
        {typeof usage.elapsed_ms === "number" && <span>{formatDuration(usage.elapsed_ms)}</span>}
        {typeof usage.cost_usd === "number" && <span>AI cost ≈ ${usage.cost_usd.toFixed(3)}</span>}
      </p>
    </section>
  );
}

export function CaseBoard({ answer }: { answer: Answer }) {
  const { t } = useT();
  const tx = useTx();
  const tlSpec = useMemo(() => timelineSpec(answer.timeline ?? []), [answer.timeline]);
  const recs = (answer.recommendations ?? []) as { text?: string; evidence_ids?: string[]; basis?: string }[];
  const { headline, body } = useMemo(() => splitHeadline(answer.answer_markdown ?? ""), [answer.answer_markdown]);
  const [tab, setTab] = useState<TabId>("answer");
  const items: { id: TabId; label: string; count?: number; disabled?: boolean }[] = [
    { id: "answer", label: t("ans.tab.answer") },
    { id: "timeline", label: t("ans.tab.timeline"), count: answer.timeline?.length || undefined, disabled: !answer.timeline?.length },
    { id: "impact", label: t("ans.tab.impact"), disabled: !answer.impact_chain?.length },
    { id: "proof", label: t("ans.tab.proof"), count: answer.findings.length || undefined },
    { id: "charts", label: t("ans.tab.charts"), count: answer.charts?.length || undefined, disabled: !answer.charts?.length },
    { id: "log", label: t("ans.tab.log") },
  ];
  return (
    <EvidenceScope refs={answer.evidence} answerId={answer.answer_id ?? null}>
      <article aria-label="Investigation" className="flex min-h-0 flex-col pb-4">
        <CaseHeader answer={answer} />
        <SummaryCard answer={answer} headline={headline} />
        <div className="mx-4 mt-4 md:mx-6">
          <Tabs<TabId> label="Answer sections" value={tab} onChange={setTab} items={items} />
        </div>
        {tab === "answer" && (
          <Pane>
            <Markdown text={body} className="max-w-[80ch] text-body-long text-primary" />
            {recs.length > 0 && (
              <section className="mt-5 rounded-lg bg-accent-subtle p-4">
                <h3 className="text-label font-semibold text-primary">{t("ans.actions")} <span className="font-normal text-secondary">{t("ans.actions.note")}</span></h3>
                <ul className="mt-2 space-y-2">
                  {recs.map((r, i) => (
                    <li key={i} className="text-body text-primary">
                      → {r.text}
                      {r.evidence_ids && <CitationList ids={r.evidence_ids} className="mt-0.5" />}
                    </li>
                  ))}
                </ul>
              </section>
            )}
            {answer.uncertainty?.length > 0 && (
              <section className="mt-5">
                <h3 className="text-label font-semibold text-secondary">{t("ans.unknown")}</h3>
                <ul className="mt-1 list-disc pl-5 text-body text-secondary">
                  {answer.uncertainty.map((u, i) => <li key={i}>{u}</li>)}
                </ul>
              </section>
            )}
            <p className="mt-5 text-meta text-muted">{t("ans.chips")}</p>
          </Pane>
        )}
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
      </article>
    </EvidenceScope>
  );
}
