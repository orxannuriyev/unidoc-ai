# NexusFactory AI — Design

> Status: v1.0. Binding for the frontend (WF3). Token source of truth: `frontend/design/tokens.json`.
> `node frontend/design/build-tokens.mjs` regenerates `tokens.css` and `tailwind-theme.css` and runs the contrast gate. It exits 1 if any pair fails.
> In this document, **measured** marks numbers produced by a script in this repo or a validator. Anything else is a design judgement and is labelled as one.

---

## 0. Summary

| Decision | Choice |
|---|---|
| Direction | **Control Room Calm.** The interface stays grey at rest, and colour is spent only on abnormal states, uncertainty, and the user's own actions. This follows the ISA‑101 high‑performance HMI discipline from process control rooms. |
| The one memorable thing | **The line grammar of trust.** Solid means *verified*, dashed means *inferred*, dotted means *insufficient evidence*. The same three strokes appear on claim underlines, graph edges, impact‑chain links, timeline markers and chips. They borrow the engineering‑drawing convention that a dashed line is a hidden or inferred edge. |
| Signature experience | **The Case Board ("pull the thread").** One linked surface holds the copilot's answer, run log, timeline, impact chain, subgraph, charts and source records. Selecting a claim lights its thread through every pane: its evidence rows, graph edges, timeline events and chart points, all on one shared time cursor. |
| Type | **Archivo** (variable, wght 100–900, wdth 62–125) for everything. Its width axis does the work a second family would: condensed readouts, semi‑condensed tables, normal prose. **IBM Plex Mono** is used only for SQL, formulas, record ids and source locators. Azerbaijani coverage (Ə ə Ğ ğ I ı İ Ş ş Ç ç Ö ö Ü ü) was **measured** for both. |
| Palette | Steel‑grey neutrals, plus *Signal* hues that follow RAL's Signal colour family (9003/9004/7004 for the neutrals; 5005 blue, 3001 red, 2010 orange, 1003 yellow, 6032 green, 4008 violet for the hues). Hue is reserved for meaning. |
| Charts | **Apache ECharts** (tree‑shaken `echarts/core`, canvas renderer), with small bespoke SVG for sparklines and glyphs. Recharts, visx and Plotly were rejected (§10.2). |
| Graph | **React Flow (`@xyflow/react`) + elkjs** layered layout, using ISA‑95 levels as layer constraints. |

---

## 1. Who this is for and what the UI must do

| User | Arrives with | Leaves with |
|---|---|---|
| Plant / operations manager | "Why did Line 2 stop yesterday? What does it cost us?" | A cited answer, the impact in money and orders, and advisory actions to forward |
| Reliability / process engineer | An anomaly or failure to explain | A timeline, an upstream dependency path, statistical evidence labelled as *association*, and the source rows |
| Data steward | New files from maintenance, quality and sales | Mapped columns, resolved aliases (with ambiguous ones reviewed by a human), a published warehouse version |
| Executive / judge | Five minutes | The Command Center readouts and one Case Board walkthrough |

The jobs come from PROJECT_SPEC §2, in this order: *What happened → Why → What else was affected → Impact → What next → What to do.* The Case Board is laid out in that order.

Product facts that shape the UI (from `core/evidence.py` and ARCHITECTURE.md):
* Every answer is an `Answer` with `findings` (verified / inferred / insufficient_evidence, plus a `basis` of documented / statistical / temporal / hypothesis). It also carries `evidence` (record / sql / graph / document / computation, with locators down to file › sheet › row › page), `timeline`, `impact_chain`, `charts`, `trace`, `verification`, `uncertainty`, `abstained`, `mode` (llm | offline) and `warehouse_version`.
* The data, graph and document index are versioned together, so every screen shows which version it reflects.
* Synthetic data must always be labelled as synthetic.
* Ambiguous entity mappings go to a human review queue and are never auto‑merged.

---

## 2. Research notes

Method: I read the official docs, product pages and first‑party design writing for each reference, and searched for screenshots and demo descriptions. Several vendors (Siemens, Sight Machine, Anduril) publish only marketing‑level UI material, so the confidence of each note is stated. I extracted principles and copied no layouts, assets or colours.

### 2.1 Palantir Foundry / AIP / Blueprint *(confidence: high for Vertex and AIP docs, medium for Blueprint internals)*
* **Vertex graph exploration** supports *Search Around* from a node to pull in related objects and events. Objects and edges can be styled by property, time series or event (for example, a cancelled flight turns red). Events appear as badges on impacted nodes, and a time‑selection panel scrubs through time, re‑evaluating styling and showing event badges only while the event is active. A *Histogram* tab filters by type or property, and applied filters show as removable chips on the canvas.
* **AIP Logic debugger** shows block cards that expand and collapse, tool calls, and generated prompts. **AIP Threads** answers cite source documents and offer "View reasoning".
* **Blueprint** is built for dense desktop data apps: intent colours (primary/success/warning/danger), first‑class dark theme, compact controls.
* **Learn:** expanding a graph from the question's entities rather than showing the whole graph; time scrubbing that restyles the graph; events as badges on entities; filters as visible, removable chips; a collapsible step trace beside every AI answer.
* **Avoid:** the recognisable Blueprint/Palantir dark‑navy look. Showing raw chain‑of‑thought text: we show the *tool trace* (what was run, on what, and what came back), which can be verified, not model musings. Generic "intent" colours where success‑green competes with data.

### 2.2 Cognite Industrial Canvas *(confidence: high, official docs)*
* A canvas holds assets, time series (switchable between graph and current value, 1–3 decimals, auto‑refresh off to review history), PDFs and images. Extracted PDF pages are *views of the original file*, not copies. Threshold rules colour breaches.
* **Cause maps** grow root‑cause or fault trees by adding child nodes. The layout auto‑aligns, and dragging the root moves the tree. The Atlas agent finds data and adds it to the canvas, and the canvas exports to PDF.
* **Learn:** an investigation is a saved, shareable artifact rather than a chat log. Documents are first‑class evidence with page provenance. Auto‑aligned cause trees beat free placement. The agent adds *to* the shared surface.
* **Avoid:** a free‑form infinite canvas as the main investigation surface. Layout becomes the user's job, keyboard navigation is weak, and demos turn messy (§8.1). Link colours (purple/orange) that carry no meaning.

### 2.3 Siemens Insights Hub (Monitor) *(confidence: low, marketing pages only)*
* Asset‑centric monitoring with per‑asset rules and notifications. "Explore the performance of assets or factory lines in real time." It is a portfolio of separate apps.
* **Learn:** monitoring rules must be visible and explicit (why did this turn red?). Asset context is the entry point.
* **Avoid:** fragmenting the product into separately styled apps. Our nine modules are views of one object model with one selection and time context.

### 2.4 Sight Machine (Factory CoPilot, Operator Agent) *(confidence: low/medium, an illustrative marketing PDF and trade press)*
* The copilot guides RCA from a KPI: it proposes drill‑downs (for example, "View … OEE Analysis Drill‑Down") and follow‑up questions for engineers and managers. The Operator Agent adds 3D line visualisation via Omniverse.
* **Learn:** start investigations *from a KPI deviation*, and offer the next drill‑down as an explicit, typed action, not a free‑text guess.
* **Avoid:** chat bubbles as the container for analysis, and 3D twins as eye candy when the data is tabular.

### 2.5 AVEVA PI Vision / CONNECT *(confidence: high, official docs and the user‑feedback portal)*
* Trends follow the *display* time range unless they are set to a custom range, and panning one trend can shift every symbol. Ad hoc trends come from a right‑click "Add to Ad Hoc". URLs take PI time expressions for start/end, with a default of 8 h ago → now. Multi‑state symbols drive alarm colouring.
* User feedback says multi‑state pop‑up trends become multi‑scale, which makes threshold lines useless.
* **Learn:** one display‑level time context with explicit per‑widget overrides. Time in the URL. Relative time expressions that operators already know (`*-8h`, `y`, `t`), which our time picker accepts. "Add to comparison" from anywhere.
* **Avoid:** silent multi‑scale axes. We never use dual axes; two measures get two aligned charts (§10.1).

### 2.6 Anduril Lattice *(confidence: low/medium, developer docs and sample apps, press)*
* A common operating picture: thousands of feeds fused into **entities** (tracks, assets, geo‑zones) on a map. One operator supervises many entities through AI prioritisation, and sample C2 apps annotate entities with thumbnails.
* **Learn:** an entity‑centric model where every row, node and event is the same addressable entity. A prioritised queue lets one person supervise many signals. The human approves, and the machine proposes.
* **Avoid:** the military HUD aesthetic (black, neon, reticles) and map‑centric layout, since our sources have no geography.

### 2.7 Bloomberg Terminal *(confidence: high for principles, from Bloomberg's own design articles)*
* "Concealing complexity": the presentation evolves continuously in small daily steps while users' habits are protected. Amber‑on‑black is the brand. Colour‑coded keys get memorable names (`GO`, yellow market keys), and mnemonic commands lead straight to a function.
* **Learn:** a command line with mnemonics (`⌘K`, then `KPI OEE L2`, `CASE`, `EV E4`). A colour keeps one meaning everywhere. Density can be loved when it is consistent.
* **Avoid:** amber on black (it is the "near‑black + single accent" cliché, and amber collides with ISA alarm yellow), and an interface that is opaque to newcomers.

