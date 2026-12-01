"use client";

import { useT, useTx } from "@/lib/i18n";

import { useState } from "react";
import { useAnswers, useCreateReport, useEvalResults } from "@/lib/api/hooks";
import { saveBlob } from "@/lib/api/client";
import { PageHeader } from "@/components/shell/PageHeader";
import { Pane, PaneGrid } from "@/components/ui/Pane";
import { Button } from "@/components/ui/Button";
import { Field, Select } from "@/components/ui/Field";
import { EmptyState, ErrorState, QueryState } from "@/components/ui/States";
import { formatTs } from "@/lib/format";

type Kind = "investigation" | "kpi" | "data_quality";

export function ReportingCenter() {
  const tx = useTx();
  const { t } = useT();
  const answers = useAnswers();
  const report = useCreateReport();
  const evals = useEvalResults();
  const [kind, setKind] = useState<Kind>("kpi");
  const [answerId, setAnswerId] = useState("");
  const [log, setLog] = useState<{ name: string; at: string }[]>([]);
  const make = (format: "pdf" | "xlsx") =>
    report.mutate(
      { kind, format, ...(kind === "investigation" ? { answer_id: answerId } : { params: {} }) },
      {
        onSuccess: ({ blob, filename }) => {
          const name = filename ?? `${kind}.${format}`;
          saveBlob(blob, name);
          setLog((l) => [{ name, at: new Date().toISOString() }, ...l]);
        },
      },
    );
  return (
    <div className="flex min-h-0 flex-col">
      <PageHeader
        title={t("page.reports.title")}
        description={t("page.reports.desc")} />
      <PaneGrid className="grid-cols-1 xl:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
        <Pane title={tx("Create a report", "Hesabat yarat")}>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <Field label={tx("Report type", "Hesabat növü")} htmlFor="r-kind">
              <Select id="r-kind" value={kind} onChange={(e) => setKind(e.target.value as Kind)}>
                <option value="kpi">{tx("KPI summary", "KPI xülasəsi")}</option>
                <option value="data_quality">{tx("Data quality", "Data keyfiyyəti")}</option>
                <option value="investigation">{tx("Saved answer with proof", "Sübutu ilə saxlanılan cavab")}</option>
              </Select>
            </Field>
            {kind === "investigation" && (
              <Field label={tx("Saved answer", "Saxlanılan cavab")} htmlFor="r-ans">
                <Select id="r-ans" value={answerId} onChange={(e) => setAnswerId(e.target.value)}>
                  <option value="">{tx("Choose…", "Seçin…")}</option>
                  {(answers.data?.answers ?? []).map((a) => <option key={a.answer_id} value={a.answer_id}>{a.question}</option>)}
                </Select>
              </Field>
            )}
          </div>
          <div className="mt-3 flex gap-2">
            <Button variant="primary" onClick={() => make("pdf")} loading={report.isPending} disabled={kind === "investigation" && !answerId}>{tx("Download PDF", "PDF yüklə")}</Button>
            <Button onClick={() => make("xlsx")} loading={report.isPending} disabled={kind === "investigation" && !answerId}>{tx("Download Excel", "Excel yüklə")}</Button>
          </div>
          {report.isError && <ErrorState error={report.error} />}
          {log.length > 0 && (
            <ul className="mt-3 text-meta text-secondary">
              {log.map((l, i) => <li key={i}>{formatTs(l.at)} — {l.name}</li>)}
            </ul>
          )}
        </Pane>
        <Pane title={tx("Accuracy test results", "Dəqiqlik testinin nəticələri")} meta={tx("Measured accuracy of the system on test questions. Empty until a test has actually been run.", "Sistemin test sualları üzrə ölçülmüş dəqiqliyi. Test həqiqətən işlədilənə qədər boşdur.")}>
          <QueryState query={evals} isEmpty={(d) => !d.results.length} empty={<EmptyState title={tx("Test not run yet", "Test hələ işlədilməyib")}>{tx("Results appear here after the evaluation has been run.", "Qiymətləndirmə işlədildikdən sonra nəticələr burada görünəcək.")}</EmptyState>}>
            {(d) => (
              <ul className="space-y-2">
                {d.results.map((r) => (
                  <li key={r.name}>
                    <details>
                      <summary className="cursor-pointer text-dense">{r.name} <span className="text-meta text-muted">{formatTs(new Date(r.modified * 1000).toISOString())}</span></summary>
                      <pre className="mt-1 max-h-72 overflow-auto font-mono text-locator">{JSON.stringify(r.content ?? r.error, null, 2)}</pre>
                    </details>
                  </li>
                ))}
              </ul>
            )}
          </QueryState>
        </Pane>
      </PaneGrid>
    </div>
  );
}
