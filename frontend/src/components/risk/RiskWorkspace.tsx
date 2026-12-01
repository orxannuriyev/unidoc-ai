"use client";

import { useState } from "react";
import type { AnalyticsToolName } from "@/lib/api/types";
import { PageHeader } from "@/components/shell/PageHeader";
import { Tabs } from "@/components/ui/Tabs";
import { ToolRunner } from "@/components/analytics/ToolRunner";
import { useT, useTx } from "@/lib/i18n";

type Tab = { id: AnalyticsToolName; en: string; az: string; introEn: string; introAz: string; fields?: string[] };

const TABS: Tab[] = [
  {
    id: "anomaly_detect", en: "Anomalies", az: "Anomaliyalar",
    introEn: "Finds unusual sensor readings and sudden changes compared with each machine's normal behaviour. An anomaly is a warning signal, not a proven fault.",
    introAz: "Hər avadanlığın normal davranışı ilə müqayisədə qeyri-adi sensor göstəricilərini və qəfil dəyişiklikləri tapır. Anomaliya xəbərdarlıq siqnalıdır, sübut olunmuş nasazlıq deyil.",
    fields: ["equipment", "sensor_measure", "time_expression"],
  },
  {
    id: "failure_risk", en: "Failure risk", az: "Nasazlıq riski",
    introEn: "Which machines are most likely to fail in the next days. A prediction model is used only if it proves better than simple rules on past data; otherwise the page says so and ranks by history.",
    introAz: "Növbəti günlərdə hansı avadanlıqların nasaz olma ehtimalı daha yüksəkdir. Proqnoz modeli yalnız keçmiş datada sadə qaydalardan daha yaxşı olduğunu sübut etsə istifadə olunur; əks halda səhifə bunu deyir və tarixçəyə görə sıralayır.",
    fields: ["horizon_days", "line", "top_k"],
  },
  { id: "production_forecast", en: "Production forecast", az: "İstehsal proqnozu",
    introEn: "Expected daily output per line, with a likely range. The forecasting method is chosen by how well it predicted the past.",
    introAz: "Hər xətt üzrə gözlənilən gündəlik istehsal və ehtimal olunan aralıq. Proqnoz metodu keçmişi nə qədər dəqiq proqnozlaşdırdığına görə seçilir.", fields: ["line", "horizon_days"] },
  { id: "quality_risk", en: "Quality risk", az: "Keyfiyyət riski",
    introEn: "Which raw-material lots, suppliers or lines have unusually many defects. These are associations, not proven causes.",
    introAz: "Hansı xammal partiyaları, təchizatçılar və ya xətlərdə qüsurlar qeyri-adi dərəcədə çoxdur. Bunlar əlaqələrdir, sübut olunmuş səbəblər deyil.", fields: ["group_by", "line", "time_expression"] },
  { id: "order_delay_risk", en: "Order delay risk", az: "Sifariş gecikmə riski",
    introEn: "Open customer orders that may not be covered by stock plus expected production before their due date.",
    introAz: "Tarixinə qədər anbar ehtiyatı və gözlənilən istehsalla qarşılanmaya bilən açıq müştəri sifarişləri.", fields: ["horizon_days", "product", "customer"] },
  { id: "maintenance_prioritize", en: "Maintenance priority", az: "Təmir prioriteti",
    introEn: "Which machines to service first: failure risk × how much a stop would cost. Advice only.",
    introAz: "Hansı avadanlığa ilk növbədə baxılmalıdır: nasazlıq riski × dayanmanın nə qədər baha başa gələcəyi. Yalnız tövsiyədir.", fields: ["site", "line", "technician_hours_capacity"] },
  { id: "statistics_summary", en: "Statistics", az: "Statistika",
    introEn: "Summary statistics and tested relationships between factors. A relationship is never presented as a cause.",
    introAz: "Xülasə statistika və amillər arasında yoxlanılmış əlaqələr. Əlaqə heç vaxt səbəb kimi təqdim edilmir.", fields: ["table", "column", "group_by", "time_expression"] },
];

export function RiskWorkspace() {
  const { t } = useT();
  const tx = useTx();
  const [tab, setTab] = useState<AnalyticsToolName>("anomaly_detect");
  const cur = TABS.find((x) => x.id === tab)!;
  return (
    <div className="flex min-h-0 flex-col">
      <PageHeader title={t("page.risk.title")} description={t("page.risk.desc")} />
      <div className="mx-4 mt-3 md:mx-6">
        <Tabs<AnalyticsToolName> label={tx("Analytics", "Analitika")} value={tab} onChange={setTab} items={TABS.map((x) => ({ id: x.id, label: tx(x.en, x.az) }))} />
      </div>
      <ToolRunner key={cur.id} tool={cur.id} intro={tx(cur.introEn, cur.introAz)} fields={cur.fields} />
    </div>
  );
}
