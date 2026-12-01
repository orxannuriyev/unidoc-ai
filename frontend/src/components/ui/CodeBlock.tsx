"use client";
/** SqlBlock / FormulaBlock (DESIGN §9): read-only, mono, sunken background, copy, long query collapse. */
import { useState } from "react";
import { cn } from "@/lib/cn";
import { IconButton } from "./Button";

function useCopy() {
  const [copied, setCopied] = useState(false);
  const copy = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      /* clipboard blocked: nothing to do */
    }
  };
  return { copied, copy };
}

/** Light SQL formatting: newline before major clauses. Purely visual; the executed text is unchanged. */
export function prettySql(sql: string): string {
  if (sql.includes("\n")) return sql.trim();
  return sql
    .replace(/\s+/g, " ")
    .replace(/\s+(FROM|WHERE|GROUP BY|ORDER BY|HAVING|LIMIT|LEFT JOIN|RIGHT JOIN|INNER JOIN|JOIN|UNION ALL|UNION|WITH)\b/gi, "\n$1")
    .trim();
}

export function SqlBlock({ sql, className, maxLines = 14 }: { sql: string; className?: string; maxLines?: number }) {
  const text = prettySql(sql);
  const lines = text.split("\n").length;
  const [expanded, setExpanded] = useState(false);
  const { copied, copy } = useCopy();
  const collapsible = lines > maxLines;
  return (
    <div className={cn("relative border border-line-subtle bg-sunken", className)}>
      <div className="absolute right-1 top-1 flex items-center gap-1">
        {copied ? <span className="text-meta text-muted" role="status">Copied</span> : null}
        <IconButton icon="copy" label="Copy SQL" size="sm" onClick={() => copy(sql)} />
      </div>
      <pre
        className="font-mono text-code text-primary p-3 pr-10 overflow-x-auto whitespace-pre"
        style={collapsible && !expanded ? { maxHeight: `${maxLines * 20 + 24}px`, overflow: "hidden" } : undefined}
      >
        <code>{text}</code>
      </pre>
      {collapsible ? (
        <button type="button" className="w-full h-7 border-t border-line-subtle text-meta text-accent-fg hover:bg-hover" onClick={() => setExpanded((e) => !e)}>
          {expanded ? "Collapse query" : `Show all ${lines} lines`}
        </button>
      ) : null}
    </div>
  );
}

export function FormulaBlock({ formula, className }: { formula: string; className?: string }) {
  return <pre className={cn("font-mono text-code text-primary bg-sunken border border-line-subtle p-2 whitespace-pre-wrap break-words", className)}>{formula}</pre>;
}
