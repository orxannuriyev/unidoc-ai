# NexusFactory AI — frontend

Next.js 16 (App Router, Turbopack), React 19, TypeScript strict, Tailwind CSS v4, ESLint 9.
Visual direction, tokens and component rules: [`../DESIGN.md`](../DESIGN.md) ("Control Room Calm"). Read it before building a module.

```bash
cp .env.example .env.local        # NEXT_PUBLIC_API_BASE=http://localhost:8000 (default)
npm install
npm run dev                       # http://localhost:3000 — stop it when you are done (RAM is tight)
npm run typecheck                 # tsc --noEmit
npm run lint                      # eslint .
npm run build                     # next build
npm run tokens:check              # design/build-tokens.mjs contrast gate
```

Runtime dependencies are deliberately few: `next`, `react`, `@tanstack/react-query` (server state),
`echarts` (tree-shaken, `echarts/core`), `@xyflow/react` (graph canvas). Icons are a small hand-drawn set
(`src/components/ui/Icon.tsx`), not a library. `elkjs` (graph layout, DESIGN §10.3) is **not** installed yet:
the Knowledge Graph owner adds it when the canvas is built.

## Structure

```
design/                      token source (tokens.json → tokens.css, tailwind-theme.css). Read-only for modules.
src/app/                     routes (one folder per module) + layout.tsx (fonts, theme boot script, AppShell)
  page.tsx                   Command Center            /
  copilot/                   AI Copilot                /copilot
  data/                      Data Hub                  /data
  graph/                     Knowledge Graph           /graph
  investigations/[id]/       Investigations + Case Board /investigations, /investigations/{id}
  evidence/                  Evidence Explorer         /evidence
  risk/                      Risk & Predictive         /risk
  simulate/                  What-if Simulator         /simulate
  reports/                   Reporting Center          /reports
src/components/ui/           design-system primitives (no data fetching)
src/components/charts/       ChartFrame (ECharts) + ChartSpec → option mapping
src/components/evidence/     global evidence drawer / inspector, citation chips [E#]
src/components/shell/        AppShell, Rail, ContextBar (provenance strip), CommandPalette, shortcuts,
                             preferences (theme/density), global time window, module registry (nav.ts)
src/lib/api/                 typed API client: types, fetch wrapper, SSE, endpoints, React Query hooks
src/lib/                     format.ts (numbers/units/time), time-window.ts (PI-style expressions), cn.ts
```

Each module currently renders `<ModulePlaceholder moduleId="…"/>`. Module owners replace their `page.tsx`.

## Conventions (binding)

* **No fabricated data.** Every number, chart, citation or status shown comes from a backend response.
  No mock numbers in pages. A typed fixtures file for isolated component work may live in `src/dev/fixtures*`;
  ESLint forbids importing it from app code (`no-restricted-imports`).
* **Honest states.** Use `LoadingRows` (static rows, no shimmer), `EmptyState` (what to do next), `ErrorState`
  (what failed + retry), `QueryState` (all three for a React Query result), `StaleBanner` (version mismatch).
  `describeError()` turns an `ApiError` into user-facing text: "Backend unreachable", "No published warehouse yet",
  "LLM unavailable", etc.
* **Provenance is always on screen**: the context bar shows warehouse version, as-of, **Synthetic data** badge
  (whenever `status.synthetic`), LLM / Offline mode and backend health from `GET /api/status` (polled every 15 s).
* **Colour means something.** Grey at rest; hue only for severity (`sev-*`), evidence state (`ev-*`) and
  interaction (`accent-*`). The stock Tailwind palette is removed — only token utilities exist
  (`bg-surface`, `text-secondary`, `border-line`, `text-sev-critical-fg`, `bg-ev-verified-subtle`, …).
* **Line grammar of trust**: solid = verified, dashed = inferred, dotted = insufficient evidence. Use
  `EvidenceStatusBadge`, `EvidenceGlyph`, `StrokeSample`, and the `stroke-verified|inferred|insufficient` utilities
  for claim underlines. Cause basis is always in words: `CauseBasisBadge` ("Association", "Preceded in time" …).
* **Shape:** panes are flat and meet edge to edge (`PaneGrid` = 1 px rules; `Pane`, `SplitPane`); radius 0 for
  structure, `rounded-xs` (2 px) for things you pick up, `rounded-sm` (4 px) for floating layers; shadows (`shadow-e1/e2`)
  only on floating layers. No KPI cards, no chat bubbles, no gradients, no all-caps labels, sentence case everywhere.
