"use client";
import { useMemo } from "react";
import { useOverview } from "@/lib/api/hooks";

export interface Topic {
  label: string;
  question: string;
}

/** Topic chips derived from live data (biggest stop, weakest line, low stock…) — never canned answers. */
export function useTopics(lang: "en" | "az"): Topic[] {
  const ov = useOverview({});
  return useMemo(() => {
    const az = lang === "az";
    const out: Topic[] = [
      { label: az ? "Dünən nə baş verdi?" : "What happened yesterday?", question: az ? "Dünən istehsal niyə dayandı?" : "Why did production stop yesterday?" },
    ];
    const d = ov.data as Record<string, unknown> | undefined;
    if (d) {
      const ev = ((d.critical_events as { items?: Record<string, unknown>[] })?.items ?? [])
        .slice()
        .sort((a, b) => Number(b.duration_min ?? 0) - Number(a.duration_min ?? 0))[0];
      if (ev) {
        const m = String(ev.equipment_name ?? ev.equipment_id);
        const day = String(ev.ts ?? "").slice(0, 10);
        out.push({ label: az ? `${m} dayanması` : `${m} stop`, question: az ? `${m} ${day} tarixində niyə dayandı və biznesə təsiri nə oldu?` : `Why did ${m} stop on ${day} and what was the business impact?` });
      }
      const lines = ((d.lines as { line_id: string; name?: string; kpis?: { oee?: { value?: number | null } } }[]) ?? [])
        .filter((l) => typeof l.kpis?.oee?.value === "number")
        .sort((a, b) => a.kpis!.oee!.value! - b.kpis!.oee!.value!);
      if (lines[0]) {
        const l = lines[0];
        out.push({ label: az ? `${l.line_id} itkiləri` : `${l.line_id} losses`, question: az ? `${l.line_id} xəttində bu dövrdə OEE itkilərinə nə səbəb oldu?` : `What drove the OEE losses of ${l.line_id} in this period?` });
      }
      const inv = ((d.inventory_below_safety_stock as { items?: Record<string, unknown>[] })?.items ?? [])[0];
      if (inv) out.push({ label: az ? "Az ehtiyat" : "Low stock", question: az ? `${String(inv.product_id)} ehtiyatı az olduğuna görə hansı sifarişlər risk altındadır?` : `Which orders are at risk because ${String(inv.product_id)} is below safety stock?` });
    }
    out.push(
      { label: az ? "Gecikən sifarişlər" : "Late orders", question: az ? "Bu dövrdə hansı müştəri sifarişləri gecikib və niyə?" : "Which customer orders were late this period and why?" },
      { label: az ? "Ötən ayın OEE-si" : "Last month's OEE", question: az ? "Ötən ay xətlər üzrə OEE nə qədər olub?" : "What was the OEE per line last month?" },
      { label: az ? "Keyfiyyət problemləri" : "Quality problems", question: az ? "Bu ay hansı xəttdə qüsur səviyyəsi ən yüksək olub?" : "Which line had the highest defect rate this month?" },
      { label: az ? "Ən çox dayanan avadanlıq" : "Most stopped machines", question: az ? "Son 30 gündə ən çox dayanan avadanlıqlar hansılardır?" : "Which machines had the most downtime in the last 30 days?" },
      { label: az ? "Təmir qeydləri" : "Maintenance records", question: az ? "Son həftədə hansı təmir işləri aparılıb?" : "Which maintenance work orders were done last week?" },
    );
    return out.slice(0, 9);
  }, [ov.data, lang]);
}