### 2.8 Linear *(confidence: high, official redesign posts)*
* The 2024 redesign improved hierarchy and density and reduced navigation noise. Themes are generated in **LCH from three inputs (base, accent, contrast)**, which also produces high‑contrast themes for accessibility. It is keyboard‑first, with a command menu and `g`‑chords.
* **Learn:** generate the theme from a few inputs (our tokens are one JSON plus a build step), offer a high‑contrast variant, use `g`‑chords and `j/k` lists, and keep chrome quiet.
* **Avoid:** the Linear clone look (Inter everywhere, dark glow gradients), and issue‑tracker list‑itis for analytical content.

### 2.9 Discovered references

**ISA‑101 / High‑Performance HMI (ANSI/ISA‑101.01‑2015; Hollifield et al.)** *(confidence: high on principles, from secondary sources and the ISA blog)*. This was the strongest find.
* Grey is the default, and colour is reserved for abnormal conditions and alarms. HP‑HMI is "not just grayscale": colour is a deliberate signal. Alarms carry *redundant coding* with shape and text for colour‑blind users. Displays form a hierarchy: Level 1 plant overview → Level 2 unit → Level 3 equipment detail → Level 4 diagnostics.
* **Adopted wholesale.** It gives the product an identity that is *native to industry* rather than borrowed from SaaS, and it is also good information design. Our IA follows the four levels (§7.1).

**Grafana Explore** *(official docs)*
* Split view with linked time pickers. Moving from a metric to logs carries matching labels across. Correlations define links between data sources.
* **Learn:** context carries over when you jump (entity, time window). Compare means split with a shared time.
* **Avoid:** panel soup, and per‑panel colour choices.

