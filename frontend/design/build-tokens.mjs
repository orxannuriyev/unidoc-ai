#!/usr/bin/env node
/**
 * NexusFactory AI — design-token build + contrast gate.
 *
 *   node frontend/design/build-tokens.mjs           # regenerate tokens.css + tailwind-theme.css, then gate
 *   node frontend/design/build-tokens.mjs --check   # gate only (CI); exits 1 on any failing pair
 *
 * tokens.json is the single source of truth. This script has no dependencies.
 * The contrast gate uses the WCAG 2.x relative-luminance ratio:
 *   text roles  >= 4.5:1  (WCAG 1.4.3 AA, normal text)
 *   non-text UI >= 3:1    (WCAG 1.4.11: control boundaries, focus ring, glyph fills, chart marks)
 */
import { readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const tokens = JSON.parse(readFileSync(join(HERE, "tokens.json"), "utf8"));
const P = tokens.meta.cssPrefix;
const CHECK_ONLY = process.argv.includes("--check");

// ---------------------------------------------------------------- helpers
/** Flatten {a:{b:{$value:x}}} -> {"a-b": x}. Keys starting with "$" are metadata. */
function flatten(obj, prefix = "", out = {}) {
  for (const [k, v] of Object.entries(obj)) {
    if (k.startsWith("$")) continue;
    const key = prefix ? `${prefix}-${k}` : k;
    if (v && typeof v === "object" && "$value" in v) out[key] = v.$value;
    else if (v && typeof v === "object" && !Array.isArray(v)) flatten(v, key, out);
    else out[key] = v;
  }
  return out;
}
const toLin = (c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
function luminance(hex) {
  const h = hex.replace("#", "");
  const [r, g, b] = [0, 2, 4].map((i) => toLin(parseInt(h.slice(i, i + 2), 16) / 255));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}
export function contrast(a, b) {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

const modes = { light: flatten(tokens.color.light), dark: flatten(tokens.color.dark) };

// ---------------------------------------------------------------- contrast gate
/** [foreground role, [background roles], minimum ratio, why] */
const TEXT = 4.5, UI = 3.0;
const BGS_ALL = ["bg-canvas", "bg-surface", "bg-raised", "bg-sunken", "bg-hover", "bg-selected"];
const RULES = [
  ["text-primary", BGS_ALL, TEXT, "body text"],
  ["text-secondary", BGS_ALL, TEXT, "secondary text"],
  ["text-muted", BGS_ALL, TEXT, "meta text"],
  ["accent-fg", ["bg-canvas", "bg-surface", "bg-raised", "bg-sunken", "bg-hover"], TEXT, "links / active nav"],
  ["accent-on", ["accent-fill", "accent-hover"], TEXT, "primary button label"],
  ["accent-fill", ["bg-canvas", "bg-surface", "bg-raised", "bg-sunken"], UI, "focus ring / selection outline"],
  ["border-strong", ["bg-canvas", "bg-surface", "bg-raised", "bg-sunken"], UI, "control boundary"],
  ["viz-cursor", ["bg-surface"], UI, "time cursor"],
  ["viz-axis", ["bg-surface"], UI, "axis line"],
];
for (const fam of ["severity", "evidence"]) {
  for (const name of Object.keys(tokens.color.light[fam])) {
    const r = `${fam}-${name}`;
    RULES.push([`${r}-fg`, ["bg-surface", "bg-canvas", "bg-raised", `${r}-subtle`], TEXT, `${fam} text / chip label`]);
    RULES.push([`${r}-on`, [`${r}-fill`], TEXT, `${fam} text on solid fill`]);
    RULES.push([`${r}-glyph`, ["bg-surface", "bg-canvas", "bg-raised", "bg-sunken"], UI, `${fam} glyph shape / stroke (sole indicator)`]);
  }
}

const failures = [];
const rows = [];
for (const [mode, t] of Object.entries(modes)) {
  for (const [fg, bgs, min, why] of RULES) {
    for (const bg of bgs) {
      if (!(fg in t) || !(bg in t)) { failures.push(`${mode}: missing token ${fg} or ${bg}`); continue; }
      const ratio = contrast(t[fg], t[bg]);
      const ok = ratio >= min;
      rows.push({ mode, fg, bg, ratio: +ratio.toFixed(2), min, ok, why });
      if (!ok) failures.push(`${mode}: ${fg} ${t[fg]} on ${bg} ${t[bg]} = ${ratio.toFixed(2)} < ${min} (${why})`);
    }
  }
  // chart marks vs surface
  const surf = t["bg-surface"];
  for (const s of tokens.dataviz.categorical) {
    const ratio = contrast(s[mode], surf);
    rows.push({ mode, fg: `viz-cat-${s.slot}`, bg: "bg-surface", ratio: +ratio.toFixed(2), min: UI, ok: ratio >= UI, why: "chart mark" });
    if (ratio < UI) failures.push(`${mode}: viz-cat-${s.slot} ${s[mode]} on surface = ${ratio.toFixed(2)} < 3`);
  }
}

// ---------------------------------------------------------------- emit CSS
function colorVars(mode) {
  const t = modes[mode];
  const lines = Object.entries(t).map(([k, v]) => `  --${P}-${k}: ${v};`);
  tokens.dataviz.categorical.forEach((s) => lines.push(`  --${P}-viz-cat-${s.slot}: ${s[mode]}; /* ${s.name} */`));
  tokens.dataviz.sequential[mode].forEach((c, i) => lines.push(`  --${P}-viz-seq-${i + 1}: ${c};`));
  tokens.dataviz.diverging[mode].forEach((c, i) => lines.push(`  --${P}-viz-div-${i - 4}: ${c};`.replace("div--", "div-n")));
  Object.entries(tokens.elevation[mode]).forEach(([k, v]) => lines.push(`  --${P}-elevation-${k}: ${v};`));
  return lines.join("\n");
}
function staticVars() {
  const L = [];
  const ty = tokens.typography;
  L.push(`  --${P}-font-sans: ${ty.family.sans.$value};`);
  L.push(`  --${P}-font-mono: ${ty.family.mono.$value};`);
  for (const [k, v] of Object.entries(ty.size)) if (!k.startsWith("$")) L.push(`  --${P}-size-${k}: ${v.$value};`);
  for (const [role, r] of Object.entries(ty.role)) {
    L.push(`  --${P}-type-${role}-size: ${r.size};`);
    L.push(`  --${P}-type-${role}-line: ${r.line};`);
    L.push(`  --${P}-type-${role}-weight: ${r.weight};`);
    if (r.width) L.push(`  --${P}-type-${role}-width: ${r.width};`);
    if (r.tracking) L.push(`  --${P}-type-${role}-tracking: ${r.tracking};`);
  }
  for (const [k, v] of Object.entries(tokens.space)) if (!k.startsWith("$")) L.push(`  --${P}-space-${k.replace(".", "_")}: ${v};`);
  for (const [d, o] of Object.entries(tokens.density)) for (const [k, v] of Object.entries(o)) L.push(`  --${P}-density-${d}-${k}: ${v};`);
  for (const [k, v] of Object.entries(tokens.radius)) if (!k.startsWith("$") && typeof v === "string") L.push(`  --${P}-radius-${k}: ${v};`);
  for (const [k, v] of Object.entries(tokens.border.width)) L.push(`  --${P}-border-${k}: ${v};`);
  for (const [k, v] of Object.entries(tokens.motion.duration)) L.push(`  --${P}-dur-${k}: ${v};`);
  for (const [k, v] of Object.entries(tokens.motion.easing)) L.push(`  --${P}-ease-${k}: ${v};`);
  for (const [k, v] of Object.entries(tokens.layout)) if (typeof v === "string") L.push(`  --${P}-layout-${k}: ${v};`);
  for (const [k, v] of Object.entries(tokens.z)) L.push(`  --${P}-z-${k}: ${v};`);
  return L.join("\n");
}

const header = `/* GENERATED by frontend/design/build-tokens.mjs from tokens.json — do not edit by hand.\n * NexusFactory AI · direction "Control Room Calm". Theme: OS preference, overridable with <html data-theme="light|dark">. */\n`;
const css = `${header}
:root {
  color-scheme: light;
${staticVars()}
${colorVars("light")}
}

@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    color-scheme: dark;
${colorVars("dark").replace(/^/gm, "  ")}
  }
}

:root[data-theme="dark"] {
  color-scheme: dark;
${colorVars("dark")}
}

@media (prefers-reduced-motion: reduce) {
  :root {
    --${P}-dur-fast: 0ms;
    --${P}-dur-base: 0ms;
    --${P}-dur-slow: 0ms;
  }
}

/* Minimal base so a page using only tokens.css is already on-system. */
html {
  font-family: var(--${P}-font-sans);
  font-size: 100%;
  font-synthesis: none;
  text-rendering: optimizeLegibility;
  -webkit-font-smoothing: antialiased;
}
body {
  margin: 0;
  background: var(--${P}-bg-canvas);
  color: var(--${P}-text-primary);
  font-size: var(--${P}-type-body-size);
  line-height: var(--${P}-type-body-line);
}
:focus-visible {
  outline: var(--${P}-border-focus) solid var(--${P}-accent-fill);
  outline-offset: var(--${P}-border-focusOffset);
}
::selection { background: var(--${P}-accent-subtle); color: var(--${P}-text-primary); }
`;

// Tailwind v4 theme bridge. `inline` makes utilities reference the runtime vars,
// so light/dark switching needs no `dark:` variants. Default palette is cleared on purpose.
const tw = [];
tw.push(`/* GENERATED by frontend/design/build-tokens.mjs — Tailwind CSS v4 theme bridge.\n * Usage in app/globals.css:  @import "tailwindcss"; @import "../design/tokens.css"; @import "../design/tailwind-theme.css"; */`);
tw.push(`@theme inline {`);
tw.push(`  --color-*: initial;   /* no stock Tailwind palette: every colour must be a role */`);
tw.push(`  --color-transparent: transparent;`);
tw.push(`  --color-current: currentColor;`);
/** Short Tailwind utility names: bg-surface, text-primary, border-line-strong, text-sev-high-fg, bg-ev-verified-subtle. */
function twName(k) {
  if (k.startsWith("bg-")) return k.slice(3);
  if (k.startsWith("text-")) return k.slice(5);
  if (k === "border-default") return "line";
  if (k.startsWith("border-")) return `line-${k.slice(7)}`;
  return k.replace(/^severity-/, "sev-").replace(/^evidence-/, "ev-");
}
for (const k of Object.keys(modes.light)) tw.push(`  --color-${twName(k)}: var(--${P}-${k});`);
for (const s of tokens.dataviz.categorical) tw.push(`  --color-viz-cat-${s.slot}: var(--${P}-viz-cat-${s.slot});`);
tw.push(`  --font-sans: var(--${P}-font-sans);`);
tw.push(`  --font-mono: var(--${P}-font-mono);`);
for (const [role, r] of Object.entries(tokens.typography.role)) {
  tw.push(`  --text-${role}: ${r.size};`);
  tw.push(`  --text-${role}--line-height: ${r.line};`);
  tw.push(`  --text-${role}--font-weight: ${r.weight};`);
  if (r.tracking) tw.push(`  --text-${role}--letter-spacing: ${r.tracking};`);
}
tw.push(`  --spacing: 4px;`);
tw.push(`  --radius-*: initial;`);
for (const k of ["none", "xs", "sm", "glyph"]) tw.push(`  --radius-${k}: var(--${P}-radius-${k});`);
tw.push(`  --shadow-*: initial;`);
tw.push(`  --shadow-e1: var(--${P}-elevation-1);`);
tw.push(`  --shadow-e2: var(--${P}-elevation-2);`);
tw.push(`  --ease-standard: var(--${P}-ease-standard);`);
tw.push(`  --ease-exit: var(--${P}-ease-exit);`);
for (const [k, v] of Object.entries(tokens.layout.breakpoint)) tw.push(`  --breakpoint-${k}: ${v};`);
tw.push(`}`);

if (!CHECK_ONLY) {
  writeFileSync(join(HERE, "tokens.css"), css);
  writeFileSync(join(HERE, "tailwind-theme.css"), tw.join("\n") + "\n");
}

// ---------------------------------------------------------------- report
const worst = {};
for (const r of rows) {
  const k = `${r.mode} ${r.fg}`;
  if (!worst[k] || r.ratio < worst[k].ratio) worst[k] = r;
}
console.log(`contrast gate: ${rows.length} pairs checked, ${failures.length} failing`);
for (const r of Object.values(worst)) console.log(`${r.ok ? "ok  " : "FAIL"} ${r.mode.padEnd(5)} ${r.fg.padEnd(28)} worst ${String(r.ratio).padStart(5)}:1 on ${r.bg} (min ${r.min})`);
if (failures.length) {
  console.error("\nFAILURES:\n" + failures.join("\n"));
  process.exit(1);
}
