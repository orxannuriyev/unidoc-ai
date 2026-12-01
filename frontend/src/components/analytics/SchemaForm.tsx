"use client";

/**
 * Renders a form from a backend tool's JSON schema (pydantic model_json_schema), so every analytics tool is
 * runnable with its real, validated parameters without hand-written forms. Supported: integer/number/string/
 * boolean, enums, nullable scalars, nullable string arrays (comma-separated), date-time strings.
 */
import { useMemo } from "react";
import { Checkbox, Field, Input, Select } from "@/components/ui/Field";
import { PARAM_AZ } from "@/lib/i18n";
import { usePreferences } from "@/components/shell/Preferences";

export type JsonSchema = {
  type?: string;
  title?: string;
  description?: string;
  default?: unknown;
  enum?: string[];
  format?: string;
  minimum?: number;
  maximum?: number;
  anyOf?: JsonSchema[];
  items?: JsonSchema;
  properties?: Record<string, JsonSchema>;
  $ref?: string;
};

type Kind = "int" | "num" | "str" | "bool" | "enum" | "list" | "datetime" | "unsupported";

function resolve(s: JsonSchema): { kind: Kind; schema: JsonSchema } {
  const inner = s.anyOf?.find((x) => x.type !== "null") ?? s;
  if (inner.$ref || inner.type === "object") return { kind: "unsupported", schema: inner };
  if (inner.enum) return { kind: "enum", schema: inner };
  if (inner.type === "array") return inner.items?.type === "string" || !inner.items?.type ? { kind: "list", schema: inner } : { kind: "unsupported", schema: inner };
  if (inner.type === "integer") return { kind: "int", schema: inner };
  if (inner.type === "number") return { kind: "num", schema: inner };
  if (inner.type === "boolean") return { kind: "bool", schema: inner };
  if (inner.type === "string") return { kind: inner.format === "date-time" || inner.format === "date" ? "datetime" : "str", schema: inner };
  return { kind: "unsupported", schema: inner };
}

/** Form state is kept as strings/booleans; `toParams` converts it to typed JSON (empty → omitted). */
export type FormState = Record<string, string | boolean>;

export function initialState(schema: JsonSchema, overrides: Record<string, unknown> = {}): FormState {
  const st: FormState = {};
  for (const [k, s] of Object.entries(schema.properties ?? {})) {
    const v = k in overrides ? overrides[k] : s.default;
    const { kind } = resolve(s);
    if (kind === "bool") st[k] = Boolean(v);
    else if (Array.isArray(v)) st[k] = v.join(", ");
    else st[k] = v == null ? "" : String(v);
  }
  return st;
}

export function toParams(schema: JsonSchema, st: FormState): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [k, s] of Object.entries(schema.properties ?? {})) {
    const { kind } = resolve(s);
    const v = st[k];
    if (kind === "unsupported") continue;
    if (kind === "bool") {
      out[k] = Boolean(v);
      continue;
    }
    const str = String(v ?? "").trim();
    if (!str) continue;
    if (kind === "int") out[k] = parseInt(str, 10);
    else if (kind === "num") out[k] = Number(str.replace(",", "."));
    else if (kind === "list") out[k] = str.split(",").map((x) => x.trim()).filter(Boolean);
    else out[k] = str;
  }
  return out;
}

export function SchemaForm({
  schema,
  state,
  onChange,
  fields,
  hide = [],
}: {
  schema: JsonSchema;
  state: FormState;
  onChange: (s: FormState) => void;
  /** optional ordering / subset of fields to show first */
  fields?: string[];
  hide?: string[];
}) {
  const { lang } = usePreferences();
  const props = useMemo(() => schema.properties ?? {}, [schema]);
  const { main, advanced } = useMemo(() => {
    const all = Object.keys(props).filter((k) => !hide.includes(k) && resolve(props[k]!).kind !== "unsupported");
    const wanted = (fields ?? []).filter((f) => all.includes(f));
    const main = wanted.length ? wanted : all.slice(0, 4);
    return { main, advanced: all.filter((k) => !main.includes(k)) };
  }, [props, fields, hide]);
  const set = (k: string, v: string | boolean) => onChange({ ...state, [k]: v });
  const renderField = (k: string) => {
        const s = props[k]!;
        const { kind, schema: inner } = resolve(s);
        if (kind === "unsupported") return null;
        const label = lang === "az" ? PARAM_AZ[k] ?? s.title ?? k : s.title ?? k;
        const hint = [lang === "az" ? null : s.description, inner.minimum != null || inner.maximum != null ? `${lang === "az" ? "aralıq" : "range"} ${inner.minimum ?? "…"}–${inner.maximum ?? "…"}` : null, kind === "list" ? (lang === "az" ? "vergüllə ayırın" : "comma-separated") : null]
          .filter(Boolean)
          .join(" · ");
        if (kind === "bool") return <Checkbox key={k} label={label} checked={Boolean(state[k])} onChange={(e) => set(k, e.target.checked)} />;
        return (
          <Field key={k} label={label} hint={hint || undefined} htmlFor={`sf-${k}`}>
            {kind === "enum" ? (
              <Select id={`sf-${k}`} value={String(state[k] ?? "")} onChange={(e) => set(k, e.target.value)}>
                {!s.default && <option value="">—</option>}
                {inner.enum!.map((o) => (
                  <option key={o} value={o}>{o}</option>
                ))}
              </Select>
            ) : (
              <Input
                id={`sf-${k}`}
                value={String(state[k] ?? "")}
                type={kind === "int" || kind === "num" ? "number" : "text"}
                inputMode={kind === "int" || kind === "num" ? "decimal" : undefined}
                min={inner.minimum}
                max={inner.maximum}
                placeholder={kind === "datetime" ? (lang === "az" ? "İİİİ-AA-GG" : "YYYY-MM-DD") : kind === "list" ? (lang === "az" ? "məs. ID-1, ID-2" : "e.g. ID-1, ID-2") : undefined}
                onChange={(e) => set(k, e.target.value)}
              />
            )}
          </Field>
        );
  };
  const grid = "grid grid-cols-1 gap-x-4 gap-y-3 sm:grid-cols-2 xl:grid-cols-3";
  return (
    <div>
      <div className={grid}>{main.map(renderField)}</div>
      {advanced.length > 0 && (
        <details className="mt-4 rounded-lg border border-line-subtle bg-sunken/60 px-4 py-2">
          <summary className="cursor-pointer text-label text-secondary">{lang === "az" ? `Ətraflı parametrlər (${advanced.length})` : `Advanced settings (${advanced.length})`}</summary>
          <div className={`${grid} mt-3 pb-2`}>{advanced.map(renderField)}</div>
        </details>
      )}
    </div>
  );
}
