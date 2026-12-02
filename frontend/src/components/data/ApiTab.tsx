"use client";

/**
 * Integration API: other systems (ERP, MES, BI, portals, bots) ask questions and read answers over REST with an
 * API key. Keys are shown once, stored hashed, revocable; the API is read-only and audited.
 */
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, API_BASE } from "@/lib/api/client";
import { Icon, IconTile } from "@/components/ui/Icon";
import { ErrorState, InlineLoading } from "@/components/ui/States";
import { formatTs } from "@/lib/format";
import { useTx } from "@/lib/i18n";
import { cn } from "@/lib/cn";

type Key = { id: string; name: string; prefix: string; created_at: string; last_used: string | null; uses: number; revoked_at: string | null; allow_ai: boolean };

function Copy({ text }: { text: string }) {
  const tx = useTx();
  const [ok, setOk] = useState(false);
  return (
    <button type="button" onClick={() => { void navigator.clipboard?.writeText(text); setOk(true); setTimeout(() => setOk(false), 1500); }}
      className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-line-subtle px-2.5 text-[12.5px] text-secondary hover:text-primary">
      <Icon name={ok ? "check" : "copy"} size={13} />{ok ? tx("Copied", "Kopyalandı") : tx("Copy", "Kopyala")}
    </button>
  );
}

