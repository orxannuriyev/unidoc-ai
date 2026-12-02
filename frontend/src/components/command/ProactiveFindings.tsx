"use client";

/**
 * "What the system found": verified cross-source discrepancies of the current data (GET /api/findings) —
 * document vs. log contradictions, unknown machine codes, low stock that already shows up as late orders.
 * Each card shows the proof and opens it; follow-up questions are fixed templates known to work.
 */
import Link from "next/link";
import { useQuery } from "@tanstack/react-query";
import type { CSSProperties } from "react";
import { api } from "@/lib/api/client";
import { useEvidence } from "@/components/evidence/EvidenceContext";
import { Icon, IconTile, type IconName, type IconTone } from "@/components/ui/Icon";
import { InlineLoading } from "@/components/ui/States";
import { formatNumber } from "@/lib/format";
import { useT, useTx } from "@/lib/i18n";
import { cn } from "@/lib/cn";

type Finding = {
  id: string;
  kind: "doc_vs_log" | "unknown_codes" | "stock_vs_orders";
  severity: string;
  title: { en: string; az: string };
  items: Record<string, unknown>[];
  records: string[];
  doc?: { doc_id?: string | null; page?: number | null; file?: string | null } | null;
  question?: { en: string; az: string };
  action?: string;
};

const META: Record<Finding["kind"], { icon: IconName; tone: IconTone; en: string; az: string }> = {
  doc_vs_log: { icon: "alertCircle", tone: "amber", en: "Sources disagree", az: "Mənbələr fərqli deyir" },
  unknown_codes: { icon: "help", tone: "violet", en: "Unlinked records", az: "Bağlanmamış qeydlər" },
  stock_vs_orders: { icon: "warehouse", tone: "red", en: "Stock risk is real", az: "Anbar riski reallaşıb" },
};
const WHAT: Record<string, [string, string]> = { "downtime duration": ["Stop duration", "Dayanma müddəti"], "restart time": ["Restart time", "Yenidən işə düşmə"] };

