/**
 * Module registry: the single source for the rail, the command palette, g-chords and placeholders.
 * Groups follow the job sequence (DESIGN §7.2): monitor → investigate → decide → prepare.
 */
import type { IconName } from "@/components/ui/Icon";

export interface ModuleDef {
  id: string;
  href: string;
  label: string;
  icon: IconName;
  group: "monitor" | "investigate" | "decide" | "prepare";
  /** key after `g` (DESIGN §7.3) */
  chord: string;
  /** ISA-101 display level */
  level: "L1" | "L2" | "L3" | "L4" | "Supporting";
  /** the module's job, in the user's words */
  job: string;
  /** palette search keywords / mnemonics */
  keywords: string[];
  /** backend endpoints the module is built on (shown on placeholders, used by module owners) */
  endpoints: string[];
}

export const MODULES: ModuleDef[] = [
  {
    id: "command",
    href: "/",
    label: "Overview",
    icon: "command",
    group: "monitor",
    chord: "c",
    level: "L1",
    job: "Today's situation at a glance",
    keywords: ["kpi", "oee", "overview", "downtime", "home"],
    endpoints: ["GET /api/overview?window=", "POST /api/analytics/kpi_calculate", "POST /api/analytics/anomaly_detect"],
  },
  {
    id: "risk",
    href: "/risk",
    label: "Risks & forecasts",
    icon: "risk",
    group: "monitor",
    chord: "r",
    level: "L2",
    job: "What could go wrong next",
    keywords: ["forecast", "anomaly", "failure", "prediction", "delay"],
    endpoints: [
      "POST /api/analytics/failure_risk",
      "POST /api/analytics/production_forecast",
      "POST /api/analytics/quality_risk",
      "POST /api/analytics/order_delay_risk",
      "POST /api/analytics/anomaly_detect",
      "POST /api/analytics/maintenance_prioritize",
    ],
  },
  {
    id: "copilot",
    href: "/copilot",
    label: "Ask AI",
    icon: "copilot",
    group: "investigate",
    chord: "a",
    level: "Supporting",
    job: "Ask why something happened",
    keywords: ["ask", "question", "chat", "answer"],
    endpoints: ["POST /api/copilot/stream (SSE)", "POST /api/copilot/ask", "GET /api/conversations", "DELETE /api/conversations/{id}"],
  },
  {
    id: "investigations",
    href: "/investigations",
    label: "Investigations",
    icon: "investigation",
    group: "investigate",
    chord: "i",
    level: "L4",
    job: "Saved answers with their proof",
    keywords: ["case", "case board", "rca", "root cause"],
    endpoints: ["GET /api/conversations/{id}", "POST /api/analytics/root_cause_analysis", "POST /api/analytics/business_impact", "GET /api/graph/propagation"],
  },
  {
    id: "evidence",
    href: "/evidence",
    label: "Source records",
    icon: "evidence",
    group: "investigate",
    chord: "e",
    level: "L4",
    job: "The original data behind answers",
    keywords: ["ev", "records", "sql", "provenance", "lineage", "document"],
    endpoints: ["GET /api/evidence/records?ids=", "GET /api/evidence/document/{id}/page/{n}", "POST /api/evidence/sql", "GET /api/tables/{name}/rows"],
  },
  {
    id: "graph",
    href: "/graph",
    label: "Connections",
    icon: "graph",
    group: "investigate",
    chord: "k",
    level: "L3",
    job: "How machines, orders and events link",
    keywords: ["asset", "relationships", "dependencies", "path", "neighbours"],
    endpoints: ["GET /api/graph/search?q=", "GET /api/graph/neighborhood", "GET /api/graph/path", "GET /api/graph/dependencies", "GET /api/graph/timeline", "GET /api/graph/overview"],
  },
  {
    id: "simulate",
    href: "/simulate",
    label: "What-if",
    icon: "simulate",
    group: "decide",
    chord: "w",
    level: "L4",
    job: "Test a scenario before deciding",
    keywords: ["scenario", "what if", "monte carlo", "levers"],
    endpoints: ["POST /api/simulate", "POST /api/simulate/compare"],
  },
  {
    id: "reports",
    href: "/reports",
    label: "Reports",
    icon: "reports",
    group: "decide",
    chord: "p",
    level: "Supporting",
    job: "Download PDF or Excel reports",
    keywords: ["pdf", "excel", "xlsx", "export", "report"],
    endpoints: ["POST /api/reports {kind, answer_id|params, format}", "GET /api/eval/results"],
  },
  {
    id: "data",
    href: "/data",
    label: "Data",
    icon: "data",
    group: "prepare",
    chord: "d",
    level: "Supporting",
    job: "Upload files, check data quality",
    keywords: ["upload", "sources", "mapping", "quality", "review", "aliases", "build", "publish"],
    endpoints: [
      "GET /api/sources",
      "POST /api/sources/upload",
      "POST /api/sources/demo",
      "POST /api/build → GET /api/jobs/{id}",
      "GET /api/sources/{id}/profile",
      "GET /api/mappings, POST /api/mappings/override",
      "GET /api/quality",
      "GET /api/entities/review, POST /api/entities/review/{id}",
      "GET /api/tables, GET /api/tables/{name}/rows",
    ],
  },
];

export function moduleForPath(pathname: string): ModuleDef | undefined {
  if (pathname === "/") return MODULES[0];
  return MODULES.find((m) => m.href !== "/" && (pathname === m.href || pathname.startsWith(`${m.href}/`)));
}

export function moduleById(id: string): ModuleDef {
  const m = MODULES.find((x) => x.id === id);
  if (!m) throw new Error(`Unknown module ${id}`);
  return m;
}