export function ApiTab() {
  const tx = useTx();
  const qc = useQueryClient();
  const keys = useQuery({ queryKey: ["api-keys"], queryFn: ({ signal }) => api<{ keys: Key[]; rate_limit_per_minute: number }>("/api/integration/keys", { signal }) });
  const [name, setName] = useState("");
  const [allowAi, setAllowAi] = useState(false);
  const [fresh, setFresh] = useState<string | null>(null);
  const [lang, setLang] = useState<"curl" | "python" | "js">("curl");
  const create = useMutation({
    mutationFn: () => api<Key & { key: string }>("/api/integration/keys", { method: "POST", body: { name: name.trim(), allow_ai: allowAi } }),
    onSuccess: (k) => { setFresh(k.key); setName(""); void qc.invalidateQueries({ queryKey: ["api-keys"] }); },
  });
  const revoke = useMutation({
    mutationFn: (id: string) => api(`/api/integration/keys/${id}/revoke`, { method: "POST" }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["api-keys"] }),
  });
  const base = (API_BASE || (typeof window !== "undefined" ? window.location.origin : "")) + "/api/v1";
  const k = fresh ?? "<API_KEY>";
  const q = "Keçən ay satışlarımız düşdümü?";
  const samples = {
    curl: `curl -X POST ${base}/ask \\\n  -H "Authorization: Bearer ${k}" \\\n  -H "Content-Type: application/json" \\\n  -d '{"question": "${q}"}'`,
    python: `import requests\n\nr = requests.post(\n    "${base}/ask",\n    headers={"Authorization": "Bearer ${k}"},\n    json={"question": "${q}"},\n    timeout=120,\n)\nanswer = r.json()\nprint(answer["headline"])\nfor f in answer["findings"]:\n    print("-", f["text"])`,
    js: `const r = await fetch("${base}/ask", {\n  method: "POST",\n  headers: { "Authorization": "Bearer ${k}", "Content-Type": "application/json" },\n  body: JSON.stringify({ question: "${q}" }),\n});\nconst answer = await r.json();\nconsole.log(answer.headline);`,
  };
  const input = "h-11 rounded-xl border border-line bg-surface px-3.5 text-[14.5px] text-primary placeholder:text-muted";

  return (
    <div className="mx-4 mt-5 space-y-5 pb-10 md:mx-6">
      <div className="nx-anim flex items-start gap-3 rounded-2xl bg-accent-subtle px-5 py-4 text-[14.5px] leading-6 text-primary">
        <IconTile name="link" tone="blue" size={36} />
        <p>{tx(
          "Other systems (ERP, MES, BI dashboards, portals, chat bots) can ask questions and receive verified answers as JSON. Read-only: callers cannot change any data. Every call is recorded in the audit log.",
          "Digər sistemlər (ERP, MES, BI panelləri, portallar, çat-botlar) sual göndərib təsdiqlənmiş cavabı JSON kimi ala bilər. Yalnız oxuma: çağıran sistem heç bir datanı dəyişə bilməz. Hər çağırış audit jurnalına yazılır.",
        )}</p>
      </div>

      <section className="nx-card nx-anim p-6">
        <h2 className="text-[19px] font-semibold text-primary">{tx("API keys", "API açarları")}</h2>
        <form className="mt-3 flex flex-wrap items-center gap-2" onSubmit={(e) => { e.preventDefault(); if (name.trim().length >= 2) create.mutate(); }}>
          <input className={cn(input, "min-w-[14rem] flex-1")} placeholder={tx("Which system? e.g. SAP portal, Power BI", "Hansı sistem? məs. SAP portal, Power BI")} value={name} onChange={(e) => setName(e.target.value)} />
          <label className="flex cursor-pointer items-center gap-2 text-[13.5px] text-secondary">
            <input type="checkbox" checked={allowAi} onChange={(e) => setAllowAi(e.target.checked)} className="h-4 w-4" />{tx("allow AI mode (uses credits)", "AI rejiminə icazə (kredit xərcləyir)")}
          </label>
          <button type="submit" disabled={name.trim().length < 2 || create.isPending}
            className="inline-flex h-11 items-center gap-2 rounded-xl bg-accent-fill px-4 text-[14px] font-semibold text-accent-on hover:bg-accent-hover disabled:opacity-50">
            <Icon name="plus" size={15} />{tx("Create key", "Açar yarat")}
          </button>
        </form>
        {create.isError && <div className="mt-3"><ErrorState error={create.error} /></div>}
        {fresh && (
          <div className="nx-anim mt-4 rounded-xl border border-[#f59e0b]/40 bg-[#f59e0b]/10 p-4">
            <p className="text-[13.5px] font-semibold text-primary">{tx("Copy the key now — it is shown only once.", "Açarı indi kopyalayın — yalnız bir dəfə göstərilir.")}</p>
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <code className="min-w-0 flex-1 break-all rounded-lg bg-surface px-3 py-2 font-mono text-[13px] text-primary ring-1 ring-line-subtle">{fresh}</code>
              <Copy text={fresh} />
            </div>
          </div>
        )}
        {keys.isLoading && <div className="mt-3"><InlineLoading label={tx("Loading…", "Yüklənir…")} /></div>}
        {(keys.data?.keys?.length ?? 0) > 0 && (
          <ul className="mt-4 divide-y divide-line-subtle rounded-xl border border-line-subtle">
            {keys.data!.keys.slice().reverse().map((x) => (
              <li key={x.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 px-4 py-3">
                <span className="min-w-0 flex-1">
                  <span className={cn("block text-[15px] font-semibold", x.revoked_at ? "text-muted line-through" : "text-primary")}>{x.name}</span>
                  <span className="block text-[12.5px] text-muted">
                    <code className="font-mono">{x.prefix}</code> · {tx("created", "yaradılıb")} {formatTs(x.created_at)} · {x.uses} {tx("calls", "çağırış")}
                    {x.last_used ? ` · ${tx("last", "son")} ${formatTs(x.last_used)}` : ""}{x.allow_ai ? " · AI" : ""}
                  </span>
                </span>
                {x.revoked_at ? (
                  <span className="text-[12.5px] text-muted">{tx("revoked", "ləğv edilib")}</span>
                ) : (
                  <button type="button" onClick={() => revoke.mutate(x.id)} className="inline-flex h-9 items-center gap-1.5 rounded-full border border-line-subtle px-3 text-[13px] text-secondary hover:text-primary">
                    <Icon name="close" size={13} />{tx("Revoke", "Ləğv et")}
                  </button>
                )}
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="nx-card nx-anim p-6">
        <h2 className="text-[19px] font-semibold text-primary">{tx("How to connect", "Necə qoşulmaq")}</h2>
        <div className="mt-3 grid gap-2 text-[14px] text-primary md:grid-cols-3">
          {[["POST", "/api/v1/ask", tx("ask a question → verified answer (JSON)", "sual → təsdiqlənmiş cavab (JSON)")],
            ["GET", "/api/v1/answers/{id}", tx("read a saved answer", "saxlanılmış cavabı oxu")],
            ["GET", "/api/v1/health", tx("check the connection and key", "qoşulmanı və açarı yoxla")]].map(([m, p, d]) => (
            <div key={p} className="rounded-xl border border-line-subtle p-3">
              <span className={cn("mr-2 rounded-md px-1.5 py-0.5 font-mono text-[11.5px] font-bold", m === "POST" ? "bg-[#2563eb]/10 text-[#1d4ed8]" : "bg-[#10b981]/10 text-[#047857]")}>{m}</span>
              <code className="font-mono text-[13px]">{p}</code>
              <p className="mt-1 text-[13px] text-secondary">{d}</p>
            </div>
          ))}
        </div>
        <div className="mt-4 flex items-center gap-1 rounded-xl bg-sunken p-1 text-[13px]" role="tablist">
          {(["curl", "python", "js"] as const).map((l) => (
            <button key={l} type="button" onClick={() => setLang(l)} aria-pressed={lang === l}
              className={cn("rounded-lg px-3 py-1.5 font-medium", lang === l ? "bg-accent-fill text-accent-on" : "text-secondary hover:text-primary")}>
              {l === "curl" ? "cURL" : l === "python" ? "Python" : "JavaScript"}
            </button>
          ))}
          <span className="ml-auto"><Copy text={samples[lang]} /></span>
        </div>
        <pre className="mt-2 max-h-80 overflow-auto rounded-xl bg-[#0f172a] p-4 font-mono text-[12.5px] leading-5 text-[#e2e8f0]">{samples[lang]}</pre>
        <ul className="mt-4 space-y-1.5 text-[13.5px] text-secondary">
          <li><Icon name="info" size={14} className="mr-1.5 inline text-accent-fg" />{tx("Reply fields: headline, findings (with sources), methodology, filters, verification, answer_url.", "Cavab sahələri: headline, findings (mənbələri ilə), methodology, filters, verification, answer_url.")}</li>
          <li><Icon name="shield" size={14} className="mr-1.5 inline text-accent-fg" />{tx(`Limit: ${keys.data?.rate_limit_per_minute ?? 30} requests per minute per key. Mode "standard" has no AI cost; "ai" only for keys allowed to.`, `Limit: hər açar üçün dəqiqədə ${keys.data?.rate_limit_per_minute ?? 30} sorğu. "standard" rejimi AI xərci tələb etmir; "ai" yalnız icazəli açarlar üçün.`)}</li>
          <li><Icon name="document" size={14} className="mr-1.5 inline text-accent-fg" /><a href={`${API_BASE}/api/docs`} target="_blank" rel="noreferrer" className="font-semibold text-accent-fg hover:underline">{tx("Full API reference (OpenAPI)", "Tam API sənədi (OpenAPI)")}</a></li>
        </ul>
      </section>
    </div>
  );
}
