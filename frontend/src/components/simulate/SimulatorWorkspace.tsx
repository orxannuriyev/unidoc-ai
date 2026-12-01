"use client";

import { useT, useTx } from "@/lib/i18n";

import { useState } from "react";
import { useSimulate, useTableRows } from "@/lib/api/hooks";
import type { AnalyticsResult } from "@/lib/api/endpoints";
import { PageHeader } from "@/components/shell/PageHeader";
import { Button } from "@/components/ui/Button";
import { Field, Input, Select } from "@/components/ui/Field";
import { Pane } from "@/components/ui/Pane";
import { ErrorState, InlineLoading } from "@/components/ui/States";
import { Tag } from "@/components/ui/Badge";
import { ToolResultView } from "@/components/analytics/ToolResultView";

const KINDS = [
  { id: "baseline", label: "Baseline (history replayed)", az: "Baza (tarixçə təkrarlanır)", field: null },
  { id: "downtime", label: "Forced outage of the asset", az: "Avadanlığın məcburi dayanması", field: { key: "hours", label: "Outage hours", az: "Dayanma saatı" } },
  { id: "failure_recurrence", label: "Extra failures", az: "Əlavə nasazlıqlar", field: { key: "occurrences", label: "Extra failures", az: "Əlavə nasazlıq sayı" } },
  { id: "redundancy", label: "Add a backup / redundant asset", az: "Ehtiyat avadanlıq əlavə et", field: { key: "switchover_min", label: "Switch-over minutes", az: "Keçid müddəti (dəq)" } },
  { id: "mtbf_improvement", label: "Reliability improvement (MTBF %)", az: "Etibarlılığı artır (MTBF %)", field: { key: "improvement_pct", label: "MTBF change %", az: "MTBF dəyişikliyi %" } },
  { id: "pm_interval", label: "Change PM interval", az: "Profilaktik təmir intervalını dəyiş", field: { key: "pm_interval_change_pct", label: "PM interval change %", az: "İnterval dəyişikliyi %" } },
  { id: "line_rate", label: "Change line rate", az: "Xəttin sürətini dəyiş", field: { key: "rate_change_pct", label: "Rate change %", az: "Sürət dəyişikliyi %" } },
  { id: "demand", label: "Change demand", az: "Tələbatı dəyiş", field: { key: "demand_change_pct", label: "Demand change %", az: "Tələbat dəyişikliyi %" } },
] as const;

type Scenario = { name: string; kind: (typeof KINDS)[number]["id"]; value: string };

