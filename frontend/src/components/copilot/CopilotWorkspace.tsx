"use client";

/**
 * Search results page: compact search box on top, live investigation progress, then the answer
 * (short answer → sources → details). Follow-up searches on this page keep the conversation context.
 */
import { Icon } from "@/components/ui/Icon";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { useEffect, useRef, useState, type CSSProperties } from "react";
import { useT, useTx } from "@/lib/i18n";
import { useCopilotStream } from "@/lib/api/hooks";
import type { CopilotMode } from "@/lib/api/types";
import { CaseBoard } from "@/components/investigation/CaseBoard";
import { SearchBox } from "@/components/search/SearchBox";
import { useTopics } from "@/components/search/topics";
import { ErrorState } from "@/components/ui/States";

const STEP_AZ: Record<string, string> = {
  understand: "Sual başa düşülür", offline_plan: "Araşdırma planı qurulur", seed_plan: "Araşdırma planı qurulur",
  sql_query: "Data bazasında axtarılır", kpi_calculate: "Göstəricilər hesablanır", root_cause_analysis: "Kök səbəb araşdırılır",
  business_impact: "Biznesə təsir hesablanır", event_timeline: "Zaman xətti qurulur", failure_propagation: "Təsir zənciri izlənir",
  document_search: "Sənədlər axtarılır", anomaly_detect: "Sensor siqnalları yoxlanılır", source_records: "Mənbə qeydləri gətirilir",
  llm_turn: "AI düşünür", llm_synthesis: "Cavab yazılır",
};
const STEP_EN: Record<string, string> = {
  understand: "Understanding the question", offline_plan: "Planning the investigation", seed_plan: "Planning the investigation",
  sql_query: "Searching the database", kpi_calculate: "Calculating KPIs", root_cause_analysis: "Finding the root cause",
  business_impact: "Calculating business impact", event_timeline: "Building the timeline", failure_propagation: "Tracing the impact chain",
  document_search: "Searching documents", anomaly_detect: "Checking sensor signals", source_records: "Fetching source records",
  llm_turn: "AI is thinking", llm_synthesis: "Writing the answer",
};

function Progress({ s }: { s: ReturnType<typeof useCopilotStream> }) {
  const { lang } = useT();
  const tx = useTx();
  const names = Array.from(new Set(s.steps.map((st) => String((st as Record<string, unknown>).name ?? (st as Record<string, unknown>).tool ?? "")).filter(Boolean)));
  const dict = lang === "az" ? STEP_AZ : STEP_EN;
  return (
    <div aria-live="polite" className="nx-card nx-anim mx-auto mt-6 w-full max-w-3xl p-6">
      <div className="nx-thinking h-1 w-full rounded-full" aria-hidden />
      <p className="mt-4 text-title-pane text-primary">{tx("Investigating your data…", "Datanız araşdırılır…")}</p>
      <ol className="mt-3 space-y-1.5">
        {names.slice(-8).map((n, i) => (
          <li key={n} className="nx-anim flex items-center gap-2 text-body text-secondary" style={{ "--i": i } as CSSProperties}>
            <Icon name="check" size={14} strokeWidth={2.2} className="text-accent-fg" /> {dict[n] ?? n.replace(/_/g, " ")}
          </li>
        ))}
      </ol>
      <p className="mt-3 text-meta text-muted">
        {tx(`${s.evidence.length} pieces of evidence found. Statements appear only after they are checked.`, `${s.evidence.length} sübut tapıldı. İddialar yalnız yoxlanıldıqdan sonra göstərilir.`)}
      </p>
    </div>
  );
}

export function CopilotWorkspace() {
  const { lang } = useT();
  const tx = useTx();
  const params = useSearchParams();
  const stream = useCopilotStream();
  const topics = useTopics(lang);
  const initialQ = params.get("q") ?? "";
  const [mode, setMode] = useState<CopilotMode>(params.get("mode") === "llm" ? "llm" : "offline");
  const [lastQ, setLastQ] = useState(initialQ);
  const autoRan = useRef(false);

  const ask = (question: string) => {
    const text = question.trim();
    if (!text) return;
    setLastQ(text);
    // follow-up searches keep the conversation (e.g. "and the other line?")
    stream.start({ question: text, conversation_id: stream.conversationId ?? undefined, mode });
    // NOTE: the URL is deliberately not updated here — any URL change re-renders the Next.js route and aborts the stream
  };

  useEffect(() => {
    if (initialQ && params.get("run") === "1" && !autoRan.current) {
      autoRan.current = true;
      ask(initialQ);
    }
    // React StrictMode (dev) mounts twice and the first mount's stream is aborted on unmount: allow a re-run then
    return () => {
      autoRan.current = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const idle = stream.phase === "idle" && !stream.answer;

  return (
    <div className="flex min-h-full flex-col pb-10">
      <div className="border-b border-line bg-surface/60 px-4 py-5 md:px-6">
        <div className="mx-auto max-w-3xl">
          <SearchBox key={lastQ} initial={lastQ} onSearch={ask} busy={stream.phase === "streaming"} size="md" mode={mode} onModeChange={setMode} />
        </div>
      </div>

      {idle && (
        <div className="mx-auto mt-10 w-full max-w-3xl px-4 text-center">
          <p className="text-body-long text-secondary">{tx("Type a question or pick a topic:", "Sual yazın və ya mövzu seçin:")}</p>
          <div className="mt-4 flex flex-wrap justify-center gap-2.5">
            {topics.map((t) => (
              <button key={t.label} type="button" className="nx-chip" title={t.question} onClick={() => ask(t.question)}>
                {t.label}
              </button>
            ))}
          </div>
        </div>
      )}

      {stream.phase === "streaming" && <div className="px-4"><Progress s={stream} /></div>}

      {(stream.phase === "error" || stream.phase === "cancelled") && (
        <div className="mx-auto mt-6 w-full max-w-3xl px-4">
          {stream.phase === "cancelled" ? <p className="text-body text-secondary">{tx("Stopped.", "Dayandırıldı.")}</p> : <ErrorState error={stream.error} onRetry={() => ask(lastQ)} />}
        </div>
      )}

      {stream.answer && stream.phase !== "streaming" && (
        <div className="mx-auto w-full max-w-[1200px]">
          <CaseBoard answer={stream.answer} />
          <p className="mt-6 px-4 text-center text-meta text-muted md:px-6">
            {tx("Ask a follow-up in the search box above — the context of this question is kept.", "Yuxarıdakı axtarış qutusunda davam sualı verin — bu sualın konteksti saxlanılır.")}{" "}
            {stream.answer.answer_id && (
              <Link className="text-accent-fg underline" href={`/investigations/${stream.answer.answer_id}`}>{tx("Open as a saved answer", "Saxlanılan cavab kimi aç")}</Link>
            )}
          </p>
        </div>
      )}
    </div>
  );
}