* **Type:** Archivo for everything (`type-readout`, `type-readout-xl` use the 75 % width axis; `type-dense` 93 %),
  IBM Plex Mono (`font-mono`) only for SQL, formulas, ids, `E#` and source locators. Numbers use `tnum`.
* **Density:** `<html data-density>` sets `--nx-row/--nx-control`; use `h-row`, `h-control`, `px-cell`.
* **Accessibility:** WCAG 2.2 AA. Keyboard for everything; visible focus (global 2 px accent outline);
  `aria-live` for streaming; never colour alone; respect reduced motion (global CSS rule + token durations = 0).
* **Responsive:** works from 360 px. Tables scroll inside their own region; the page never scrolls horizontally.
* **URL is state:** put selection in the URL (`?claim=F3&ev=E5`). The global time window is `?win=` (see below).

## Design-system components (`src/components/ui`)

| Component | Notes |
|---|---|
| `Button`, `IconButton`, `Kbd` | primary / secondary / ghost / danger; `loading` keeps the label |
| `Field`, `Input`, `Textarea`, `Select`, `Checkbox`, `Segmented` | labels in sentence case, inline errors |
| `Tabs`, `TabPanel` | WAI-ARIA tabs, roving focus |
| `DataTable`, `inferColumns` | sort (aria-sort), client or server pagination, row selection (Enter, j/k), sticky header, density-aware |
| `Tag`, `EvidenceStatusBadge`, `CauseBasisBadge`, `SeverityBadge`, `SyntheticBadge`, `ModeBadge`, `VersionBadge`, `CountBadge` | |
| `SeverityGlyph` ◆▲■○, `EvidenceGlyph` ●◐○, `StrokeSample` | SVG shapes survive forced-colors |
| `Readout`, `ReadoutStrip`, `Sparkline` | KPI readout with formula / inputs / coverage popover; "Not computable" when inputs are missing |
| `Pane`, `PaneGrid`, `SplitPane` | landmark regions; resizable split (pointer + arrow keys) |
| `Popover`, `Dialog`, `ToastProvider/useToast` | toasts only confirm user actions; errors stay where they happened |
| `SqlBlock`, `FormulaBlock` | copy, long-query collapse |
| `LoadingRows`, `EmptyState`, `ErrorState`, `QueryState`, `StaleBanner`, `InlineLoading` | |

Charts (`src/components/charts`): `ChartFrame spec={chartSpec}` renders a backend `ChartSpec`
(`line`, `area`, `bar`, `stacked_bar`, `scatter`, `waterfall`, `gantt`, `table`). Wrappers: `LineChart`, `AreaChart`,
`BarChart`, `StackedBarChart`, `WaterfallChart`, `GanttTimeline`. Features: evidence chips under the title,
point click → evidence (`point_evidence`), `t` / button toggles chart ↔ table, re-themes on theme change,
`group="…"` links crosshairs (`echarts.connect`). Data conventions for tool authors:

* `line/area/bar/stacked_bar/scatter`: `x` is the x-axis key, one series per key in `y` (ISO strings → time axis).
* `waterfall`: `y[0]` is a signed delta; a row with `total: true` (or `kind: "total"`) is an absolute bar.
* `gantt`: `x` = lane key, `y = [start, end]` (ISO); optional `label`, `severity`, `status` per row.
* `annotations`: `threshold {value,label}`, `band {from,to}` or `{x0,x1}`, `anomaly {index|x, y?, severity, series?}`,
  `cursor {x}`, `forecast {series}` (drawn dashed).

## Evidence (shared by all modules)

```tsx
import { EvidenceScope } from "@/components/evidence/EvidenceContext";
import { CitedText, CitationChip, CitationList } from "@/components/evidence/CitationChip";

<EvidenceScope refs={answer.evidence} answerId={answer.answer_id}>
  <CitedText text={answer.answer_markdown} />          {/* "[E1]" → clickable chips */}
  <CitationList ids={finding.evidence_ids} />
  <ChartFrame spec={answer.charts[0]} />                {/* point clicks resolve in the same scope */}
</EvidenceScope>
```

