"use client";

/**
 * Search results page: compact search box on top, live investigation progress, then the answer
 * (short answer → sources → details). Follow-up searches on this page keep the conversation context.
 */
import { Icon } from "@/components/ui/Icon";
import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useRef, useState, type CSSProperties } from "react";
import { useT, useTx } from "@/lib/i18n";
import { useCopilotStream } from "@/lib/api/hooks";
import type { Answer, CopilotMode } from "@/lib/api/types";
import { parseAnswer } from "@/components/investigation/ResultSummary";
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

type Turn = { question: string; answer: Answer };

function headlineOf(a: Answer): string {
  const h = parseAnswer(a.answer_markdown ?? "").headline?.text;
  return h ?? (a.answer_markdown ?? "").replace(/[#*]/g, "").split("\n").find((l) => l.trim())?.trim() ?? "";
}

/** An earlier question in the conversation: compact, expandable. */
function PastTurn({ turn, index }: { turn: Turn; index: number }) {
  const tx = useTx();
  const [open, setOpen] = useState(false);
  return (
    <div className="nx-anim mx-auto w-full max-w-[1200px] px-4 md:px-6">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        className="nx-card flex w-full items-start gap-4 p-5 text-left transition-colors hover:border-[var(--nx-accent-fill)]"
      >
        <span className="flex size-8 shrink-0 items-center justify-center rounded-full bg-accent-subtle text-[13px] font-semibold text-accent-fg tnum">{index + 1}</span>
        <span className="min-w-0 flex-1">
          <span className="block text-[16px] font-semibold text-primary">{turn.question}</span>
          <span className="mt-1 line-clamp-2 block text-[14.5px] leading-6 text-secondary">{headlineOf(turn.answer)}</span>
        </span>
        <span className="mt-1 inline-flex items-center gap-1 text-[13px] font-semibold text-accent-fg">
          {open ? tx("Hide", "Gizlət") : tx("Show", "Göstər")}
          <Icon name={open ? "chevronDown" : "chevronRight"} size={16} />
        </span>
      </button>
      {open && <div className="-mx-4 md:-mx-6"><CaseBoard answer={turn.answer} /></div>}
    </div>
  );
}

function followUps(a: Answer, az: boolean): string[] {
  const out: string[] = [];
  if (a.intent === "root_cause") out.push(az ? "Bəs bunun biznesə təsiri nə oldu?" : "What was the business impact of this?");
  if (["root_cause", "impact"].includes(String(a.intent)) && (a.entities ?? []).length) out.push(az ? "Bu barədə hansı sənədlər var?" : "Which documents mention this stop?");
  return out;
}

/** Follow-up composer under the latest answer: keeps the conversation context (entities, period, metric). */
function FollowUp({ onAsk, busy, suggestions, onNewTopic }: { onAsk: (q: string) => void; busy: boolean; suggestions: string[]; onNewTopic: () => void }) {
  const tx = useTx();
  const [text, setText] = useState("");
  const send = () => {
    const t = text.trim();
    if (!t || busy) return;
    onAsk(t);
    setText("");
  };
  return (
    <div className="sticky bottom-4 z-10 mx-auto mt-8 w-full max-w-3xl px-4">
      <div className="rounded-3xl border border-line-subtle bg-surface/95 p-3 shadow-[0_18px_50px_rgba(15,29,49,0.16)] backdrop-blur">
        {suggestions.length > 0 && (
          <div className="flex flex-wrap gap-2 px-1 pb-2.5">
            {suggestions.map((q) => (
              <button key={q} type="button" disabled={busy} onClick={() => onAsk(q)} className="inline-flex items-center gap-1.5 rounded-full border border-line-subtle bg-sunken px-3 py-1.5 text-[13.5px] text-secondary transition-colors hover:border-[var(--nx-accent-fill)] hover:text-accent-fg disabled:opacity-50">
                <Icon name="arrowRight" size={13} /> {q}
              </button>
            ))}
          </div>
        )}
        <form
          onSubmit={(e) => {
            e.preventDefault();
            send();
          }}
          className="flex items-center gap-2"
        >
          <input
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder={tx("Ask a follow-up… e.g. “and the other line?”", "Davam sualı verin… məs. “bəs digər xətt?”")}
            aria-label={tx("Follow-up question", "Davam sualı")}
            className="h-12 min-w-0 flex-1 rounded-2xl bg-transparent px-3 text-[16px] text-primary outline-none placeholder:text-muted"
          />
          <button type="button" onClick={onNewTopic} title={tx("Start a new topic", "Yeni mövzu")} className="hidden h-11 items-center gap-1.5 rounded-xl px-3 text-[14px] text-secondary hover:bg-hover hover:text-primary sm:inline-flex">
            <Icon name="refresh" size={15} /> {tx("New topic", "Yeni mövzu")}
          </button>
          <button type="submit" disabled={busy || !text.trim()} aria-label={tx("Send", "Göndər")} className="inline-flex size-11 items-center justify-center rounded-xl bg-accent-fill text-accent-on shadow-[0_6px_16px_rgba(37,99,235,0.3)] transition hover:bg-accent-hover disabled:opacity-40">
            <Icon name="arrowRight" size={18} strokeWidth={2} />
          </button>
        </form>
      </div>
    </div>
  );
}

export function CopilotWorkspace() {
  const { lang } = useT();
  const tx = useTx();
  const params = useSearchParams();
  const router = useRouter();
  const stream = useCopilotStream();
  const topics = useTopics(lang);
  const initialQ = params.get("q") ?? "";
  const [mode, setMode] = useState<CopilotMode>(params.get("mode") === "llm" ? "llm" : "offline");
  const [lastQ, setLastQ] = useState(initialQ);
  const [turns, setTurns] = useState<Turn[]>([]);
  const pendingQ = useRef("");
  const autoRan = useRef(false);
  const bottom = useRef<HTMLDivElement>(null);

  // NOTE: the URL is deliberately not updated here — any URL change re-renders the Next.js route and aborts the stream
  const run = (text: string, conversation: string | null) => {
    pendingQ.current = text;
    stream.start({ question: text, conversation_id: conversation ?? undefined, mode });
  };
  /** Top search box: a new topic (fresh conversation). */
  const ask = (question: string) => {
    const text = question.trim();
    if (!text) return;
    setLastQ(text);
    setTurns([]);
    run(text, null);
  };
  /** Follow-up box: same conversation, earlier answers stay on the page. */
  const followUp = (question: string) => {
    const text = question.trim();
    if (!text || !stream.answer) return;
    setTurns((t) => [...t, { question: lastQ, answer: stream.answer! }]);
    setLastQ(text);
    run(text, stream.conversationId);
    setTimeout(() => bottom.current?.scrollIntoView({ behavior: "smooth", block: "end" }), 50);
  };
  const newTopic = () => {
    stream.cancel();
    router.push("/");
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
          <SearchBox key={turns.length ? "thread" : lastQ} initial={turns.length ? "" : lastQ} onSearch={ask} busy={stream.phase === "streaming"} size="md" mode={mode} onModeChange={setMode} />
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

      {turns.length > 0 && (
        <div className="mt-6 space-y-3">
          <p className="mx-auto w-full max-w-[1200px] px-4 text-[13px] font-semibold uppercase tracking-wide text-muted md:px-6">{tx("Earlier in this conversation", "Bu söhbətdə əvvəl")}</p>
          {turns.map((t, i) => <PastTurn key={i} turn={t} index={i} />)}
        </div>
      )}

      {stream.phase === "streaming" && (
        <div className="px-4">
          {turns.length > 0 && <p className="mx-auto mt-6 max-w-3xl text-[17px] font-semibold text-primary">{lastQ}</p>}
          <Progress s={stream} />
        </div>
      )}

      {(stream.phase === "error" || stream.phase === "cancelled") && (
        <div className="mx-auto mt-6 w-full max-w-3xl px-4">
          {stream.phase === "cancelled" ? <p className="text-body text-secondary">{tx("Stopped.", "Dayandırıldı.")}</p> : <ErrorState error={stream.error} onRetry={() => ask(lastQ)} />}
        </div>
      )}

      {stream.answer && stream.phase !== "streaming" && (
        <div className="mx-auto w-full max-w-[1200px]">
          <CaseBoard answer={stream.answer} />
          {stream.answer.answer_id && (
            <p className="mt-4 px-4 text-center text-meta text-muted md:px-6">
              <Link className="text-accent-fg hover:underline" href={`/investigations/${stream.answer.answer_id}`}>{tx("Open as a saved answer", "Saxlanılan cavab kimi aç")}</Link>
            </p>
          )}
        </div>
      )}

      {(stream.answer || turns.length > 0) && (
        <FollowUp onAsk={followUp} busy={stream.phase === "streaming"} suggestions={stream.answer && stream.phase !== "streaming" ? followUps(stream.answer, lang === "az") : []} onNewTopic={newTopic} />
      )}
      <div ref={bottom} />
    </div>
  );
}