**IBM Carbon, data visualisation** *(official docs and Carbon's Medium)*
* The categorical *sequence order* is an accessibility mechanism, ordered to maximise neighbour contrast. Marks need ≥ 3:1 against the surface. Sequential and categorical palettes are kept separate.
* **Learn:** we derived and **validated** our own order (§6.4).
* **Avoid:** the IBM look.

**Observable Framework**
* Reactive dataflow (cells re‑run when their inputs change). Data loaders are precomputed, so pages load instantly. Notebooks are for exploration and apps for presentation.
* **Learn:** a report is a *frozen, reproducible snapshot* of a case at a warehouse version. Every figure is bound to its evidence ids, the way a cell is bound to its inputs.

**Vercel Geist**
* A compact, high‑contrast colour scale designed for accessibility, with a sans + mono pair.
* **Learn:** a few tight ramps beat many hues.
* **Avoid:** using mono for every small label, which is a widespread tell. We keep mono for literal machine strings.

**Apollo Tyres "explainer" pattern** *(see RESEARCH.md)*
* The answer shows the query, formula and path behind every number.
* **Learn:** this is the Evidence drawer's job.

### 2.10 Principles extracted

| Principle | From | Our rule |
|---|---|---|
| Colour means abnormal | ISA‑101 | Normal state has no colour and no glyph. Severity hues appear only on deviations. |
| Redundant coding | ISA‑101, Carbon | Every status has hue + shape + text. Every evidence state has hue + stroke + glyph. |
| One time context | PI Vision, Grafana, Vertex | A shared time cursor and window per view. Widgets override explicitly and show that they do. |
| Entities, not pages | Lattice, Vertex | Every object (asset, event, claim, evidence, case) has an id, a URL and an inspector. |
| Explainability inline | AIP, Apollo | Every number opens its SQL, formula or rows within one keystroke. |
| Investigation is an artifact | Cognite Canvas, Observable | A case is saved, versioned, shareable and exportable. |
| Keyboard first | Linear, Bloomberg | `⌘K` mnemonics, `g`‑chords, `j/k`. Every pointer action has a key. |
| Conceal complexity progressively | Bloomberg | Readout → formula → rows → original file, one level per interaction. |

---

## 3. Three creative directions

Each direction was developed far enough to compare: name, mood, type, palette, layout grammar and signature. Scores are design judgements (1 = weak, 5 = strong), not measurements.

### A. Control Room Calm *(chosen)*
* **Mood:** a well‑run control room at 3 a.m. Calm, grey, legible. When something is wrong, you see it immediately and nothing else competes with it.
* **Type:** Archivo, using the width axis for hierarchy. Plex Mono for machine strings.
* **Palette:** steel greys (light canvas `#E7E9E6`, dark canvas `#151817`). Signal blue only for interaction. Signal red/orange/yellow only for severity. Signal green and violet only for evidence state.
* **Layout grammar:** flat panes joined edge to edge by 1 px rules on the canvas grey. No floating cards. Panes are linked by a shared selection and time cursor. Structure is square, and only things you pick up (chips, buttons) are softened (2 px).
* **Signature interaction:** pull the thread. Selecting a claim lights its evidence across every pane, drawn in the solid/dashed/dotted line grammar.

### B. Drafting Table
* **Mood:** an engineering drawing set. Paper white, blueprint ink, title blocks, revision triangles, zone coordinates (A–F / 1–8) in the margins.
* **Type:** a technical‑lettering grotesk (Barlow Semi Condensed) with Martian Mono.
* **Palette:** drawing‑sheet off‑white, cyanotype blue ink, red‑pencil markup for issues.
* **Layout grammar:** every view is a "sheet" with a title block (version, as‑of, author, evidence count) and grid references ("see C4").
* **Signature interaction:** revision clouds drawn around what changed between warehouse versions, and leader lines from claims to evidence.

### C. Night Shift Phosphor
* **Mood:** Bloomberg meets an operations bunker. Dark‑first, maximum density, command‑line driven.
* **Type:** monospace‑led (JetBrains Mono) with a condensed sans for headings.
* **Palette:** graphite black, amber phosphor text, cyan for links.
* **Layout grammar:** tiled panes like a terminal multiplexer, function‑key navigation, every view reachable by a mnemonic (`L2 DT GO`).
* **Signature interaction:** the command line answers inline, with tables printed into the pane stack.

### Evaluation

| Criterion | A. Control Room Calm | B. Drafting Table | C. Night Shift Phosphor |
|---|---|---|---|
| Originality (vs AI‑SaaS defaults) | 4. Industrial HMI discipline is rare outside DCS screens. The line grammar is ownable. | 5. Very distinctive, but close to the "broadsheet/hairline" tell. | 2. Amber on near‑black is a known cliché. |
| Usability for mixed users (manager → engineer) | 5. Calm defaults, progressive depth | 3. Ornament competes with data, and the "sheet" metaphor fights scrolling | 2. Steep for managers and judges |
| Information density | 4 (density modes) | 3 | 5 |
| Industrial relevance | 5. Speaks ISA‑101 / ISA‑18.2 natively | 4. Engineering drawings are industrial, but from the design office, not operations | 3. Finance/defence heritage |
| Evidence and uncertainty expressiveness | 5. Stroke grammar plus glyph fill | 4. Leader lines and revision clouds are good but heavy | 2. Colour‑only in practice |
| Accessibility (contrast, CVD, forced colours) | 5. Stroke styles survive forced‑colours mode | 4 | 2. Amber text and alarm‑yellow conflict |
| Light and dark parity | 5 | 2. Paper metaphor breaks in dark | 2. Dark only |
| Build risk in a hackathon | 4 | 2. Many bespoke ornaments | 4 |
| **Total** | **37** | **27** | **22** |

**Borrowed into A from B:** the report *title block* (Reporting Center), dashed lines for inferred edges (a drafting convention), and the idea of marking what changed between warehouse versions (Data Hub diff).
**Borrowed into A from C:** the command line with mnemonics (`⌘K`), and density "compact" mode.

---

## 4. The chosen direction, and the review that shaped it

**Rationale.** The platform's promise is *trust*: verified versus inferred versus unknown, and documented cause versus statistical association. A design that spends colour on decoration would dilute the only colours that matter. ISA‑101 already solved this problem for operators who must spot one abnormal reading among thousands. Adopting it makes the product look like it belongs in a plant, and it makes every coloured pixel informative. The line grammar extends the same idea to *epistemic* state, which no reference product encodes structurally.

**Review against generic defaults.** I drafted a first plan and then revised it against the brief and the common tells:

| First instinct | Problem | Revision |
|---|---|---|
| Atkinson Hyperlegible Next (I/l/1 and O/0 disambiguation suits asset tags like `M-001`) | **Measured:** the Google Fonts build has no Ə/ə (U+018F/U+0259), so Azerbaijani would fall back glyph by glyph. Instrument Sans has the same gap. | Archivo, which was verified to have the full Azerbaijani set and `tnum`. Tag disambiguation is handled in the mono face for ids. |
| Mono face for every small data label | A common generated‑UI tell. It also costs width in dense tables. | Archivo with `tabular-nums` at width 93% for numbers. Mono only for literal machine strings (SQL, ids, locators). |
| All‑caps tracked labels above sections | A template tell, and harder to read | Sentence‑case 12/16 labels at weight 500. Headings carry the hierarchy. |
| KPI "cards" in a grid | Card soup | One continuous **readout strip**: numbers in Archivo at width 75%, separated by rules, with formula and coverage on demand. |
| Chat bubbles for the copilot | Chatbot cliché, and poor for structured answers | An *answer sheet*: the question is a heading, the answer is a document of claims, and the run log sits beside it. |
| Accent blue used everywhere | Dilutes meaning, and SaaS default | Blue is restricted to interaction (focus, selection, primary action, links) and never appears in data. |
| Soft shadow under every panel | SaaS‑card kit | Flat in‑flow panes. Shadows only on floating layers (menus, dialogs, palette). |
| One radius on everything | Template tell | Radius follows hierarchy: 0 structure, 2 px handles, 4 px floating layers, nothing pill‑shaped. |

---

## 5. Design principles (binding)

1. **Grey until abnormal.** A healthy plant looks quiet. Hue appears only for severity (deviation), evidence state (trust), or interaction (your focus and selection). Normal operating state has no colour and no icon.
2. **Trust is drawn, not stated.** Solid strokes are verified, dashed are inferred, dotted are insufficient. The stroke never lies: an LLM‑sourced graph edge (`source="llm"`) is always dashed.
3. **Every number has a way down.** Readout → formula and coverage → query and rows → original file › sheet › row or PDF page. Each step is at most one click or key.
4. **Association is not causation, visibly.** A statistical or temporal `basis` is labelled in words ("association", "preceded") next to the claim, never only as a colour.
5. **One selection, one time.** Within a view, every pane shares the selected entity or claim and the time cursor and window. Widgets that override show it.
6. **Say "we don't know" well.** Abstention and insufficient evidence get designed layouts that say what is missing and how to fix it. They are not error toasts.
7. **The machine proposes, the human disposes.** Mappings, aliases and recommendations are proposals with approve/reject. Nothing operational is ever actuated, and recommendations are labelled *advisory*.
8. **Provenance is always on screen.** Warehouse version, as‑of time, mode (LLM / offline) and synthetic‑data status are visible in the context bar of every view.

---

## 6. Design tokens

Files: `frontend/design/tokens.json` (source), `tokens.css` (CSS custom properties, prefix `--nx-`), `tailwind-theme.css` (Tailwind v4 `@theme inline` bridge, which also clears the stock Tailwind palette so off‑system colours cannot creep in), `build-tokens.mjs` (generator and contrast gate), and `specimen.html` (a visual QA page for the tokens in both themes, with placeholder content only).

Theme switching: tokens follow `prefers-color-scheme`, and `<html data-theme="light|dark">` overrides in both directions.

### 6.1 Colour roles

| Role | Light | Dark | Use |
|---|---|---|---|
| `bg-canvas` | `#E7E9E6` | `#151817` | App background (HP‑HMI grey, not white) |
| `bg-surface` | `#F5F6F4` | `#1C201F` | Panes, tables, charts |
| `bg-raised` | `#FFFFFF` | `#252A28` | Popover, menu, dialog, palette |
| `bg-sunken` | `#ECEEEB` | `#121514` | SQL, formula, raw rows, inputs |
| `bg-hover` / `bg-active` | `#E9ECE8` / `#DFE3DE` | `#232826` / `#2B312E` | Row and button states |
| `bg-selected` | `#DEE6F5` | `#1D2B45` | Selected row or node |
| `border-subtle` / `default` / `strong` | `#DDE1DC` / `#C5CAC4` / `#808781` | `#282D2B` / `#363D3A` / `#727A75` | Grid and rows / pane dividers / control boundaries (≥ 3:1) |
| `text-primary` / `secondary` / `muted` | `#1C201E` / `#474E4A` / `#5B625E` | `#E3E7E4` / `#B3BAB6` / `#959C98` | Text tiers. Every tier is ≥ 4.5:1 on every background. |
| `accent-fill` / `fg` / `subtle` / `on` | `#1E4F9E` / `#1E4F9E` / `#DEE6F5` / `#FFFFFF` | `#8AACEE` / `#8AACEE` / `#1D2B45` / `#0E1B33` | Signal blue: interaction only |

**Severity** (deviation; ISA‑18.2‑style priorities; each has `fg` text, `glyph` sole‑indicator shape, `fill` solid badge, `subtle` tint, `on` text‑on‑fill):

| Level | Glyph | Light fg / glyph / fill | Dark fg / glyph / fill |
|---|---|---|---|
| critical | ◆ diamond | `#A3221C` / `#C42F27` / `#C42F27` | `#F28B82` / `#E05A50` / `#E05A50` |
| high | ▲ triangle | `#8F3F00` / `#C25A14` / `#E07A36` | `#F0A468` / `#DE7A30` / `#DE7A30` |
| medium | ■ square | `#6B5000` / `#9E7600` / `#E0AE1A` | `#E6C45A` / `#D6AA2A` / `#D6AA2A` |
| low | ○ ring | `#474E4A` / `#7A817B` / `#A9AFAA` | `#B3BAB6` / `#7A827D` / `#7A827D` |
| normal | none | none | none |

**Evidence state** (`FindingStatus`):

| State | Stroke | Glyph | Light fg / glyph | Dark fg / glyph |
|---|---|---|---|---|
| verified | solid | ● filled disc | `#1A6942` / `#2B8656` | `#72CC9A` / `#3E9F6A` |
| inferred | dashed `5 3` | ◐ half disc | `#883A75` / `#A3568F` | `#E0A2D0` / `#B76CA3` |
| insufficient_evidence | dotted `1 3` | ○ hollow ring | `#5B625E` / `#7A817B` | `#9AA19D` / `#7A827D` |

*Contradictory evidence* is a flag on evidence rather than a fourth status. It renders as the `high` severity glyph next to both conflicting evidence items, with the text "conflicts with E7".

Why yellow has a separate `glyph` step: ISA "caution yellow" (`#E0AE1A`) cannot reach 3:1 on a light grey. As a sole indicator it uses the darker ochre `#9E7600`. Bright yellow is used only as a badge fill under dark text (8.03:1, **measured**).

**Contrast gate (measured, `build-tokens.mjs`):** 212 foreground/background pairs, 0 failures. Worst cases per role:
* `text-muted`: 4.99:1 light, 5.05:1 dark, both on `bg-selected`.
* `border-strong`: 3.02:1 light on canvas, 3.30:1 dark on raised.
* `accent-on` on `accent-fill`: 7.87:1 light, 7.53:1 dark.
* Lowest severity/evidence glyph: low/insufficient at 3.27:1 light, 3.69:1 dark.
* Lowest `on` text: verified at 4.52:1 light, critical at 4.89:1 dark.

### 6.2 Semantic colour vs data colour

Semantic hues (severity, evidence, accent) are **never** series colours. Rule from the dataviz method: if a series *means* a state, it wears status tokens and no categorical colours appear in that chart. Otherwise it wears categorical tokens and no status hue appears inside the plot.

**Measured** nearest normal‑vision distances (OKLab ΔE×100) explain why the rule is needed:
* verified vs slot 1 water: 5.5 light, 6.6 dark
* high vs slot 3 oil: 5.2 light
* medium glyph vs slot 7 gas: 5.1 light

**Corollary.** Trend lines that carry anomaly markers are drawn in `viz-neutral` or ink. The anomaly points carry the severity glyph *shape*, so the abnormal point is the only colour on the chart, exactly as in an HP‑HMI trend.

### 6.3 Viz chrome

| Token | Light | Dark | Use |
|---|---|---|---|
| `viz-grid` | `#DDE1DC` | `#282D2B` | Recessive gridlines (y only by default) |
| `viz-axis` | `#808781` | `#727A75` | Axis line, ≥ 3:1 |
| `viz-cursor` | `#1C201E` | `#E3E7E4` | Shared time cursor and selection outline (ink, not hue) |
| `viz-band` | `#DCE0DA` | `#2A302D` | Normal envelope, brushed window |
| `viz-neutral` | `#808781` | `#727A75` | Baseline, "Other", unselected series |

### 6.4 Data‑viz palettes

All values were **validated with the dataviz skill's `validate_palette.js`**: OKLCH lightness band, chroma floor, CVD separation under Machado 2009 protan/deutan, normal‑vision floor, and contrast vs `bg-surface`.

**Categorical (8 slots, fixed order, never cycled).** The hue families nod to industrial pipe‑identification colours (water, acids, oils, air, gases) as a mnemonic only; they carry no semantic claim.

| Slot | Name | Light | Dark |
|---|---|---|---|
| 1 | water | `#00897D` | `#20A89B` |
| 2 | acid | `#7F53AC` | `#9468C2` |
| 3 | oil | `#A65C20` | `#BD7138` |
| 4 | air | `#256BB1` | `#4C8FD8` |
| 5 | olive | `#63842F` | `#6B8D38` |
| 6 | sky | `#2B95BD` | `#0F86AD` |
| 7 | gas | `#AD8604` | `#B38C15` |
| 8 | rose | `#C35775` | `#C95D7B` |

* **Adjacent pairs (lines, bars, stacks), measured:** passes every gate in both modes.
  * Worst CVD ΔE: 10.7 light (acid↔water, deutan), 11.4 dark. The target is ≥ 8.
  * Worst normal‑vision ΔE: 18.4 light (rose↔gas), 17.7 dark (sky↔olive). The floor is ≥ 15.
  * Every slot is ≥ 3:1 on the surface (lowest: gas 3.13:1 light).
* **All pairs (scatter, small multiples, scenario compare), measured:** slots 1–3 (water, acid, oil) pass in both modes (worst CVD ΔE 10.7 light / 11.4 dark; worst normal‑vision ΔE 20.0 light / 21.2 dark). Four or more fail (air↔acid collapses under deutan, ΔE 2.5). **Cap: 3 series** in any all‑pairs form. Past that, fold into "Other" or use facets.
* The order was found by exhaustive search (5! permutations behind the fixed all‑pairs triad), maximising the minimum adjacent CVD ΔE across both modes.
* Ninth series and beyond: fold into "Other" (`viz-neutral`). Never generate a new hue.
* Colour follows the entity, never its rank. A filter that removes series does not repaint the survivors.

**Sequential** (magnitude: heatmaps, density; single hue OKLCH h = 245 steel blue; measured monotone L, every ΔL ≥ 0.06, light end 2.11:1 light / 2.42:1 dark, all against the final `bg-surface`):
* light: `#86B0D5 #649BC9 #4886B8 #2971A7 #0D5C91 #004976 #013658`
* dark (anchor flips): `#1F5F8F #2D74AA #4389C1 #609FD2 #7DB4E4 #9ECAEF #C0DFFA`

**Diverging** (polarity vs baseline: what‑if deltas, forecast error): teal ← grey → oil brown. Never red/green, because red is reserved for critical severity and green for verified.
* light: `#006465 #008C8D #63B5B4 #ACD8D7 | #E3E5E3 | #E6C7B2 #CC9874 #AC6734 #7F4413`
* dark: `#7DCECE #39ABAB #198585 #055959 | #2C2E2D | #6A4225 #A16336 #CC8553 #E2B293`
* Which side is "better" is labelled in words on the legend ("lower cost ←  → higher cost"). Colour polarity is never assumed.

### 6.5 Typography

* **Archivo** (Omnibus‑Type; Google Fonts variable, wght 100–900, wdth 62–125). It is a late‑19th‑century American grotesque revival built for both technical and display use.
  * **Measured:** it contains Ə ə Ğ ğ İ ı Ş ş Ç ç Ö ö Ü ü and the `tnum` feature.
  * Its width axis replaces a second family: wdth 75% for readouts (signage‑like condensed numerals that fit dense strips), 93% for tables and ticks, 100% for prose.
* **IBM Plex Mono** (400/500), **measured** to have Azerbaijani coverage. Use it only for SQL, formulas, `E#` and record ids, file › sheet › row locators, and raw cell values.
* Loading: `next/font/google`, self‑hosted at build time, subsets `latin` + `latin-ext`, Archivo with `axes: ['wdth']`, exposed as `--font-archivo` / `--font-plex-mono`.
* Fallback stack: `'Segoe UI', system-ui, -apple-system, …`. Segoe UI and SF include the schwa, so the fallback still renders Azerbaijani.
* Scale: the classical typographic sizes **11, 12, 14, 16, 18, 21, 24, 36, 48**, plus 13 as a dense‑table exception.

| Role | Size / line | Weight | Width | Notes |
|---|---|---|---|---|
| `readout-xl` | 48/52 | 600 | 75% | One hero figure per view (for example, a case's revenue at risk). `tnum lnum`, −0.01em. |
| `readout` | 36/40 | 600 | 75% | KPI readout strip |
| `title-page` | 24/30 | 600 | 100% | Page or case title |
| `title-section` | 18/24 | 600 | 100% | Pane section |
| `title-pane` | 14/20 | 600 | 100% | Pane header |
| `body-long` | 16/26 | 400 | 100% | Answer narrative, claims, report prose. Measure ≤ 68ch. |
| `body` | 14/20 | 400 | 100% | Default UI |
| `dense` | 13/18 | 400 | 93% | Table cells, timeline labels. `tnum`. |
| `label` | 12/16 | 500 | 100% | Field labels and column headers. **Sentence case, never all‑caps.** |
| `meta` | 12/16 | 400 | 100% | Timestamps, provenance lines |
| `code` | 13/20 mono | 400 | – | SQL, formula |
| `locator` | 12/16 mono | 500 | – | `E4`, `maintenance.xlsx › WorkOrders › row 214` |
| `tick` | 11/14 | 400 | 93% | Chart axes only (the only 11 px text) |

Numbers:
* Always `font-variant-numeric: tabular-nums` in tables, readouts and ticks.
* Units are set in `text-secondary` after a thin space (`412 h`, `€ 38 400`).
* Locale‑aware grouping follows the UI language (en: `38,400.5`; az: `38 400,5`).
* Never round away the data's precision silently. The formula popover shows the raw value.

### 6.6 Spacing, density, radii, borders, elevation, motion

* **Spacing:** 4 px base: `0, 1px, 2, 4, 6, 8, 12, 16, 20, 24, 32, 40, 48, 64`. Pane padding is 12 (compact) or 16. The gap between label and value is 4.
* **Density modes** (user setting, persisted): compact (row 28 px, control 28), default (32 / 32), comfortable (40 / 36). Density changes row height, not the type scale. Compact is the default on screens ≥ 1600 px.
* **Radii:** `0` for panes, tables, charts, timeline, graph canvas and drawers. `2px` for buttons, inputs, chips, tags and graph nodes. `4px` for popovers, menus, dialogs, the command palette and toasts. `9999px` only for glyph discs. No pills.
* **Borders:** 1 px hairlines. 2 px for selection (ink outline on charts and graph nodes; accent on rows) and focus. Evidence strokes are solid, dashed `5 3`, or dotted `1 3` (§0).
* **Elevation:** in‑flow panes are flat and sit on the canvas separated by 1 px `border-default`. Only floating layers get shadows:
  * `e1` (menus, popovers): light `0 1px 2px rgba(28,32,30,.08), 0 4px 12px rgba(28,32,30,.10)`.
  * `e2` (dialog, palette, drawer overlay on small screens): stronger.
  * In dark mode, elevation also steps the background (`raised`).
* **Motion:**
  * Durations: 90 ms (state changes), 150 ms (open/close), 240 ms (drawers, graph re‑layout). Easing: `cubic-bezier(0.2,0,0,1)` in, `cubic-bezier(0.3,0,1,1)` out.
  * Motion only answers an action or reports real progress. Trace steps append as the SSE stream delivers them; that is the product's single "living" moment.
  * Banned: entrance choreography, hover lifts, shimmer skeletons, looping or pulsing alarms (a critical item does not blink; it sorts first and carries the glyph).
  * `prefers-reduced-motion`: durations become 0, graph re‑layout and timeline pans jump, and auto‑scroll of the run log is disabled.
* **Z‑layers:** base 0, sticky 10, drawer 20, popover 30, palette 40, toast 50.

---

## 7. Information architecture and navigation

### 7.1 Display hierarchy (ISA‑101 levels mapped onto the nine modules)

| Level | ISA‑101 meaning | Our surfaces |
|---|---|---|
| L1 overview | Whole plant at a glance | **Command Center** |
| L2 area / unit | A line or area, its KPIs and deviations | Command Center filtered to a line, **Risk & Predictive** |
| L3 equipment detail | One asset, its signals, history and relations | Entity inspector (opens from anywhere), **Knowledge Graph Explorer** |
| L4 diagnostics | Root cause, evidence, what‑if | **Investigation Workspace (Case Board)**, **Evidence Explorer**, **What‑if Simulator** |
| Supporting | Feeding and publishing | **AI Copilot** (entry to L4), **Data Hub**, **Reporting Center** |

### 7.2 Shell

```
┌──┬──────────────────────────────────────────────────────────────────────────────┐
│  │ Context bar  [Plant ▾ / Line ▾]  [⏱ y 06:00 → t 06:00 ▾]   Ask: /         │
│R │              warehouse v12 · as of 2026‑11‑30 23:59 · SYNTHETIC · LLM mode │
│a ├──────────────────────────────────────────────────────────────────────────────┤
│i │                                                                              │
│l │                      module content (panes, edge to edge)                    │
│  │                                                                              │
│56│                                                                              │
│px│                                                                              │
└──┴──────────────────────────────────────────────────────────────────────────────┘
```

* **Rail** (56 px icons, expands to 208 px with labels on hover or focus, or pinned open). Modules are grouped by the job sequence; the groups are separated by a rule, with no headings:
  1. Command Center · Risk & Predictive (*monitor*)
  2. AI Copilot · Investigations · Evidence · Knowledge Graph (*investigate*)
  3. What‑if Simulator · Reporting Center (*decide*)
  4. Data Hub (*prepare*). It sits at the bottom because it is a steward's tool, but it shows a badge with the count of pending reviews.
* **Context bar** (40 px) is the same on every view:
  * scope picker (site / line / equipment)
  * global time window, which accepts PI‑style expressions `*-8h`, `y`, `t`, `t-7d`, and ISO dates
  * the Ask field (`/`)
  * the provenance strip: warehouse version, as‑of, data badge **Synthetic** (hatched, always visible when `meta.sources.synthetic`), and mode badge **LLM** / **Offline (deterministic)**
* **Entity inspector:** a right drawer (420 px) that opens from any entity mention (asset id, order, batch, `E#`). It shows properties, record provenance, recent events, related cases, and "Open in graph" / "Investigate".
* **URL is state.** Every view is deep‑linkable: `/cases/c_812?claim=F3&ev=E5&t=2026-11-29T14:20&win=y..t&focus=Equipment:<id>`. Back/forward restores selection and time. Share = copy URL.

### 7.3 Keyboard map

Single‑key shortcuts can be turned off or remapped in Settings (WCAG 2.1.4).

| Keys | Action |
|---|---|
| `⌘K` / `Ctrl K` | Command palette: modules, entities, cases, KPIs, commands. Mnemonics: `kpi oee l2`, `case`, `ev E4`, `asset <tag>`, `ask …` |
| `/` | Focus Ask |
| `g` then `c` `a` `i` `e` `k` `r` `w` `p` `d` | Go to Command Center, Copilot (ask), Investigations, Evidence, Knowledge graph, Risk, What‑if, Reports (p), Data Hub |
| `j` / `k`, `Enter`, `Esc` | Next / previous row or claim, open, close drawer or go back |
| `[` / `]`, `Shift [` / `Shift ]` | Step the time cursor by one bucket / by one window |
| `.` | Pull the thread: pin the current claim's highlight across panes |
| `e` | Open evidence for the focused claim or number |
| `x` | Search around (expand neighbours) on the focused graph node |
| `t` | Toggle chart ↔ table view of the focused chart |
| `a` / `r` / `s` | Data Hub review queue: accept / reject / skip |
| `?` | Shortcut sheet |

### 7.4 Modules

Each module states its job, its layout and its backend inputs. Layouts are panes, not card grids.
All values inside the wireframes (KPI figures, hours, versions, ids) are layout placeholders, not data. The real screens show only backend results.

**1. Command Center (L1)**
*Job:* "Is anything abnormal, and where?"

```
┌ readout strip ────────────────────────────────────────────────────────────────┐
│ OEE 71.4 %  │ Availability │ Performance │ Quality │ Downtime 18.5 h │ MTBF │ … │  ← Archivo 36/75%, rules between
├ asset × time matrix (abnormal‑only) ─────────────────────┬ attention queue ─────┤
│ L1  ░ ░ ░ ░ ▲ ░ ░ ░ ░                                     │ ◆ Compressor … 14:20 │
│ L2  ░ ░ ◆ ◆ ░ ░ ░ ■ ░   cells grey unless deviation      │ ▲ Batch … defects    │
│ L3  ░ ░ ░ ░ ░ ░ ░ ░ ░                                     │ ○ Order … at risk    │
├ open cases ───────────────────────────────────────────────┴──────────────────────┤
└───────────────────────────────────────────────────────────────────────────────────┘
```

* **Readout strip:** each KPI shows its value, unit, delta vs the previous window (in words: "−3.1 pts vs prior day"), a sparkline in `viz-neutral`, and a coverage tick. Hover or focus opens formula, inputs and coverage.
* If a KPI's inputs are missing, the readout shows "Not computable: needs *ideal cycle time*" in place of a number. We never estimate.
* **Matrix:** rows are lines or equipment, columns are time buckets of the global window. Cells are `bg-surface` when normal and get a severity glyph when abnormal (anomaly / downtime / quality deviation). Click a cell to open the inspector at that time. `Investigate` starts a case pre‑filled with entity and window.
* **Attention queue:** sorted by severity, then recency. Each row has a glyph, entity, what deviated and since when. This is the Lattice‑style prioritised list.
* **Inputs:** KPI tool results (with `coverage`), anomaly results, open cases.

**2. AI Copilot (entry to L4)**
*Job:* ask in English or Azerbaijani and get an evidence‑graded answer.
* An **answer sheet**, not a chat. Each question is a heading in `title-section`. The answer is a document:
  1. Headline answer (`body-long`)
  2. Claims list with glyph and stroke
  3. Inline `E#` chips
  4. "What we couldn't establish" (from `uncertainty`)
  5. Advisory actions
  6. Footer: mode, version, latency, tokens and cost (from `usage`, real values only)
* Beside it is the **run log** (from `trace`): plan → tool calls (with name and input summary) → results (row counts) → verify → correct → synthesize. Steps append live from SSE. Each step expands to show its input and output summary.
* Follow‑up questions append below as new sections of the same thread. `Open as case` promotes the thread to a Case Board. Suggested next drill‑downs (Sight Machine‑style) are typed buttons ("Show upstream assets of Compressor A, y → t"), generated only from entities and tools that exist in the answer.
* **Abstention layout:** "Not enough evidence to answer." followed by what was searched (tools and tables), what was missing, and the next thing to try: upload a source, widen the time window, or resolve a pending alias.

**3. Data Hub (supporting)**
*Job:* get messy files into a trusted, published warehouse version.
* The pipeline *is* a sequence, so numbered stages are legitimate: 1 Sources → 2 Profile → 3 Map columns → 4 Resolve entities → 5 Quality → 6 Publish.
* **Sources table:** file, kind, sheets, rows, sha256 (mono, truncated), synthetic flag, ingested at.
* **Profile:** per‑column type, null %, distinct, examples, and a mini distribution.
* **Mapping:** source column → canonical column with method (synonym / fuzzy / value‑profile / LLM), score, and status (auto / confirmed / rejected / unmapped).
* **Review queue:** for `pending` aliases and low‑score mappings. It shows candidate pairs side by side with their evidence rows. Keys: `a` accept, `r` reject, `s` skip. Decisions are written to overrides and applied on rebuild.
* **Publish:** a version diff (counts per table, new or changed mappings, quality issues), then publish.

**4. Knowledge Graph Explorer (L3)**
*Job:* see how assets, events, orders and documents connect, and when.
* Left: search and class filters as facet histograms with counts (Vertex‑style), with applied filters shown as chips.
* Centre: the React Flow canvas with an **elkjs layered** layout: layers follow ISA‑95 (Site → Line → Equipment → Component → Sensor), and events and orders branch to the right.
* The graph **starts from an entity, never the whole graph.** `x` or the context menu runs *search around* by relation type.
* **Time slider** (the shared time cursor) hides edges outside `valid_from`/`valid_to` and shows event badges on nodes only while active.
* **Edges:** deterministic edges are solid. `source="llm"` edges are dashed and labelled "inferred". `MENTIONS` edges (doc chunk → entity) are dotted until verified.
* Right: inspector with properties, `record_id` provenance and edge provenance (`record_ids`, source).
* **Path mode:** "How is A connected to B?" lists the paths, and each path can be added to a case.
* **Accessible twin:** a node/edge list view with the same filters (§11).

**5. Investigation Workspace: Case Board (L4)**
The signature; see §8.

**6. Evidence Explorer (L4)**
*Job:* inspect any piece of evidence down to the original source.
* A table of all `EvidenceRef`s, filterable by case, kind, table, file and tool.
* The detail view shows a **lineage strip**: `original file › sheet › row` → `raw.<slug>` → `main.<table>._record_id` → used by claim `F3` of case `c_812`.
* By kind:
  * **record:** the original row *in context*, with 3 rows above and below from the raw sheet, the row highlighted, and source → canonical column mapping shown on hover.
  * **sql:** the formatted query, the result table, row count and executed‑at.
  * **computation:** the formula with substituted inputs and output.
  * **document:** the PDF page image with the chunk highlighted, plus section path.
  * **graph:** the edge list with provenance.
* Conflicting evidence is shown side by side.

**7. Risk & Predictive (L2)**
*Job:* what could happen next, with honest reliability.
* **Risk register:** entity, risk type (failure / quality / order delay), score, horizon, drivers, and the **validation badge**: backtest metric vs baseline and the data period. A model without validation shows "Not validated: insufficient history (needs ≥ N events)" and *no score*.
* **Forecast charts:** history in ink, forecast median as a dashed line (inferred), and the interval as a `viz-band`. The as‑of line is the time cursor.
* **Anomaly list:** method (robust z / MAD / isolation forest / change point), magnitude, and window.

**8. What‑if Simulator (L4)**
*Job:* compare operational and financial scenarios.

```
┌ levers ───────────┬ baseline vs scenario ───────────────────────┬ assumptions ──────┐
│ Downtime  [ 6 h ] │ Δ lost units      ███████▏  (diverging)      │ price from E2 …   │
│ Repair rate [..]  │ Δ revenue at risk ██▍                        │ margin: missing → │
│ Buffer stock [..] │ Monte Carlo P10–P90 band                     │  excluded         │
└───────────────────┴──────────────────────────────────────────────┴───────────────────┘
```

* Levers default to *observed* values, each with its evidence chip. Any edit marks the lever as user‑set.
* Results show realized vs potential separately, so nothing is double counted.
* Up to **3 saved scenarios** can be compared, matching the palette's validated all‑pairs cap.
* Monte Carlo results appear as quantile bands, never as a single number without an interval.
* Unavailable financial inputs are listed as "excluded" with a link to the source that would supply them.

**9. Reporting Center (supporting)**
*Job:* turn a case or view into a document others can trust offline.
* A report is a **frozen snapshot** at a warehouse version, so it can be re‑run on a newer version, with a diff of what changed.
* **Title block** (from direction B): title, case id, warehouse version, as‑of, generated‑at, author, mode, evidence count, and SYNTHETIC flag.
* Sections mirror the Case Board order. Each figure lists its `E#`s, and an appendix lists every source locator. Exports are PDF and Excel; Excel has one sheet per evidence table, with locators.
* The preview is paginated at print scale. Print styles use the light theme regardless of UI theme.

---

## 8. Signature experience: the Case Board

### 8.1 Options considered

| Option | Description | Verdict |
|---|---|---|
| Free canvas (Cognite‑style) | Infinite board; the agent drops items onto it | Flexible and shareable. But layout is the user's job, it is weak on keyboard and screen readers, and it is hard to keep panes linked to one time cursor. Demos get messy. **Rejected as primary**; only the auto‑aligned cause‑tree idea is kept. |
| Reactive notebook (Observable‑style) | A linear document of cells | Reproducible and great for reports. But it is linear, and cross‑pane linking (graph ↔ timeline ↔ rows) is awkward. **Used for the Reporting Center.** |
| **Linked Case Board** | A fixed, structured multi‑pane surface with one selection model and one time cursor, ordered by the investigation questions | Keyboard‑able, demo‑proof, and maps 1:1 to the `Answer` contract. **Chosen.** |

### 8.2 Layout (≥ 1280 px)

```
┌ case title · question · version v12 · as of … · SYNTHETIC · LLM ───────────────────────── [Report] ┐
├ TIMELINE STRIP (shared time cursor ┃, window brush, events as glyphs on entity lanes) ─────────────┤
│ Compressor A  ──■────◆━━━━━━━━━━━━━━━━┥ downtime                                                  │
│ Line 2        ─────────┃──▲ throughput drop ─────────                                              │
│ Orders        ─────────┃────────────────○ order … due                                              │
├ ANSWER SHEET (claims) ──────────────┬ IMPACT CHAIN → SUBGRAPH ───────────────┬ EVIDENCE DRAWER ──────┤
│ What happened                        │ [Failure]━━▶[Downtime 6.2 h]━━▶[Lost   │ E4 · sql · main.down… │
│  ● Compressor A tripped at 14:20 E4  │  units 1 240]┅┅▶[Stock short]┅┅▶[Order │ ┌─────────────────┐   │
│ Why                                  │  delay risk] ··▶ [Revenue at risk ?]   │ │ SELECT …        │   │
│  ◐ Preceded by vibration rise   E6   │  realized ━━  potential ┅┅  unknown ··  │ └─────────────────┘   │
│    association, not proven cause     │ ─────────────────────────────────────  │ rows (3 of 3)         │
│ What else was affected               │ subgraph: upstream FEEDS / SUPPLIES     │ maintenance.xlsx ›    │
│  ● 2 batches held                E8  │ path, time‑filtered                     │  WorkOrders › row 214 │
│ Impact · What next · Actions         │ charts (linked crosshair)              │                       │
│ What we couldn't establish           │                                         │                       │
├ RUN LOG (collapsed: 9 steps · 2.8 s · verified 11/12 claims) ─────────────────────────────────────────┤
```

* **Timeline strip** (88 px, expandable): one lane per entity. Events are severity glyphs. The window is brushed and the cursor is the ink line. Data comes from `Answer.timeline`.
* **Answer sheet:** sections in the investigation order (§1). Each claim is a `ClaimLine` with its glyph (●◐○), its underline in the matching stroke, a `basis` tag in words (documented / association / preceded in time / hypothesis), and `E#` chips. Data comes from `findings` and `answer_markdown`.
* **Impact chain:** a left‑to‑right chain of stages (elk layered, one rank per stage). Each node carries a quantity and unit.
  * Links are solid for verified/realized, dashed for inferred/potential exposure, dotted for unknown magnitude (financial input missing, and the node shows "?" instead of a number).
  * Realized and potential totals are summed separately so nothing is double counted.
  * Data comes from `impact_chain`.
* **Subgraph:** the evidence‑linked subgraph for the case's entities (`graph` evidence), sharing the time cursor.
* **Charts:** ECharts in one `connect` group, so the crosshair and time cursor stay in sync across charts and the timeline. Data comes from `charts`, each listing its `evidence_ids`.
* **Evidence drawer** (420 px): `E#` cards ordered by first citation. A card expands into the Evidence Explorer detail (rows in context, SQL, formula, page).
* **Run log:** collapsed summary: step count, wall time, and the verification ratio from `verification`.

### 8.3 Pull the thread (linking rules)

* **Hover or focus a claim** to *preview* its thread:
  * Its `E#` cards rise to the top of the drawer and get the selection rule.
  * Timeline events and graph nodes/edges referenced by those evidence items get the 2 px ink outline. Everything else dims to 40 % opacity (never below the 3:1 glyph contrast; dimming applies to fills, not glyph outlines).
  * The chart points behind those evidence ids get the ink ring.
  * The time cursor moves to the claim's first event.
* **`.` or click** *pins* the thread, so it survives scrolling and other hovers. `Esc` unpins. The URL gets `claim=F3`.
* **Reverse direction:** selecting an evidence card, graph edge, timeline event or chart point highlights *every claim that cites it*. This answers "what does this row support?".
* **Time cursor:** moving it (`[`/`]` or dragging the cursor head) moves every time‑aware pane. Graph edges outside validity fade. Charts show the crosshair value.
* **Thread map** for screen readers: pinning announces "Claim F3, verified, cites E4 and E6; highlights 2 timeline events, 3 graph edges, 1 chart point" through a polite live region, and the drawer receives focus on request (`e`).

### 8.4 States

| State | Treatment |
|---|---|
| Streaming | The run log streams steps. Answer sections show "Working: running `sql.query` on main.downtime_event". There are no fake progress bars. Claims appear only after verification. |
| Verified answer | As above |
| Partially verified | Claims the verifier downgraded show ◐ with the note "downgraded: number not found in tool output". |
| Abstained (`abstained=true`) | The answer sheet is replaced by the abstention layout (§7.4‑2). The timeline and evidence that *were* found remain visible. |
| Offline mode | The mode badge reads "Offline (deterministic)". The answer is labelled "Generated by rule‑based planner; no language model used." |
| Stale (version mismatch) | Banner: "This case reflects v11. Data is now v12." Actions: Re‑run on v12 / Keep v11. |
| Tool error | Inline in the run log as a failed step (glyph ▲, `high`) with the error summary and whether it was retried. Never hidden. |
| Empty case | "Ask a question or start from an alert." followed by recent alerts from the attention queue |

---

## 9. Component inventory

Every interactive component has these states: default, hover, focus‑visible (2 px accent outline, 2 px offset), active, disabled. Data components add: loading (static placeholder rows, no shimmer), empty (instructional copy and next action), error (what failed and how to retry), stale (version mismatch), and synthetic (hatched badge).

| Component | Variants | Additional states / notes |
|---|---|---|
| AppShell, Rail, ContextBar | rail collapsed/expanded/pinned | review‑queue badge, provenance strip |
| CommandPalette | modules / entities / cases / commands / ask | no results → "Ask instead" row |
| AskField | inline (context bar), full (copilot) | language auto‑detect shown as `EN`/`AZ` toggle, submitting, disabled (no warehouse) |
| ReadoutStrip / Readout | default, hero (`readout-xl`) | delta up/down (words + arrow glyph), not computable (missing inputs), low coverage (coverage tick partial) |
| Sparkline | neutral, with abnormal points | no data |
| AbnormalMatrix | bucket sizes | cell normal (no glyph) / severity glyphs / no data (dotted cell) |
| AttentionQueue / QueueRow | severity order | acknowledged (UI‑only flag, never written to plant systems) |
| SeverityGlyph | critical ◆, high ▲, medium ■, low ○ | always paired with text or `aria-label` |
| EvidenceGlyph | verified ●, inferred ◐, insufficient ○ | same |
| EvidenceChip `E#` | kind icon (record/sql/graph/document/computation) | hover → preview card; selected; conflicting (▲ + "conflicts with") |
| ClaimLine | verified / inferred / insufficient × basis | previewed, pinned, downgraded |
| AnswerSheet / AnswerSection | sections per investigation order | streaming, abstained, offline |
| RunLog / TraceStep | plan, tool_call, tool_result, verify, correct, synthesize, abstain, error | running, ok, error, retried; collapsed/expanded |
| TimelineStrip | lanes per entity, brush, cursor | zoomed, empty lane, events outside window (edge counter "+3 →") |
| ImpactChain / ImpactNode / ImpactLink | realized / potential / unknown | missing input "?" with reason |
| GraphCanvas / EntityNode / RelationEdge | node classes (ISA‑95 level), edge source deterministic / llm / mention | selected, in‑thread, dimmed, expanded (search around), event badge |
| EntityInspector | entity types | loading, record provenance list |
| EvidenceDrawer / EvidenceCard | per kind | collapsed / expanded / in thread |
| SourceRecordView | row in context | highlighted row, column mapping hover, missing original (row deleted in newer version → note) |
| SqlBlock / FormulaBlock | read‑only, copy | long query collapse |
| DocPageView | page image + highlight | page render failed → text excerpt |
| LineageStrip | 4 hops | hop missing (e.g., computation has no file) |
| ChartFrame (ECharts) | line, bar, stacked bar, scatter, area, waterfall, gantt, heatmap, table | chart ↔ table toggle, legend, linked crosshair, no data, partial data note |
| DataTable | dense/default/comfortable | sort, filter chips, column resize, sticky header, row selected, virtualised |
| FilterChip / FacetHistogram | include / exclude | cleared |
| TimeRangePicker | presets, PI expressions, absolute | invalid expression message |
| ScenarioLever / DeltaReadout / QuantileBand | observed vs user‑set | out of observed range warning |
| ReviewPair (Data Hub) | alias / column mapping | accepted, rejected, skipped |
| PipelineStages | 6 stages | running, done, failed, needs review |
| ReportPreview / TitleBlock | paginated | exporting, export failed |
| Badges | Synthetic (hatched), Mode LLM / Offline, Version | — |
| Button | primary (accent fill), secondary (border‑strong outline), ghost, danger (critical fg outline) | loading (label kept, spinner glyph), disabled |
| Input, Select, Checkbox, Radio, Segmented, Tabs | — | invalid (critical fg + message), read‑only |
| Tooltip, Popover, Menu, Dialog, Toast | — | toasts only confirm actions ("Mapping accepted"); errors live where they happened |

Copy rules:
* Sentence case throughout, active verbs, and the same verb through a flow ("Publish version" → "Version v12 published").
* Errors say what happened and what to do, and do not apologise.
* Numbers always carry units.
* Azerbaijani strings carry `lang="az"`.

---

## 10. Data visualisation and graph

### 10.1 Rules

* **Form follows the job:**
  * KPI → readout, not a gauge or donut.
  * Change over time → line.
  * Composition at a moment → bar or stacked bar.
  * Loss walk (planned time → availability → performance → quality losses → OEE) → waterfall.
  * Events and durations → gantt/timeline.
  * Asset × time abnormality → matrix with glyphs.
  * Distribution / Monte Carlo → quantile band or histogram.
* **One y‑axis per chart, always.** Two measures means two vertically aligned charts sharing the x‑axis and crosshair.
* **Marks:**
  * 2 px lines, markers ≥ 8 px, a 2 px surface‑coloured gap between adjacent bars and stack segments, a 2 px surface ring on overlapping points.
  * Bars are square‑ended at the baseline with a 2 px rounded data end.
* **Recessive chrome:** y gridlines only, `viz-grid`. Ticks use `tick` type, and axis titles carry units.
* **Labels and legends:** direct labels for ≤ 4 series. A legend always appears for ≥ 2 series. Text is never drawn in series colour; text uses text tokens and a colour swatch carries identity.
* **Annotations:** thresholds and normal envelopes are `viz-band` plus a dashed `viz-axis` line labelled in words. Anomaly points get severity glyph shapes. The time cursor is the ink line. Forecasts are dashed with a band.
* **Evidence binding:** every chart lists its `E#`s under the title. Clicking a point opens the evidence that produced it (from the `ChartSpec.evidence_ids` mapping).
* **Table view:** every chart has `t` to toggle a data table, which doubles as the screen‑reader alternative.

### 10.2 Charting library decision

| Library | Rendering | Large time series (sensor data) | Linked charts / brushing | Custom marks (gantt, waterfall, glyph markers) | Theming from tokens | A11y aids | Verdict |
|---|---|---|---|---|---|---|---|
| **Apache ECharts** | Canvas (or SVG) | Built‑in `sampling: 'lttb'`, `large` mode, progressive rendering | `echarts.connect(group)` shares axisPointer; `dataZoom`; `brush` | `custom` series with `renderItem` (gantt, glyphs); waterfall via stacked bar | Theme object built at runtime from CSS vars | `aria` option with auto description and **decal patterns** (texture for CVD / print) | **Chosen** |
| visx | SVG (D3 primitives) | Large point counts in SVG need hand‑made canvas fallbacks | Build yourself | Unlimited (it is primitives) | Native | Build yourself | Too much bespoke work for a 9‑module hackathon build. Its strengths are covered by our small hand‑drawn SVG pieces. |
| Recharts | SVG | Weak ceiling for large series (third‑party comparisons rate SVG Recharts below canvas libraries) | Limited `syncId` | Awkward for gantt and custom glyphs | Props | Minimal | Rejected |
| Plotly.js | SVG + WebGL | Strong (WebGL) | Good | Good | Its own visual language is hard to strip | Moderate | Rejected: heavy bundle and a recognisable "Plotly look"; the spec only suggests it |

Implementation notes:
* Import from `echarts/core` with only the charts and components used: Line, Bar, Scatter, Custom, Heatmap; Grid, Tooltip, AxisPointer, DataZoom, Brush, MarkLine, MarkArea, Dataset, Aria; CanvasRenderer.
* Use the SVGRenderer for report export, where crisp vectors matter.
* Wrap ECharts in one `ChartFrame` client component (dynamic import, `ssr: false`) that reads tokens via `getComputedStyle` and re‑themes on `data-theme` or media change.
* Pin the exact version at install, and measure the bundle size then. No size number is claimed here.

Small hand‑built SVG (no library) is used for sparklines, glyphs, the timeline ruler and impact‑chain link strokes, because those must follow the line grammar exactly.

### 10.3 React Flow

* Use custom node types per ontology class: Site, Line, Equipment, Component, Sensor, Event (downtime / failure / work order), Batch, Order, Customer, DocChunk, and ImpactStage.
* **Nodes:** 2 px radius, `bg-surface`, a 1 px `border-strong` outline, and the class shown by a small monochrome icon and label. **No class colours**: the class is text and icon, colour stays free for state. Severity or event badges sit at the top‑right corner, and evidence state shows as a glyph.
* **Edges:** `smoothstep` paths with a 1.5 px stroke in `text-secondary`. The dash array comes from the line grammar: solid (deterministic), `5 3` (`source="llm"` or inferred), `1 3` (mentions / unverified). Relation labels appear on hover or when in thread.
* **Ontology‑driven, never hardcoded:** node rank, label fields and facets come from `backend/nexus/semantic/ontology.yaml`. `layout_rank` becomes the elk `partitioning.partition`, `display_props` become the node's key readouts (at most 2 on the node, the rest in the inspector), and `department` (the values the ontology declares, currently production, maintenance, engineering, quality, supply_chain, sales, documentation, corporate) is a text facet for cross‑department filtering, not a colour. An unseen class with no `layout_rank` falls into the last partition.
* **Layout:** elkjs `layered` with partitioning by `layout_rank` (ISA‑95 level) for asset graphs, and `layered` direction RIGHT for the impact chain. Layout is computed in a Web Worker for more than 150 nodes.
* **Keyboard:** nodes are focusable in DOM order by layer. Arrow keys move along edges (a custom handler), `Enter` opens the inspector, `x` runs search around. Pan and zoom have buttons as well as gestures (WCAG 2.5.7).
* Show the minimap only above 60 nodes. Disable `fitView` animation under reduced motion.

---

## 11. Accessibility (WCAG 2.2 AA, binding)

* **Contrast:** enforced by `build-tokens.mjs` (text ≥ 4.5:1, non‑text ≥ 3:1, both themes); CI runs `--check`. Chart marks are ≥ 3:1 on the surface (measured).
* **Never colour alone:** severity = glyph shape + text, evidence = glyph fill + stroke style + text, series = legend or direct label + optional ECharts decal texture. Forced‑colors mode keeps stroke styles (solid/dashed/dotted) and glyph shapes, so the trust grammar survives Windows High Contrast. Test with `forced-colors: active`.
* **Keyboard:**
  * Every action is reachable. Focus order follows the visual pane order.
  * Each pane is a landmark region with a heading. `F6` cycles panes; skip links go to "Answer", "Evidence" and "Timeline".
  * Graph and timeline have keyboard models (§10.3, §7.3).
  * Character shortcuts can be disabled or remapped.
* **Focus:** 2 px accent outline with 2 px offset, never removed. On dark backgrounds the accent is `#8AACEE` (≥ 6.4:1, measured).
* **Targets:** at least 24×24 px (WCAG 2.5.8). Compact rows are 28 px, and glyph‑only buttons get 24 px hit areas.
* **Reduced motion:** all durations become 0, there are no animated pans or re‑layouts, and the run log does not auto‑scroll.
* **Screen readers:**
  * Streaming steps go through `aria-live="polite"`, throttled to at most one announcement per 2 s, with a final summary.
  * Claims are list items whose accessible name includes the status ("verified claim: …").
  * Each `E#` chip is a link with a full accessible name ("Evidence E4, SQL query on main.downtime_event, 3 rows").
  * Charts have an ECharts `aria` description plus the table view. The graph has a list view twin.
* **Language:** Azerbaijani content gets `lang="az"`. UI strings are externalised for EN and AZ. Layouts tolerate 30 % text expansion.
* **Zoom and reflow:** usable at 200 % text size. Reflow at 320 CSS px for reading views (Copilot answers, evidence detail, reports). Dense analytical canvases (graph, matrix) may scroll in two dimensions, which WCAG 1.4.10 permits for data tables and diagrams.
* **Time limits:** none. **Errors:** inline, with what happened and how to fix it.

---

## 12. Responsive rules

| Width | Behaviour |
|---|---|
| ≥ 1600 | Rail expanded, compact density default, Case Board with all panes visible and a 420 px evidence drawer |
| 1280–1599 | Rail collapsed (56 px), Case Board three columns (answer / chain+graph+charts / evidence) |
| 1024–1279 | Two columns. The evidence drawer becomes an overlay (`e2`, right, 420 px or 90 vw). The timeline strip stays on top. |
| 768–1023 | Single column with pane tabs (Answer · Timeline · Impact · Graph · Evidence) that keep selection and time across tabs. The graph is read‑only with pinch zoom. |
| < 768 | **Brief mode:** context bar collapses to scope + time + provenance badges. Command Center shows the readout strip as a 2‑column list plus the attention queue. Copilot answers and evidence cards are fully readable. Graph editing, the what‑if lever panel and Data Hub review show "Open on a larger screen to edit", with read‑only summaries. 16 px side gutters; no horizontal page scroll (tables scroll inside their own region). |

* Touch: hover previews become tap‑to‑preview, and a second tap pins.
* Long‑press on a claim pins the thread.
* Print (reports): light tokens forced, no rail or context bar, the title block on every page, and evidence appendix links shown as text locators.

---

## 13. Banned patterns

* Purple‑blue gradients, gradient washes, glassmorphism, blur backdrops, glow.
* Default shadcn look. If shadcn or Radix primitives are used for behaviour (dialog, menu, popover), every visual is restyled from tokens. The stock Tailwind palette is removed by the theme bridge.
* Card soup: grids of identical rounded boxes. KPI cards. Shadow under in‑flow panes.
* Chat bubbles, avatars for the AI, "typing…" dots, anthropomorphic copy ("I think…").
* All‑caps tracked eyebrow labels. Mono for generic labels. `→` appended to button text. Middle‑dot‑joined meta strings as decoration (the provenance strip uses separate badges).
* Gauges and donuts for KPIs, dual y‑axes, rainbow scales, red/green diverging scales.
* Blinking or pulsing alarms, entrance animations, shimmer skeletons, confetti.
* Any number, confidence, probability or citation that did not come from the backend response. Placeholder values in production views. Model scores without a validation badge.

---

## 14. Frontend integration checklist

```ts
// app/layout.tsx
import { Archivo, IBM_Plex_Mono } from "next/font/google";
const archivo = Archivo({ subsets: ["latin", "latin-ext"], axes: ["wdth"], variable: "--font-archivo", display: "swap" });
const plexMono = IBM_Plex_Mono({ subsets: ["latin", "latin-ext"], weight: ["400", "500"], variable: "--font-plex-mono", display: "swap" });
// <html lang={locale} className={`${archivo.variable} ${plexMono.variable}`} suppressHydrationWarning>
// A tiny inline script in <head> sets data-theme from localStorage (wrapped in try/catch) before paint, so the page never flashes the wrong theme.
```

```css
/* app/globals.css */
@import "tailwindcss";
@import "../design/tokens.css";          /* if frontend/design stays at this path: adjust relative import */
@import "../design/tailwind-theme.css";
```

* Utilities: `bg-surface`, `bg-canvas`, `text-primary`, `text-muted`, `border-line`, `border-line-strong`, `text-sev-critical-fg`, `bg-ev-verified-subtle`, `text-readout`, `rounded-xs`, `shadow-e1`, `font-mono`. Archivo width: `font-stretch: var(--nx-type-readout-width)` (or `[font-stretch:75%]`).
* ECharts theme: build from `getComputedStyle(document.documentElement).getPropertyValue('--nx-viz-cat-1')` and the other viz tokens.
* **Visual QA** (browser screenshots per module in both themes, at 1600, 1280, 1024, 768 and 390 px):
  * forced‑colors check
  * keyboard‑only walkthrough of the Case Board
  * axe scan
  * `node frontend/design/build-tokens.mjs --check`

---

## 15. Verification log and known gaps

**Measured in this work:**
* Font glyph and feature coverage: parsed Google Fonts TTFs in memory with fontTools.
  * Archivo, IBM Plex Sans/Mono, Geist, Barlow, Public Sans, Hanken Grotesk, Schibsted Grotesk, Onest, JetBrains Mono, Martian Mono and Spline Sans Mono contain U+018F/U+0259.
  * Atkinson Hyperlegible Next and Instrument Sans do not (confirmed in the cmap). Red Hat Mono and Golos Text also failed a Google Fonts subset request for the schwa; that was not confirmed in the cmap.
  * GF_Latin_Core (googlefonts/glyphsets) lacks the schwa, so "on Google Fonts" does not imply Azerbaijani support.
* The token contrast gate (212 pairs, 0 failures) and the categorical, sequential and diverging validations (§6.4).
* `frontend/design/specimen.html` is a token specimen with clearly placeholder content. I rendered it with headless Chrome:
  * Light and dark at 1600 px. Archivo at width 75 % reads cleanly at 36 px, and the Azerbaijani line renders in Archivo with no fallback glyphs.
  * A 390 px iframe: document `scrollWidth` = 390, so there is no horizontal page scroll. The context bar and readout strip scroll inside their own regions.

**Design judgements, not measurements:** the direction scores (§3), density defaults, and the motion durations.

**Gaps:**
* The design has not yet been validated in the running app. The WF3 frontend does not exist yet, so the per‑module screenshot QA in §14 is still to do; only the specimen was checked.
* The specimen's timeline uses a stretched SVG (`preserveAspectRatio="none"`), which distorts round glyphs. The real timeline must position glyphs in unscaled coordinates.
* Archivo at width 75 % has not been checked below 36 px. Keep condensed widths for readouts only.
* Siemens, Sight Machine and Anduril notes rest on marketing‑level public material (stated per reference).
* Backend contract gaps that limit the Case Board are filed as contract change requests: typed `timeline` and `impact_chain`, `Finding.id`, an evidence conflict flag, chart annotations, and `Answer.entities` / `time_window`.

### Sources
* Palantir Vertex: https://palantir.com/docs/foundry/vertex/graphs-explore/ , https://palantir.com/docs/foundry/vertex/graphs-display-options/
* Palantir AIP Logic: https://palantir.com/docs/foundry/logic/getting-started/ ; AIP Threads: https://palantir.com/docs/foundry/threads/overview/ ; Agent tools: https://www.palantir.com/docs/foundry/agent-studio/tools/
* Cognite Industrial Canvas: https://docs.cognite.com/cdf/explore/canvas ; https://www.cognite.com/en/industrial-canvas
* Siemens Insights Hub Monitor: https://xcelerator.siemens.com/global/en/all-offerings/solutions/i/insights-hub-monitor.html ; https://www.siemens.com/en-us/products/insights-hub/solutions/
* Sight Machine: https://www.assemblymag.com/articles/100151-video-sight-machine-expands-ai-platform-for-factory-operations ; Microsoft‑hosted Factory CoPilot brief: https://query.prod.cms.rt.microsoft.com/cms/api/am/binary/RW1l4g6
* AVEVA PI Vision: https://docs.aveva.com/bundle/pi-vision/page/1009779.html ; feedback portal https://pisystem.feedback.aveva.com/
* Anduril Lattice: https://developer.anduril.com/samples/overview ; https://www.elastic.co/docs/reference/integrations/anduril_lattice
* Bloomberg: https://www.bloomberg.com/company/stories/how-bloomberg-terminal-ux-designers-conceal-complexity ; https://www.bloomberg.com/company/stories/bloombergs-customer-centric-design-ethos ; https://www.fastcompany.com/3051883/the-bloomberg-terminal
* Linear: https://linear.app/now/how-we-redesigned-the-linear-ui ; https://linear.app/changelog/2024-03-20-new-linear-ui
* ISA‑101 / HP‑HMI: https://blog.isa.org/the-high-performance-hmi ; https://control.com/technical-articles/going-gray/ ; https://docs.inductiveautomation.com/docs/8.3/ignition-modules/vision/common-tasks-in-vision/high-performance-hmitechniques.md
* Grafana Explore: https://grafana.com/docs/grafana-cloud/learn-and-build/telemetry-signals/use-signals-together/navigation-between-signals/ ; https://docs.aws.amazon.com/grafana/latest/userguide/explore.html
* IBM Carbon data viz colour: https://carbondesignsystem.com/data-visualization/color-palettes/ ; https://medium.com/carbondesign/color-palettes-and-accessibility-features-for-data-visualization-7869f4874fca
* Observable Framework: https://observablehq.com/framework/what-is-framework
* Vercel Geist: https://vercel.com/geist
* ECharts performance: https://www.mintlify.com/apache/echarts/guides/performance ; benchmark (vendor, treat with caution): https://apexcharts.com/blog/javascript-chart-library-benchmark/
* Google Fonts glyph sets: https://github.com/googlefonts/glyphsets ; Atkinson Hyperlegible Next: https://fontsource.org/fonts/atkinson-hyperlegible-next/about