`useEvidence()` opens the global drawer from anywhere: `openRef(ref, scope, answerId)`,
`openRecords(recordIds)`, `openDocument(docId, page)`. The inspector shows lineage (file › sheet › row → table →
record → tool), caveat flags (untrusted document text, derived, truncated), conflicts, excerpt, formula + inputs + output,
SQL (re-run through `POST /api/evidence/sql` when an `answerId` is in scope), result preview, the source records
(`GET /api/evidence/records`, canonical vs verbatim original row) and document pages (`GET /api/evidence/document/{doc}/page/{n}`
with the cited chunk outlined). E# ids are scoped per answer, so always wrap answers in `EvidenceScope`.

## API client (`src/lib/api`)

* `types.ts` mirrors `backend/nexus/core/evidence.py` (`Answer`, `EvidenceRef`, `Finding`, `ToolResult`, `ChartSpec`,
  `TimelineEvent`, `ImpactStep`, `TraceStep`) and the router payloads in `backend/nexus/api/routers/*`.
* `client.ts`: `api<T>(path, {method, query, body, signal, timeoutMs})` — base URL from `NEXT_PUBLIC_API_BASE`;
  errors become `ApiError` with `kind` (`network` | `timeout` | `abort` | `http` | `parse`), `status`, `code`,
  `detail`, `requestId`. Array query params are repeated (`?ids=a&ids=b`). `apiDownload` + `saveBlob` for files.
* `endpoints.ts`: one function per endpoint (system, data hub, overview, copilot, answers, graph, evidence, analytics,
  simulator, reports, eval, audit).
* `sse.ts`: `streamCopilot(req, {signal})` — POST + `ReadableStream` SSE parser (events: status, understanding, plan,
  tool_call, tool_result, evidence, finding, answer_delta, answer, error, done).
* `hooks.ts`: React Query hooks per endpoint (`useStatus`, `useSources`, `useJob` (polls until done),
  `useDataHubMutations`, `useOverview`, `useAsk`, `useCopilotStream`, `useAnswer`, `useGraphSearch`, `useNeighborhood`,
  `useEvidenceRecords`, `useDocumentPage`, `useRerunSql`, `useAnalytics(tool)`, `useSimulate`, `useCreateReport`, …).
  Query keys are in `qk` for precise invalidation; after a build job succeeds call `refreshAll()`.

```tsx
"use client";
import { useOverview } from "@/lib/api/hooks";
import { useTimeWindow } from "@/components/shell/TimeWindow";
import { QueryState } from "@/components/ui/States";

const { startIso, endIso } = useTimeWindow();
const overview = useOverview({ start: startIso ?? undefined, end: endIso ?? undefined });
return <QueryState query={overview}>{(d) => /* render d.kpis … */ null}</QueryState>;
```

```tsx
const run = useCopilotStream();
run.start({ question, mode: "auto" });   // run.phase, run.steps, run.evidence, run.findings, run.draft, run.answer, run.error
run.cancel();
```

**Global time window.** `useTimeWindow()` → `{expr, resolved, startIso, endIso, anchor, setExpr}`. Expressions are
PI-style (`t`, `y`, `*`, `*-8h`, `t-7d`, ISO, joined as `start..end`). Relative times are anchored on the warehouse
`as_of` from `/api/status` (so historic / synthetic data stays in range), otherwise on the clock. Send `startIso`/`endIso`
to the backend, never the raw expression.

## Adding a module page

1. Replace `src/app/<module>/page.tsx`. Keep the server `page.tsx` thin (metadata) and put the interactive view in a
   client component under `src/components/<module>/`.
2. Start with `PageHeader` (title + the module's job), then panes (`PaneGrid` / `SplitPane` / `Pane`).
3. Fetch with the hooks in `@/lib/api/hooks`; render states with `QueryState`; wrap answers/tool results in
   `EvidenceScope`; open evidence with chips or `useEvidence()`.
4. Register palette commands for the module via `CommandPalette`'s `extraCommands` if needed; module keys
   (`j/k`, `e`, `t`, `x`, `[ ]`, `a/r/s`) are handled inside the module's focused surface.
5. Run `npm run typecheck && npm run lint`. Check 1600 / 1280 / 1024 / 768 / 375 px, both themes.

## Aligning with the backend

The client was aligned with `backend/nexus/api/routers/*` and `schemas.py` as of this commit. When a router changes,
update `types.ts` + `endpoints.ts` together; fields the UI does not use are allowed via index signatures.
Not yet typed precisely (shape decided by the module owners against real responses): `GET /api/graph/overview`,
`GraphQueryResponse.ui`, source profile, mappings rows, quality issues, review items, and orchestrator stream payloads
for `understanding` / `plan` / `tool_call` / `tool_result`.
