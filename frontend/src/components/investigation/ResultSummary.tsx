"use client";

/**
 * Readable result: the answer markdown is parsed into sections; each section shows its key points
 * (first 3, rest on demand), evidence chips are collapsed into one "N sources" toggle per point,
 * basis prefixes ("Documented:", "Temporal precedence…") become small tags, long quotes are shortened.
 */
import { Icon, IconTile, type IconName, type IconTone } from "@/components/ui/Icon";
import { useState } from "react";
import { CitationList } from "@/components/evidence/CitationChip";
import { useTx } from "@/lib/i18n";
import { cn } from "@/lib/cn";

type Basis = "documented" | "temporal" | "statistical" | null;
type Point = { text: string; cites: string[]; basis: Basis };
type Section = { title: string; points: Point[] };

const SKIP = /recommend|tövsiyə|uncertain|qeyri-müəyyən|data gaps|məlumat boşluq/i;

function icon(title: string): [IconName, IconTone] {
  const t = title.toLowerCase();
  if (/happen|baş verdi/.test(t)) return ["search", "blue"];
  if (/^why|niyə/.test(t)) return ["target", "amber"];
  if (/affect|təsirlən/.test(t)) return ["link", "violet"];
  if (/impact|təsir/.test(t)) return ["coins", "green"];
  if (/next|sonra/.test(t)) return ["arrowRight", "cyan"];
  return ["info", "slate"];
}

function parsePoint(raw: string): Point {
  const cites = Array.from(raw.matchAll(/\[((?:E\d+\s*[,;]?\s*)+)\]/g)).flatMap((m) => m[1]!.match(/E\d+/g) ?? []);
  let text = raw.replace(/\s*\[(?:E\d+\s*[,;]?\s*)+\]/g, "").trim();
  let basis: Basis = null;
  const rules: [RegExp, Basis][] = [
    [/^\*?(Documented|Sənədləşdirilib|Sənədləşdirilmiş):\*?\s*/i, "documented"],
    [/^\*?(Temporal precedence[^:]*|Zaman ardıcıllığı[^:]*|Zamanca əvvəl[^:]*):\*?\s*/i, "temporal"],
    [/^\*?(Statistical association[^:]*|Statistik əlaqə[^:]*):\*?\s*/i, "statistical"],
  ];
  for (const [re, b] of rules) {
    if (re.test(text)) {
      text = text.replace(re, "");
      basis = b;
      break;
    }
  }
  text = text.replace(/\*\*/g, "").replace(/(^|\s)\*([^*]+)\*/g, "$1$2");
  if (text.length > 230) text = `${text.slice(0, 210).trimEnd()}…`;
  return { text, cites: Array.from(new Set(cites)), basis };
}

export function parseAnswer(md: string): { headline: Point | null; sections: Section[] } {
  const lines = md.replace(/\r\n/g, "\n").split("\n");
  let headline: Point | null = null;
  const sections: Section[] = [];
  let cur: Section | null = null;
  for (const line of lines) {
    const l = line.trim();
    if (!l) continue;
    const h = /^#{1,4}\s+(.*)$/.exec(l);
    if (h) {
      cur = { title: h[1]!.trim(), points: [] };
      sections.push(cur);
      continue;
    }
    if (!cur && !headline && /^\*\*.+/.test(l)) {
      headline = parsePoint(l);
      continue;
    }
    const b = /^[-*•]\s+(.*)$/.exec(l);
    const p = parsePoint(b ? b[1]! : l);
    if (!cur) {
      cur = { title: "", points: [] };
      sections.push(cur);
    }
    if (p.text) cur.points.push(p);
  }
  return { headline, sections: sections.filter((s) => s.points.length && !SKIP.test(s.title)) };
}

