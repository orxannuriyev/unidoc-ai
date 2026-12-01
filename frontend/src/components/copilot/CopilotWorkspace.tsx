"use client";

import Link from "next/link";
import { useRouter, useSearchParams } from "next/navigation";
import { useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { useT } from "@/lib/i18n";
import { useConversations, useCopilotStream, useDeleteConversation, useOverview, useStatus } from "@/lib/api/hooks";
import type { CopilotMode } from "@/lib/api/types";
import { CaseBoard } from "@/components/investigation/CaseBoard";
import { Button } from "@/components/ui/Button";
import { Segmented, Textarea } from "@/components/ui/Field";
import { ErrorState, InlineLoading } from "@/components/ui/States";
import { formatTs } from "@/lib/format";
import { cn } from "@/lib/cn";

/** Starter questions are derived from live data (critical events, worst line), never hardcoded answers. */
function useStarters(lang: "en" | "az" = "en"): string[] {
  const ov = useOverview({});
  return useMemo(() => {
    const d = ov.data as Record<string, unknown> | undefined;
    if (!d) return [];
    const out: string[] = [];
    const ev = ((d.critical_events as { items?: Record<string, unknown>[] })?.items ?? [])[0];
    if (ev) {
      const day = String(ev.ts ?? "").slice(0, 10);
      const m = String(ev.equipment_name ?? ev.equipment_id);
      out.push(lang === "az" ? `${m} ${day} tarixində niyə dayandı və biznesə təsiri nə oldu?` : `Why did ${m} stop on ${day}, and what was the business impact?`);
    }
    const lines = (d.lines as { line_id: string; kpis?: { oee?: { value?: number | null } } }[]) ?? [];
    const worst = lines.filter((l) => typeof l.kpis?.oee?.value === "number").sort((a, b) => (a.kpis!.oee!.value! - b.kpis!.oee!.value!))[0];
    if (worst) out.push(lang === "az" ? `Ötən ay ${worst.line_id} xəttinin OEE göstəricisi nə qədər olub və itkilərə nə səbəb olub?` : `What was the OEE of ${worst.line_id} last month and what drove its losses?`);
    const inv = ((d.inventory_below_safety_stock as { items?: Record<string, unknown>[] })?.items ?? [])[0];
    if (inv) out.push(lang === "az" ? `${String(inv.product_id)} ehtiyatı az olduğuna görə hansı sifarişlər risk altındadır?` : `Which customer orders are at risk because ${String(inv.product_id)} is below safety stock?`);
    out.push(lang === "az" ? "Dünən istehsal niyə dayandı?" : "Why did production stop yesterday?");
    return out.slice(0, 5);
  }, [ov.data, lang]);
}

function StreamProgress({ s }: { s: ReturnType<typeof useCopilotStream> }) {
  const u = s.understanding as Record<string, unknown> | null;
  return (
    <div aria-live="polite" className="nx-card nx-anim mx-4 mt-4 space-y-3 p-5 md:mx-6">
      <div className="nx-thinking h-1 w-full rounded-full" aria-hidden />
      <p className="text-body text-secondary">
        <InlineLoading label={s.statusText ?? "Investigating"} />
      </p>
      {u && (
        <dl className="grid grid-cols-[8rem_1fr] gap-x-3 gap-y-1 text-dense">
          {["intent", "language", "time_window", "entities", "metric"].map((k) =>
            u[k] != null && u[k] !== "" ? (
              <div key={k} className="contents">
                <dt className="text-muted">{k.replace(/_/g, " ")}</dt>
                <dd className="truncate font-mono text-locator text-primary">{typeof u[k] === "object" ? JSON.stringify(u[k]) : String(u[k])}</dd>
              </div>
            ) : null,
          )}
        </dl>
      )}
      {s.steps.length > 0 && (
        <ol className="space-y-0.5 text-dense">
          {s.steps.map((st, i) => {
            const r = st as Record<string, unknown>;
            const failed = r.status === "error" || r.status === "rejected";
            return (
              <li key={i} className="flex gap-2">
                <span className={cn("w-20 shrink-0", failed ? "text-sev-high-fg" : "text-muted")}>{String(r.kind ?? "").replace(/_/g, " ")}</span>
                <span className="font-mono text-locator">{String(r.name ?? r.tool ?? "")}</span>
                <span className="truncate text-secondary">{String(r.output_summary ?? r.summary ?? r.status ?? "")}</span>
              </li>
            );
          })}
        </ol>
      )}
      <p className="text-meta text-muted">{s.evidence.length} evidence items · {s.findings.length} findings so far. Claims are shown only after verification.</p>
    </div>
  );
}

export function CopilotWorkspace() {
  const { t, lang } = useT();
  const router = useRouter();
  const params = useSearchParams();
  const status = useStatus();
  const convs = useConversations();
  const del = useDeleteConversation();
  const stream = useCopilotStream();
  const starters = useStarters(lang);
  const [q, setQ] = useState(params.get("q") ?? "");
  const [mode, setMode] = useState<CopilotMode>("offline");
  // undefined = follow the conversation announced by the stream; string/null = chosen explicitly (null = new)
  const [manualConv, setConversationId] = useState<string | null | undefined>(params.get("c") ?? undefined);
  const conversationId = manualConv !== undefined ? manualConv : stream.conversationId;
  const autoRan = useRef(false);

  const idle = stream.phase === "idle" && !stream.answer;
  const llmAvailable = Boolean((status.data as { llm?: { available?: boolean } } | undefined)?.llm?.available);

  const ask = (question: string) => {
    const text = question.trim();
    if (!text) return;
    stream.start({ question: text, conversation_id: conversationId ?? undefined, mode });
    setConversationId(undefined);
  };

  // ?q=... from other modules ("Investigate" buttons) runs once
  useEffect(() => {
    const pre = params.get("q");
    if (pre && params.get("run") === "1" && !autoRan.current) {
      autoRan.current = true;
      ask(pre);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const list = (convs.data?.conversations ?? []) as { conversation_id?: string; id?: string; title?: string; updated_at?: string; turns?: number }[];

  return (
    <div className="grid min-h-0 flex-1 grid-cols-1 lg:grid-cols-[17rem_minmax(0,1fr)]">
      <aside aria-label="Conversations" className="hidden border-r border-line bg-sunken lg:block">
        <div className="flex items-center justify-between px-3 py-2">
          <h2 className="text-label font-semibold text-secondary">{t("ask.conversations")}</h2>
          <Button variant="ghost" onClick={() => { setConversationId(null); setQ(""); stream.cancel(); router.replace("/copilot"); }}>{t("ask.new")}</Button>
        </div>
        {convs.isError ? (
          <ErrorState error={convs.error} onRetry={() => void convs.refetch()} />
        ) : (
          <ul className="max-h-[70vh] overflow-auto">
            {list.map((c) => {
              const id = String(c.conversation_id ?? c.id ?? "");
              return (
                <li key={id} className={cn("group flex items-start gap-1 border-b border-line-subtle px-3 py-2", id === conversationId && "bg-selected")}>
                  <button className="min-w-0 flex-1 text-left" onClick={() => setConversationId(id)}>
                    <span className="line-clamp-2 text-dense text-primary">{c.title ?? id}</span>
                    <span className="text-meta text-muted tnum">{c.updated_at ? formatTs(c.updated_at) : ""}{c.turns ? ` · ${c.turns} turns` : ""}</span>
                  </button>
                  <button aria-label="Delete conversation" className="text-meta text-muted opacity-0 group-hover:opacity-100 focus:opacity-100" onClick={() => del.mutate(id)}>✕</button>
                </li>
              );
            })}
            {!list.length && !convs.isPending && <li className="px-3 py-2 text-meta text-muted">{t("ask.none")}</li>}
          </ul>
        )}
      </aside>

      <section className="flex min-w-0 flex-col">
        <form
          className={cn(idle ? "mx-auto w-full max-w-3xl px-4 pt-12" : "border-b border-line bg-surface px-4 py-3 md:px-6")}
          onSubmit={(e) => {
            e.preventDefault();
            ask(q);
          }}
        >
          {idle && (
            <>
              <h1 className="nx-anim text-[34px] font-semibold leading-[42px] tracking-tight text-primary">{t("ask.title")}</h1>
              <p className="nx-anim mt-2 mb-6 text-body-long text-secondary" style={{ "--i": 1 } as CSSProperties}>{t("ask.sub")}</p>
            </>
          )}
          <label htmlFor="copilot-q" className="sr-only">Ask an industrial question</label>
          <Textarea
            id="copilot-q"
            rows={idle ? 3 : 2}
            value={q}
            onChange={(e) => setQ(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                ask(q);
              }
            }}
            className={cn(idle && "text-body-long")}
            placeholder={t("ask.placeholder")}
          />
          <div className="mt-3 flex flex-wrap items-center gap-3">
            <Button type="submit" variant="primary" loading={stream.phase === "streaming"} disabled={!q.trim()}>{t("ask.button")}</Button>
            {stream.phase === "streaming" && <Button type="button" variant="ghost" onClick={stream.cancel}>{t("ask.stop")}</Button>}
            <span className="text-meta text-secondary">{t("ask.with")}</span>
            <Segmented<CopilotMode>
              label="Answer with"
              value={mode}
              onChange={setMode}
              options={[
                { value: "offline", label: t("ask.free"), title: "Deterministic engine: no AI, no cost. Same tools and checks." },
                { value: "llm", label: t("ask.ai"), title: llmAvailable ? "OpenAI writes the answer from the verified tool results" : "No API key configured" },
              ]}
            />
            {conversationId && !idle && <span className="text-meta text-muted">{t("ask.followup")}</span>}
          </div>
          {idle && starters.length > 0 && (
            <>
              <p className="mt-10 mb-3 text-label font-semibold text-secondary">{t("ask.examples")}</p>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                {starters.map((s, i) => (
                  <button key={s} type="button" className="nx-card nx-anim nx-lift p-4 text-left text-body text-primary" style={{ "--i": i + 2 } as CSSProperties} onClick={() => { setQ(s); ask(s); }}>
                    <span className="mb-1 block text-meta font-semibold text-accent-fg">→</span>
                    {s}
                  </button>
                ))}
              </div>
            </>
          )}
        </form>

        <div className="min-h-0 flex-1 overflow-auto">
          {stream.phase === "streaming" && <StreamProgress s={stream} />}
          {(stream.phase === "error" || stream.phase === "cancelled") && (
            <div className="p-4">
              {stream.phase === "cancelled" ? <p className="text-body text-secondary">Stopped.</p> : <ErrorState error={stream.error} onRetry={() => ask(q)} />}
            </div>
          )}
          {stream.answer && (
            <>
              <div className="flex items-center justify-end gap-2 px-4 pt-3 text-meta md:px-6">
                {stream.answer.answer_id && <Link className="text-accent-fg underline" href={`/investigations/${stream.answer.answer_id}`}>{t("ask.saved")}</Link>}
              </div>
              <CaseBoard answer={stream.answer} />
            </>
          )}
        </div>
      </section>
    </div>
  );
}
