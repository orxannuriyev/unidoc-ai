"use client";

/**
 * Learning semantic memory: everything people have taught the system. Terms are used only after a person approves
 * them (an AI or similarity suggestion is only a proposal); every decision shows who/when and can be undone.
 */
import { useState, type CSSProperties } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import * as ep from "@/lib/api/endpoints";
import { Icon, IconTile } from "@/components/ui/Icon";
import { ErrorState, InlineLoading } from "@/components/ui/States";
import { formatTs } from "@/lib/format";
import { useT, useTx } from "@/lib/i18n";
import { cn } from "@/lib/cn";
import { RulesCard } from "./RulesCard";

export function MemoryTab() {
  const tx = useTx();
  const { lang } = useT();
  const qc = useQueryClient();
  const mem = useQuery({ queryKey: ["memory"], queryFn: ({ signal }) => ep.getMemory({ signal }) });
  const [term, setTerm] = useState("");
  const [metric, setMetric] = useState("");
  const [picked, setPicked] = useState<ep.TermSuggestion | null>(null);
  const sug = useMutation({ mutationFn: (useAi: boolean) => ep.suggestTerm({ term: term.trim(), lang, use_ai: useAi }) });
  const teach = useMutation({
    mutationFn: () => ep.teachTerm({ term: term.trim(), metric: picked?.metric ?? metric, lang, source: picked?.source === "ai" ? "ai" : "human" }),
    onSuccess: () => {
      setTerm(""); setMetric(""); setPicked(null); sug.reset();
      void qc.invalidateQueries({ queryKey: ["memory"] });
    },
  });
  const change = useMutation({ mutationFn: (a: { id: string; action: "revoke" | "restore" }) => ep.changeTerm(a.id, a.action), onSuccess: () => qc.invalidateQueries({ queryKey: ["memory"] }) });
  const d = mem.data;
  const label = (m: string) => {
    const x = d?.metrics.find((y) => y.metric === m);
    return x ? x.label[lang] ?? x.label.en ?? m : m;
  };
  const target = picked?.metric ?? metric;

  return (
    <div className="mx-4 mt-5 space-y-5 pb-10 md:mx-6">
      <div className="nx-anim flex items-start gap-3 rounded-2xl bg-accent-subtle px-5 py-4 text-[14.5px] leading-6 text-primary">
        <IconTile name="bulb" tone="blue" size={36} />
        <p>{tx(
          "Teach the system your plant's own words. A term is used only after you approve it; suggestions (AI or name similarity) are proposals, never applied on their own. Every decision can be undone.",
          "Sistemə zavodunuzun öz sözlərini öyrədin. Termin yalnız siz təsdiqlədikdən sonra istifadə olunur; təkliflər (AI və ya ad oxşarlığı) sadəcə təklifdir, özbaşına tətbiq edilmir. Hər qərar geri alına bilər.",
        )}</p>
      </div>

      <RulesCard metrics={d?.metrics ?? []} />

      <section className="nx-card nx-anim p-6">
        <h2 className="text-[19px] font-semibold text-primary">{tx("Teach a term", "Termin öyrət")}</h2>
        <p className="mt-1 text-[14px] text-secondary">{tx("For example: “durğunluq” means downtime.", "Məsələn: “durğunluq” — dayanma müddəti deməkdir.")}</p>
        <div className="mt-4 flex flex-wrap items-center gap-2">
          <input
            value={term}
            onChange={(e) => { setTerm(e.target.value); setPicked(null); sug.reset(); }}
            placeholder={tx("Your term…", "Sizin termin…")}
            aria-label={tx("Term", "Termin")}
            className="h-11 min-w-[14rem] flex-1 rounded-xl border border-line bg-surface px-4 text-[15px] text-primary placeholder:text-muted"
          />
          <button type="button" disabled={term.trim().length < 2 || sug.isPending} onClick={() => sug.mutate(true)} className="inline-flex h-11 items-center gap-2 rounded-xl border border-line bg-surface px-4 text-[14px] font-semibold text-accent-fg hover:bg-accent-subtle disabled:opacity-50">
            <Icon name="sparkle" size={15} />{tx("Suggest meaning", "Mənasını təklif et")}
          </button>
        </div>
        {sug.isPending && <div className="mt-3"><InlineLoading label={tx("Looking for a matching metric…", "Uyğun göstərici axtarılır…")} /></div>}
        {sug.data && (
          <div className="mt-4">
            {sug.data.suggestions.length === 0 ? (
              <p className="rounded-xl bg-sunken px-4 py-3 text-[14px] text-secondary">{tx("No confident match — choose the meaning yourself below.", "Əmin uyğunluq tapılmadı — mənasını aşağıdan özünüz seçin.")}</p>
            ) : (
              <div className="grid gap-2 sm:grid-cols-2">
                {sug.data.suggestions.map((s) => (
                  <button key={s.metric} type="button" onClick={() => { setPicked(s); setMetric(""); }} aria-pressed={picked?.metric === s.metric}
                    className={cn("rounded-xl border px-4 py-3 text-left transition-colors", picked?.metric === s.metric ? "border-[var(--nx-accent-fill)] bg-accent-subtle" : "border-line-subtle hover:border-line")}>
                    <span className="flex items-center gap-2 text-[15px] font-semibold text-primary">{s.label}
                      <span className={cn("rounded-full px-2 py-px text-[11px] font-semibold", s.source === "ai" ? "bg-[#EDE9FE] text-[#6D28D9]" : "bg-sunken text-secondary")}>{s.source === "ai" ? "AI" : tx("name similarity", "ad oxşarlığı")}</span>
                    </span>
                    {s.why && <span className="mt-0.5 block text-[13px] text-secondary">{s.why}</span>}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
        <div className="mt-4 flex flex-wrap items-center gap-2">
          <select value={target} onChange={(e) => { setMetric(e.target.value); setPicked(null); }} aria-label={tx("Meaning", "Mənası")} className="h-11 min-w-[16rem] rounded-xl border border-line bg-surface px-3 text-[14.5px] text-primary">
            <option value="">{tx("Choose the meaning…", "Mənasını seçin…")}</option>
            {d?.metrics.map((m) => <option key={m.metric} value={m.metric}>{m.label[lang] ?? m.label.en ?? m.metric}</option>)}
          </select>
          <button type="button" disabled={term.trim().length < 2 || !target || teach.isPending} onClick={() => teach.mutate()} className="inline-flex h-11 items-center gap-2 rounded-xl bg-accent-fill px-5 text-[14.5px] font-semibold text-accent-on shadow-[0_6px_16px_rgba(37,99,235,0.3)] hover:bg-accent-hover disabled:opacity-50">
            <Icon name="check" size={16} strokeWidth={2.2} />{tx("Approve and teach", "Təsdiqlə və öyrət")}
          </button>
        </div>
        {teach.isError && <div className="mt-3"><ErrorState error={teach.error} /></div>}
        {teach.isSuccess && <p className="mt-3 text-[14px] text-[#15803D]">{tx("Learned. New questions will understand this term.", "Öyrənildi. Yeni suallar bu termini başa düşəcək.")}</p>}
      </section>

      <section className="nx-card nx-anim overflow-hidden" style={{ "--i": 1 } as CSSProperties}>
        <header className="px-6 pb-3 pt-5">
          <h2 className="text-[19px] font-semibold text-primary">{tx("What the system has learned", "Sistemin öyrəndikləri")}</h2>
          <p className="mt-1 text-[14px] text-secondary">{tx("Approved by people — with who and when. Undo keeps the history.", "İnsanlar tərəfindən təsdiqlənib — kim və nə vaxt. Geri almaq tarixçəni saxlayır.")}</p>
        </header>
        {mem.isPending ? <div className="px-6 pb-6"><InlineLoading /></div> : mem.isError ? <ErrorState error={mem.error} /> : (
          <ul className="divide-y divide-line-subtle border-t border-line-subtle">
            {d!.terms.map((t) => (
              <li key={t.id} className={cn("flex flex-wrap items-center gap-x-4 gap-y-2 px-6 py-3", t.status === "revoked" && "opacity-60")}>
                <IconTile name="tag" tone={t.status === "approved" ? "blue" : "slate"} size={32} />
                <span className="min-w-0 flex-1">
                  <span className="text-[15px] font-semibold text-primary">“{t.term}”</span>
                  <span className="text-[14px] text-secondary"> → {label(t.metric)}</span>
                  <span className="block text-[12.5px] text-muted">{t.source === "ai" ? tx("AI suggested, person approved", "AI təklif edib, insan təsdiqləyib") : tx("taught by a person", "insan öyrədib")} · {t.by} · {formatTs(t.at)}{t.revoked_at ? ` · ${tx("undone", "geri alınıb")} ${formatTs(t.revoked_at)}` : ""}</span>
                </span>
                <button type="button" onClick={() => change.mutate({ id: t.id, action: t.status === "approved" ? "revoke" : "restore" })} className="inline-flex h-9 items-center gap-1.5 rounded-full border border-line-subtle px-3 text-[13px] text-secondary hover:bg-hover hover:text-primary">
                  <Icon name={t.status === "approved" ? "close" : "refresh"} size={13} />{t.status === "approved" ? tx("Undo", "Geri al") : tx("Restore", "Bərpa et")}
                </button>
              </li>
            ))}
            {d!.entity_aliases.map((a, i) => (
              <li key={`ea-${i}`} className="flex flex-wrap items-center gap-x-4 gap-y-2 px-6 py-3">
                <IconTile name="link" tone={a.status === "confirmed" ? "green" : "red"} size={32} />
                <span className="min-w-0 flex-1">
                  <span className="text-[15px] font-semibold text-primary">“{a.alias}”</span>
                  <span className="text-[14px] text-secondary"> {a.status === "confirmed" ? "=" : "≠"} {a.canonical_id}</span>
                  <span className="block text-[12.5px] text-muted">{tx("name decision", "ad qərarı")} · {a.entity_type} · {a.by} · {formatTs(a.at)}</span>
                </span>
              </li>
            ))}
            {d!.column_mappings.length + d!.table_mappings.length > 0 && (
              <li className="px-6 py-3 text-[13.5px] text-secondary">{tx(`${d!.column_mappings.length} column and ${d!.table_mappings.length} sheet decisions are kept and re-applied on every update.`, `${d!.column_mappings.length} sütun və ${d!.table_mappings.length} vərəq qərarı saxlanılır və hər yenilənmədə yenidən tətbiq olunur.`)}</li>
            )}
            {d!.terms.length + d!.entity_aliases.length + d!.column_mappings.length + d!.table_mappings.length === 0 && (
              <li className="px-6 py-8 text-center text-[14px] text-secondary">{tx("Nothing taught yet.", "Hələ heç nə öyrədilməyib.")}</li>
            )}
          </ul>
        )}
      </section>
    </div>
  );
}