function BasisTag({ basis }: { basis: Basis }) {
  const tx = useTx();
  if (!basis) return null;
  const m = {
    documented: { t: tx("Documented", "Sənədləşdirilib"), c: "bg-[#DCFCE7] text-[#15803D]", i: "fileText" as IconName },
    temporal: { t: tx("Preceded in time", "Əvvəl baş verib"), c: "bg-[#FEF3C7] text-[#B45309]", i: "clock" as IconName },
    statistical: { t: tx("Association", "Statistik əlaqə"), c: "bg-[#EDE9FE] text-[#6D28D9]", i: "activity" as IconName },
  }[basis];
  return <span className={cn("mr-2 inline-flex items-center gap-1 rounded-full px-2 py-0.5 align-middle text-[12px] font-semibold", m.c)}><Icon name={m.i} size={12} strokeWidth={2} /> {m.t}</span>;
}

function PointLine({ p }: { p: Point }) {
  const tx = useTx();
  const [open, setOpen] = useState(false);
  return (
    <li className="py-1.5">
      <p className="text-[16px] leading-7 text-primary">
        <BasisTag basis={p.basis} />
        {p.text}
        {p.cites.length > 0 && (
          <button
            type="button"
            onClick={() => setOpen((o) => !o)}
            aria-expanded={open}
            className="ml-2 inline-flex items-center gap-1 rounded-full bg-accent-subtle px-2 py-0.5 align-middle text-[12px] font-semibold text-accent-fg hover:bg-[var(--nx-accent-fill)] hover:text-white"
          >
            <Icon name="paperclip" size={12} strokeWidth={2} /> {p.cites.length} {tx(p.cites.length === 1 ? "source" : "sources", "mənbə")}
          </button>
        )}
      </p>
      {open && <CitationList ids={p.cites} className="mt-1.5" />}
    </li>
  );
}

function SectionBlock({ s }: { s: Section }) {
  const tx = useTx();
  const [all, setAll] = useState(false);
  const shown = all ? s.points : s.points.slice(0, 3);
  return (
    <section className="flex gap-4">
      <IconTile name={icon(s.title)[0]} tone={icon(s.title)[1]} size={38} className="mt-0.5" />
      <div className="min-w-0 flex-1">
        {s.title && <h4 className="text-[15px] font-semibold uppercase tracking-wide text-secondary">{s.title}</h4>}
        <ul className="mt-1">{shown.map((p, i) => <PointLine key={i} p={p} />)}</ul>
        {s.points.length > 3 && (
          <button type="button" onClick={() => setAll((a) => !a)} className="mt-1 text-[14px] font-semibold text-accent-fg hover:underline">
            {all ? tx("Show less", "Az göstər") : tx(`+${s.points.length - 3} more`, `+${s.points.length - 3} daha`)}
          </button>
        )}
      </div>
    </section>
  );
}

export function ResultSummary({ markdown }: { markdown: string }) {
  const { headline, sections } = parseAnswer(markdown);
  return (
    <div className="space-y-6">
      {headline && (
        <div className="rounded-2xl bg-surface px-5 py-4 shadow-[0_1px_6px_rgba(15,29,49,0.06)]">
          <PointLineHeadline p={headline} />
        </div>
      )}
      {sections.map((s, i) => <SectionBlock key={i} s={s} />)}
    </div>
  );
}

function PointLineHeadline({ p }: { p: Point }) {
  const tx = useTx();
  const [open, setOpen] = useState(false);
  return (
    <>
      <p className="text-[19px] font-semibold leading-8 text-primary">{p.text}</p>
      {p.cites.length > 0 && (
        <button type="button" onClick={() => setOpen((o) => !o)} className="mt-2 inline-flex items-center gap-1 rounded-full bg-accent-subtle px-2.5 py-0.5 text-[12px] font-semibold text-accent-fg">
          <Icon name="paperclip" size={12} strokeWidth={2} /> {p.cites.length} {tx(p.cites.length === 1 ? "source" : "sources", "mənbə")}
        </button>
      )}
      {open && <CitationList ids={p.cites} className="mt-1.5" />}
    </>
  );
}