export function SimulatorWorkspace() {
  const { t, lang } = useT();
  const tx = useTx();
  const eq = useTableRows("equipment", { limit: 500 });
  const sim = useSimulate();
  const [equipment, setEquipment] = useState("");
  const [horizon, setHorizon] = useState("30");
  const [runs, setRuns] = useState("1000");
  const [scenarios, setScenarios] = useState<Scenario[]>([
    { name: "", kind: "baseline", value: "" },
    { name: "", kind: "redundancy", value: "" },
  ]);
  const rows = ((eq.data as { rows?: Record<string, unknown>[] } | undefined)?.rows ?? []) as { equipment_id: string; name?: string; criticality?: string }[];

  // the simulator needs a target asset; default to the first criticality-A asset in the registry
  const defaultTarget = (rows.find((r) => r.criticality === "A") ?? rows[0])?.equipment_id ?? "";
  const target = equipment || defaultTarget;
  const update = (i: number, patch: Partial<Scenario>) => setScenarios((s) => s.map((x, j) => (j === i ? { ...x, ...patch } : x)));
  const run = () => {
    const body = {
      equipment: target || undefined,
      horizon_days: Number(horizon) || 30,
      n_runs: Number(runs) || 1000,
      language: lang,
      scenarios: scenarios.map((s) => {
        const k = KINDS.find((x) => x.id === s.kind)!;
        const sc: Record<string, unknown> = { name: s.name || tx(k.label, k.az), kind: s.kind };
        if (k.field && s.value.trim() !== "") sc[k.field.key] = Number(s.value);
        return sc;
      }),
    };
    sim.mutate(body);
  };

  return (
    <div className="flex min-h-0 flex-col">
      <PageHeader
        title={t("page.simulate.title")}
        description={t("page.simulate.desc")}
        actions={<Tag>{tx("simulated", "simulyasiya")}</Tag>}
      />
      <Pane title={tx("Scenarios to compare", "Müqayisə olunacaq ssenarilər")}>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <Field label={tx("Machine", "Avadanlıq")} htmlFor="sim-eq" hint={tx("The machine the scenarios act on (its failure history and dependencies come from your data)", "Ssenarilərin aid olduğu avadanlıq (nasazlıq tarixçəsi və asılılıqları datanızdan götürülür)")}>
            {eq.isPending ? (
              <InlineLoading />
            ) : (
              <Select id="sim-eq" value={target} onChange={(e) => setEquipment(e.target.value)}>
                {rows.map((r) => (
                  <option key={r.equipment_id} value={r.equipment_id}>
                    {r.equipment_id} — {r.name}
                    {r.criticality ? ` (criticality ${r.criticality})` : ""}
                  </option>
                ))}
              </Select>
            )}
          </Field>
          <Field label={tx("Horizon (days)", "Müddət (gün)")} htmlFor="sim-h">
            <Input id="sim-h" type="number" min={1} max={365} value={horizon} onChange={(e) => setHorizon(e.target.value)} />
          </Field>
          <Field label={tx("Simulation runs", "Simulyasiya sayı")} htmlFor="sim-n" hint={tx("More runs = smoother estimate (fixed seed, reproducible)", "Daha çox təkrar = daha dəqiq təxmin (təkrarlana bilən)")}>
            <Input id="sim-n" type="number" min={100} max={20000} value={runs} onChange={(e) => setRuns(e.target.value)} />
          </Field>
        </div>
        <ol className="mt-4 space-y-2">
          {scenarios.map((s, i) => {
            const k = KINDS.find((x) => x.id === s.kind)!;
            return (
              <li key={i} className="grid grid-cols-1 items-end gap-2 border-l-2 border-line-strong pl-3 sm:grid-cols-[1fr_1.4fr_10rem_auto]">
                <Field label={`${tx("Scenario", "Ssenari")} ${i + 1}`} htmlFor={`sc-n-${i}`}>
                  <Input id={`sc-n-${i}`} value={s.name} placeholder={tx(k.label, k.az)} onChange={(e) => update(i, { name: e.target.value })} />
                </Field>
                <Field label={tx("What changes", "Nə dəyişir")} htmlFor={`sc-k-${i}`}>
                  <Select id={`sc-k-${i}`} value={s.kind} onChange={(e) => update(i, { kind: e.target.value as Scenario["kind"], value: "" })}>
                    {KINDS.map((x) => (
                      <option key={x.id} value={x.id}>{tx(x.label, x.az)}</option>
                    ))}
                  </Select>
                </Field>
                {k.field ? (
                  <Field label={tx(k.field.label, k.field.az)} htmlFor={`sc-v-${i}`}>
                    <Input id={`sc-v-${i}`} type="number" value={s.value} onChange={(e) => update(i, { value: e.target.value })} />
                  </Field>
                ) : (
                  <span />
                )}
                <Button variant="ghost" onClick={() => setScenarios((x) => x.filter((_, j) => j !== i))} disabled={scenarios.length <= 1}>
                  {tx("Remove", "Sil")}
                </Button>
              </li>
            );
          })}
        </ol>
        <div className="mt-3 flex flex-wrap gap-2">
          <Button onClick={() => setScenarios((x) => [...x, { name: "", kind: "downtime", value: "8" }])} disabled={scenarios.length >= 6}>
            {tx("Add scenario", "Ssenari əlavə et")}
          </Button>
          <Button variant="primary" onClick={run} loading={sim.isPending}>{tx("Run simulation", "Simulyasiyanı işə sal")}</Button>
        </div>
      </Pane>
      {sim.isError && <ErrorState error={sim.error} onRetry={run} />}
      {sim.data && <ToolResultView result={sim.data as AnalyticsResult} />}
    </div>
  );
}
