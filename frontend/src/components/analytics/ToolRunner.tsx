"use client";

import { useMemo, useState } from "react";
import { useTools } from "@/lib/api/hooks";
import { runAnalytics, type AnalyticsResult } from "@/lib/api/endpoints";
import type { AnalyticsToolName } from "@/lib/api/types";
import { Button } from "@/components/ui/Button";
import { ErrorState, InlineLoading } from "@/components/ui/States";
import { SchemaForm, initialState, toParams, type FormState, type JsonSchema } from "./SchemaForm";
import { ToolResultView } from "./ToolResultView";
import { useT, useTx } from "@/lib/i18n";

/** Runs one registered analytics tool with a schema-generated form. Results are real backend computations. */
export function ToolRunner({
  tool,
  intro,
  defaults = {},
  fields,
  hide = ["language", "use_cache"],
}: {
  tool: AnalyticsToolName;
  intro?: string;
  defaults?: Record<string, unknown>;
  fields?: string[];
  hide?: string[];
}) {
  const tx = useTx();
  const { lang } = useT();
  const tools = useTools();
  const spec = useMemo(() => {
    const list = (tools.data as { tools?: { name: string; description?: string; parameters?: JsonSchema }[] } | undefined)?.tools ?? [];
    return list.find((t) => t.name === tool);
  }, [tools.data, tool]);
  const schema = spec?.parameters ?? null;
  const [edited, setState] = useState<FormState | null>(null);
  const [result, setResult] = useState<AnalyticsResult | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [busy, setBusy] = useState(false);


  // parent remounts the runner per tool (key), so defaults are computed once from the schema
  const state: FormState = edited ?? (schema ? initialState(schema, defaults) : {});

  const run = async () => {
    if (!schema) return;
    setBusy(true);
    setError(null);
    try {
      const params = toParams(schema, state);
      if (schema.properties?.language) params.language = lang; // tools that narrate answer in the UI language
      setResult(await runAnalytics(tool, params));
    } catch (e) {
      setError(e);
    } finally {
      setBusy(false);
    }
  };

  if (tools.isError) return <ErrorState error={tools.error} onRetry={() => void tools.refetch()} />;
  if (!schema) return <div className="p-4"><InlineLoading label={tx("Loading…", "Yüklənir…")} /></div>;
  return (
    <div>
      <form
        className="nx-card nx-anim mx-4 mt-4 p-5 md:mx-6"
        onSubmit={(e) => {
          e.preventDefault();
          void run();
        }}
      >
        <p className="mb-3 max-w-3xl text-body text-secondary">{intro ?? spec?.description}</p>
        <SchemaForm schema={schema} state={state} onChange={setState} fields={fields} hide={hide} />
        <div className="mt-3 flex items-center gap-2">
          <Button type="submit" variant="primary" loading={busy}>{tx("Run", "İşə sal")}</Button>
          {busy && <span className="text-meta text-muted">{tx("Calculating on your current data…", "Cari datanız üzərində hesablanır…")}</span>}
        </div>
      </form>
      {error != null && <ErrorState error={error} onRetry={() => void run()} />}
      {result && <ToolResultView result={result} />}
    </div>
  );
}
