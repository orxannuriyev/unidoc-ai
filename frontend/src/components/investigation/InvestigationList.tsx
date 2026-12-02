"use client";

import { Icon } from "@/components/ui/Icon";
import Link from "next/link";
import { useMemo, useState, type CSSProperties } from "react";
import { useAnswers } from "@/lib/api/hooks";
import { PageHeader } from "@/components/shell/PageHeader";
import { EmptyState, QueryState } from "@/components/ui/States";
import { formatTs } from "@/lib/format";
import { useT, useTx } from "@/lib/i18n";
import { cn } from "@/lib/cn";

const INTENT: Record<string, [string, string]> = {
  root_cause: ["Root cause", "Kök səbəb"],
  impact: ["Business impact", "Biznes təsiri"],
  kpi_query: ["KPI", "Göstərici"],
  lookup: ["List", "Siyahı"],
  timeline: ["Timeline", "Zaman xətti"],
  relationship: ["Connections", "Əlaqələr"],
  document_question: ["Documents", "Sənədlər"],
  anomaly: ["Anomalies", "Anomaliyalar"],
  comparison: ["Comparison", "Müqayisə"],
  data_quality: ["Data quality", "Data keyfiyyəti"],
  out_of_scope: ["Out of scope", "Mövzudan kənar"],
  unsupported: ["Not supported", "Dəstəklənmir"],
  clarify: ["Needs clarification", "Dəqiqləşdirmə"],
};

export function InvestigationList() {
  const { t } = useT();
  const tx = useTx();
  const q = useAnswers();
  const [filter, setFilter] = useState("");
  return (
    <div className="flex min-h-0 flex-col">
      <PageHeader
        title={t("page.investigations.title")}
        description={t("page.investigations.desc")}
        actions={
          <Link href="/" className="inline-flex h-11 items-center gap-2 rounded-xl bg-accent-fill px-5 text-[15px] font-semibold text-accent-on shadow-[0_6px_16px_rgba(37,99,235,0.3)] hover:bg-accent-hover">
            {tx("Ask a new question", "Yeni sual ver")} →
          </Link>
        }
      />
      <div className="mx-4 mt-4 md:mx-6">
        <input
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          placeholder={tx("Filter saved answers…", "Saxlanılan cavablarda axtar…")}
          aria-label={tx("Filter saved answers", "Saxlanılan cavablarda axtar")}
          className="h-12 w-full max-w-xl rounded-xl border border-line bg-surface px-4 text-[16px] text-primary placeholder:text-muted"
        />
      </div>
      <QueryState
        query={q}
        isEmpty={(d) => !d.answers.length}
        empty={
          <EmptyState title={tx("No saved answers yet", "Hələ saxlanılan cavab yoxdur")} action={<Link className="underline" href="/">{tx("Ask a question", "Sual ver")}</Link>}>
            {tx("Questions you ask appear here.", "Verdiyiniz suallar burada görünür.")}
          </EmptyState>
        }
      >
        {(d) => <Cards answers={d.answers} filter={filter} />}
      </QueryState>
    </div>
  );
}

function Cards({ answers, filter }: { answers: import("@/lib/api/endpoints").AnswerSummary[]; filter: string }) {
  const tx = useTx();
  const list = useMemo(() => {
    const f = filter.trim().toLowerCase();
    return f ? answers.filter((a) => (a.question ?? "").toLowerCase().includes(f)) : answers;
  }, [answers, filter]);
  if (!list.length) return <p className="mx-4 mt-6 text-body text-secondary md:mx-6">{tx("No matches.", "Uyğun cavab tapılmadı.")}</p>;
  return (
    <ul className="mx-4 mt-5 grid grid-cols-1 gap-3 md:mx-6 lg:grid-cols-2">
      {list.map((a, i) => {
        const intent = INTENT[a.intent ?? ""];
        const ok = !a.abstained && (a.claims_total ?? 0) > 0;
        return (
          <li key={a.answer_id} className="nx-anim" style={{ "--i": Math.min(i, 12) } as CSSProperties}>
            <Link href={`/investigations/${a.answer_id}`} className="nx-card nx-lift group flex h-full flex-col gap-3 p-5">
              <div className="flex items-start justify-between gap-3">
                <p className="text-[17px] font-semibold leading-6 text-primary group-hover:text-accent-fg">{a.question}</p>
                <span aria-hidden className="text-[18px] text-muted transition-transform group-hover:translate-x-1">→</span>
              </div>
              <div className="mt-auto flex flex-wrap items-center gap-2 text-meta">
                <span className="text-muted">{formatTs(a.saved_at ?? null)}</span>
                {intent && <span className="rounded-full bg-accent-subtle px-2.5 py-0.5 font-semibold text-accent-fg">{tx(intent[0], intent[1])}</span>}
                <span className={cn("rounded-full px-2.5 py-0.5 font-semibold", a.mode === "llm" ? "bg-[#EEF2FF] text-[#4F46E5]" : "bg-sunken text-secondary")}>
                  {a.mode === "llm" ? "AI" : tx("Rule-based", "Qayda əsaslı")}
                </span>
                {ok ? (
                  <span className="rounded-full bg-[#DCFCE7] px-2.5 py-0.5 font-semibold text-[#15803D]">
                    <Icon name="check" size={12} strokeWidth={2.2} className="mr-1 inline" />{a.claims_supported}/{a.claims_total} {tx("verified", "təsdiqlənib")}
                  </span>
                ) : (
                  <span className="rounded-full bg-[#FEF3C7] px-2.5 py-0.5 font-semibold text-[#B45309]">{tx("no answer", "cavab yoxdur")}</span>
                )}
                {(a.evidence_count ?? 0) > 0 && <span className="text-muted">{a.evidence_count} {tx("sources", "sübut")}</span>}
                {(a.freshness?.status === "affected" || a.freshness?.status === "check") && (
                  <span className="inline-flex items-center gap-1 rounded-full bg-[#FEF3C7] px-2.5 py-0.5 font-semibold text-[#B45309]"><Icon name="refresh" size={12} />{tx("data changed — re-check", "data dəyişib — yenidən yoxla")}</span>
                )}
              </div>
            </Link>
          </li>
        );
      })}
    </ul>
  );
}