export function ProactiveFindings() {
  const tx = useTx();
  const { lang } = useT();
  const ev = useEvidence();
  const q = useQuery({ queryKey: ["findings"], queryFn: ({ signal }) => api<{ findings: Finding[] }>("/api/findings", { signal, timeoutMs: 180_000 }), staleTime: 5 * 60_000 });
  if (q.isError) return null;
  const list = q.data?.findings ?? [];
  if (!q.isPending && !list.length) return null;
  return (
    <>
      <div className="nx-anim mx-4 mt-11 flex items-start gap-3 md:mx-6">
        <IconTile name="sparkle" tone="indigo" size={38} className="mt-0.5" />
        <div>
          <h2 className="text-[20px] font-semibold tracking-[-0.02em] text-primary">{tx("What the system found in your data", "Sistem datanızda nə tapdı")}</h2>
          <p className="mt-0.5 text-[14.5px] text-secondary">{tx("Checked across files after the last update — each finding links to its proof.", "Son yenilənmədən sonra fayllar arasında yoxlanıldı — hər tapıntı öz sübutuna bağlıdır.")}</p>
        </div>
      </div>
      {q.isPending ? (
        <div className="mx-4 mt-4 md:mx-6"><InlineLoading label={tx("Cross-checking sources…", "Mənbələr qarşılaşdırılır…")} /></div>
      ) : (
        <div className="mx-4 mt-4 grid grid-cols-1 gap-4 md:mx-6 lg:grid-cols-3">
          {list.map((f, i) => {
            const m = META[f.kind];
            return (
              <section key={f.id} className="nx-card nx-anim nx-lift flex flex-col p-5" style={{ "--i": i } as CSSProperties}>
                <div className="flex items-center gap-2">
                  <IconTile name={m.icon} tone={m.tone} size={34} />
                  <span className="text-[13px] font-semibold uppercase tracking-wide text-secondary">{tx(m.en, m.az)}</span>
                </div>
                <p className="mt-3 text-[15.5px] font-semibold leading-6 text-primary">{lang === "az" ? f.title.az : f.title.en}</p>

                {f.kind === "doc_vs_log" && (
                  <div className="mt-3 space-y-2">
                    {f.items.map((it, j) => (
                      <div key={j} className="rounded-xl bg-sunken/70 px-3 py-2 text-[13px]">
                        <p className="font-semibold text-secondary">{WHAT[String(it.what)] ? tx(...WHAT[String(it.what)]!) : String(it.what)}</p>
                        <p className="mt-0.5 flex flex-wrap items-center gap-2 text-primary">
                          <span className="rounded-md bg-[#FEE2E2] px-1.5 text-[11px] font-bold text-[#B91C1C]">PDF</span>{String(it.doc_value).replace(/ local$/, "")}
                          <span className="text-muted">vs</span>
                          <span className="rounded-md bg-[#DCFCE7] px-1.5 text-[11px] font-bold text-[#15803D]">{tx("LOG", "JURNAL")}</span>{String(it.log_value).replace(/ local$/, "")}
                        </p>
                      </div>
                    ))}
                  </div>
                )}
                {f.kind === "unknown_codes" && (
                  <div className="mt-3 flex flex-wrap gap-1.5">
                    {f.items.map((it) => (
                      <span key={String(it.code)} className="rounded-full bg-sunken px-2.5 py-0.5 text-[12.5px] text-primary">
                        <strong>{String(it.code)}</strong> · {formatNumber(Number(it.stops))}× · {formatNumber(Number(it.minutes), { digits: 0 })} {tx("min", "dəq")}
                      </span>
                    ))}
                  </div>
                )}
                {f.kind === "stock_vs_orders" && (
                  <p className="mt-3 text-[13.5px] text-secondary">
                    {tx("In stock", "Anbarda")} <strong className="text-primary tnum">{formatNumber(Number(f.items[0]?.on_hand))}</strong> · {tx("minimum", "minimum")} <strong className="text-primary tnum">{formatNumber(Number(f.items[0]?.minimum))}</strong>
                  </p>
                )}

                <div className="mt-auto flex flex-wrap gap-2 pt-4">
                  {f.records.length > 0 && (
                    <button type="button" onClick={() => ev.openRecords(f.records)} className="inline-flex h-9 items-center gap-1.5 rounded-xl border border-line-subtle px-3 text-[13px] font-semibold text-secondary hover:text-primary">
                      <Icon name="paperclip" size={13} />{tx("Proof", "Sübut")}
                    </button>
                  )}
                  {f.doc?.doc_id && (
                    <button type="button" onClick={() => ev.openDocument(f.doc!.doc_id!, f.doc!.page ?? 1, f.doc!.file ?? undefined)} className="inline-flex h-9 items-center gap-1.5 rounded-xl border border-line-subtle px-3 text-[13px] font-semibold text-secondary hover:text-primary">
                      <Icon name="fileText" size={13} />{tx("Document", "Sənəd")}
                    </button>
                  )}
                  {f.question ? (
                    <Link href={`/copilot?q=${encodeURIComponent(lang === "az" ? f.question.az : f.question.en)}&run=1`} className={cn("group/a ml-auto inline-flex h-9 items-center gap-1.5 rounded-xl bg-accent-subtle px-3 text-[13px] font-semibold text-accent-fg hover:bg-accent-fill hover:text-accent-on")}>
                      <Icon name="sparkle" size={13} />{tx("Investigate", "Araşdır")}<Icon name="arrowRight" size={13} className="transition-transform group-hover/a:translate-x-0.5" />
                    </Link>
                  ) : f.action === "data_review" ? (
                    <Link href="/data" className="ml-auto inline-flex h-9 items-center gap-1.5 rounded-xl bg-accent-subtle px-3 text-[13px] font-semibold text-accent-fg hover:bg-accent-fill hover:text-accent-on">
                      {tx("Review on the Data page", "Data səhifəsində bax")}<Icon name="arrowRight" size={13} />
                    </Link>
                  ) : null}
                </div>
              </section>
            );
          })}
        </div>
      )}
    </>
  );
}
