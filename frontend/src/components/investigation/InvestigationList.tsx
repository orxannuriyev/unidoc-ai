"use client";

import { useT, useTx } from "@/lib/i18n";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useAnswers } from "@/lib/api/hooks";
import type { AnswerSummary } from "@/lib/api/endpoints";
import { PageHeader } from "@/components/shell/PageHeader";
import { DataTable } from "@/components/ui/DataTable";
import { EmptyState, QueryState } from "@/components/ui/States";
import { ModeBadge, Tag } from "@/components/ui/Badge";
import { formatTs } from "@/lib/format";

export function InvestigationList() {
  const tx = useTx();
  const { t } = useT();
  const q = useAnswers();
  const router = useRouter();
  return (
    <div className="flex min-h-0 flex-col">
      <PageHeader
        title={t("page.investigations.title")}
        description={t("page.investigations.desc")}
        actions={<Link className="text-accent-fg underline" href="/copilot">{tx("Ask a new question", "Yeni sual ver")}</Link>}
      />
      <QueryState
        query={q}
        isEmpty={(d) => !d.answers.length}
        empty={<EmptyState title={tx("No saved answers yet", "Hələ saxlanılan cavab yoxdur")} action={<Link className="underline" href="/copilot">{tx("Ask AI", "AI-dan soruş")}</Link>}>{tx("Questions you ask appear here.", "Verdiyiniz suallar burada görünür.")}</EmptyState>}
      >
        {(d) => (
          <DataTable<AnswerSummary>
            caption="Saved investigations"
            hideCaption
            rows={d.answers}
            rowKey={(r) => r.answer_id}
            onRowClick={(r) => router.push(`/investigations/${r.answer_id}`)}
            columns={[
              { key: "saved_at", header: tx("Saved", "Tarix"), cell: (r) => formatTs(r.saved_at ?? null), width: "11rem" },
              { key: "question", header: tx("Question", "Sual"), cell: (r) => <span className="text-primary">{r.question}</span> },
              { key: "intent", header: tx("Intent", "Növ"), cell: (r) => (r.intent ?? "").replace(/_/g, " ") },
              { key: "mode", header: tx("Engine", "Mühərrik"), cell: (r) => <ModeBadge mode={r.mode} /> },
              {
                key: "claims",
                header: tx("Claims verified", "Təsdiqlənən iddialar"),
                numeric: true,
                cell: (r) => (r.abstained ? <Tag>{tx("not enough evidence", "sübut kifayət deyil")}</Tag> : `${r.claims_supported ?? "–"}/${r.claims_total ?? "–"}`),
              },
              { key: "evidence_count", header: tx("Evidence", "Sübut"), numeric: true },
              { key: "warehouse_version", header: tx("Data version", "Data versiyası"), mono: true },
            ]}
          />
        )}
      </QueryState>
    </div>
  );
}
