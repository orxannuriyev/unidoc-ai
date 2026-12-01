"use client";
import { useMemo } from "react";
import { useOverview } from "@/lib/api/hooks";

export interface Topic {
  label: string;
  question: string;
}

type Ov = {
  kpis?: Record<string, { value?: number | null }>;
  lines?: { line_id: string; kpis?: { oee?: { value?: number | null } } }[];
  critical_events?: { items?: { equipment_id?: string; equipment_name?: string; ts?: string; duration_min?: number }[] };
  top_downtime_assets?: { items?: unknown[] };
  late_orders?: { count?: number; items?: unknown[] };
};

/**
 * Suggested topics: each one is shown ONLY when the loaded data contains what it asks about, and each phrasing
 * was checked to produce a verified answer from the investigation engine. No canned answers — just questions.
 */
export function useTopics(lang: "en" | "az"): Topic[] {
  const ov = useOverview({});
  return useMemo(() => {
    const d = ov.data as Ov | undefined;
    if (!d) return [];
    const az = lang === "az";
    const has = (k: string) => typeof d.kpis?.[k]?.value === "number";
    const out: Topic[] = [];
    const events = d.critical_events?.items ?? [];
    if (events.length) {
      out.push({ label: az ? "Dünən nə baş verdi?" : "What happened yesterday?", question: az ? "Dünən istehsal niyə dayandı?" : "Why did production stop yesterday?" });
      const ev = events.slice().sort((a, b) => Number(b.duration_min ?? 0) - Number(a.duration_min ?? 0))[0]!;
      const m = String(ev.equipment_name ?? ev.equipment_id ?? "");
      const day = String(ev.ts ?? "").slice(0, 10);
      if (m && day) out.push({ label: az ? `${m} dayanması` : `${m} stop`, question: az ? `${m} ${day} tarixində niyə dayandı və biznesə təsiri nə oldu?` : `Why did ${m} stop on ${day} and what was the business impact?` });
    }
    const worst = (d.lines ?? []).filter((l) => typeof l.kpis?.oee?.value === "number").sort((a, b) => a.kpis!.oee!.value! - b.kpis!.oee!.value!)[0];
    if (worst) out.push({ label: az ? `${worst.line_id} itkiləri` : `${worst.line_id} losses`, question: az ? `${worst.line_id} xəttində bu dövrdə OEE itkilərinə nə səbəb oldu?` : `What drove the OEE losses of ${worst.line_id} in this period?` });
    if ((d.top_downtime_assets?.items ?? []).length) out.push({ label: az ? "Ən çox dayanan avadanlıqlar" : "Most stopped machines", question: az ? "Son 30 gündə hansı avadanlıqlar ən çox dayanıb?" : "Which machines had the most downtime in the last 30 days?" });
    if (has("oee")) out.push({ label: az ? "Ötən ayın OEE-si" : "Last month's OEE", question: az ? "Ötən ay xətlər üzrə OEE nə qədər olub?" : "What was the OEE per line last month?" });
    if (has("defect_rate")) out.push({ label: az ? "Qüsur səviyyəsi" : "Defect rate", question: az ? "Son 30 gündə xətlər üzrə qüsur səviyyəsi nə qədər olub?" : "What was the defect rate per line in the last 30 days?" });
    if ((d.late_orders?.count ?? d.late_orders?.items?.length ?? 0) > 0) out.push({ label: az ? "Gecikən sifarişlər" : "Late orders", question: az ? "Son 30 gündə hansı müştəri sifarişləri gecikib?" : "Which customer orders were late in the last 30 days?" });
    if (has("mttr")) out.push({ label: az ? "Təmir işləri" : "Maintenance work", question: az ? "Son həftədə hansı təmir işləri aparılıb?" : "What maintenance work was done in the last week?" });
    return out;
  }, [ov.data, lang]);
}
