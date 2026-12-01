# NexusFactory AI — Technical Research

_Compiled 2026-12-01. Scope: decide what we adopt, adapt or reject. This is not a literature survey._
_How it was made: web search plus page fetches. Vendor case studies are self-reported, and this document says so wherever it uses one.
Figures that come only from secondary sources are marked **(secondary)**. Treat these figures as context. Never use them as inputs to our calculations._

---

## 1. Executive summary

### 1.1 Where the field has converged

Every credible industrial deployment we reviewed has the same shape:

- **Contextualized data.** Data sits in a governed model or graph (Cognite CDF, Palantir Ontology, Mahindra's Neptune KG, Apollo's Redshift warehouse).
- **Narrow typed tools.** A small set of agents calls specific tools over that data.
- **Deterministic computation.** Numbers are computed by code, not by the model.
- **Human review** of conclusions.

None of these deployments lets an LLM invent the data model or compute numbers. That matches the architecture in our ARCHITECTURE.md: deterministic core, LLM at the edges, everything as evidence. The research supports keeping it.

The two things we can do better than the published systems, and should demonstrate:

1. **Claim-level verification.** Every number and citation is checked mechanically against tool outputs.
2. **Cross-domain impact.** The chain runs equipment → production → inventory → orders → money, using explicit business rules.

### 1.2 Decisions by module

| Module | Adopt | Adapt | Reject (for now) | Why |
|---|---|---|---|---|
| **Ingestion** | Verbatim raw layer + record-level lineage (`_record_id`). Profiling. Synonym, fuzzy and value-profile schema mapping. Human queue for ambiguous aliases (Cognite "contextualization" with human approval) | LLM-assisted mapping only as a *suggestion* with a score, never auto-confirmed below threshold. Use the cheap model `gpt-6-luna`, batched | LLM-generated canonical schema | Generalization and auditability. Cognite and Palantir both put a governed model between raw data and AI |
| **Semantic layer** | Wren-AI-style MDL ideas: models, typed relationships (join cardinality), calculated fields, **metrics as first-class definitions**. Palantir idea: "ontology = the tool surface" | KPI formulas compiled deterministically to SQL from YAML. Text-to-SQL is only the fallback for questions no metric covers | Adopting the Wren engine itself (DataFusion/Rust, Docker GenBI) | We need DuckDB, local and small. MDL *concepts* deliver most of the accuracy gain |
| **Knowledge graph** | Deterministic KG from validated tables (ISA-95 hierarchy, temporal edges `valid_from/valid_to`, `record_ids` on every edge). This is what Mahindra and Cognite describe | KAG's "mutual indexing": doc chunk ↔ entity `MENTIONS` edges. DRIFT-style "primer then local follow-ups" for open questions | GraphRAG / LightRAG LLM-extracted graphs as source of truth. Leiden community reports | Our relationships exist in structured data. LLM extraction is costly, nondeterministic and unverifiable. Our doc corpus is small |
| **Text-to-SQL** | Schema linking by retrieval over column descriptions + **value index** (entity aliases, category values). SQLGlot guard. EXPLAIN dry run. Execution-feedback repair loop (≤2 retries). Few-shot from verified SQL pairs | Multi-candidate + execution-result voting only on retry or for hard queries | Fine-tuned SQL models, big multi-agent SQL pipelines | BIRD/Spider 2.0 results: schema/value grounding plus execution feedback give the largest gains. Spider 2.0 shows raw enterprise schemas break even strong models, so the semantic layer matters most |
| **Document RAG** | BM25 + dense + **RRF (k=60)**. Heading-aware, page-anchored chunks. Metadata filters. Contextual chunk headers (Anthropic contextual retrieval) | Contextual prefix generated **deterministically** (doc title, section path, entities mentioned) with optional LLM summary at build time. Rerank: LLM listwise rerank (`gpt-6-luna`) online, `bge-reranker-v2-m3-int8` (0.57 GB, Apache-2.0, multilingual) offline | BGE-M3 local embeddings (2.2 GB, over our disk and size budget). Jina v2 multilingual reranker (CC-BY-NC) | Contextual retrieval is the best-documented cheap gain. Azerbaijani requires a multilingual reranker |
| **Agent orchestrator** | Single bounded state machine: classify → resolve entities → plan → parallel tools → verify → correct → synthesize/abstain. Pattern used by Apollo (router + specialists) and Mahindra (2 agents) | CRAG-style evaluator: if retrieval or tool evidence is insufficient or ambiguous, rewrite the query or *switch engine* (SQL ↔ graph ↔ docs). No web search. Plan emitted as a typed, KAG-like "logical form" (JSON plan of tool calls) | Agent swarms. LangGraph as a hard dependency (optional later) | Apollo: three agents first gave >60 s responses, so they had to prune workflows. Fewer hops means latency and reliability |
| **Verifier** | Deterministic: (1) every `[E#]` exists in the ledger; (2) every number in the narrative matches a tool output within rounding/units, or is produced by a `compute` tool; (3) cause statements carry `CauseBasis` | LLM claim decomposition + entailment check (Self-RAG IsSup/IsRel idea, prompt-based) on *only* the cited evidence, with structured output. Downgrade to `inferred`, or drop | Self-RAG fine-tuning. LLM-only "confidence scores" | FActScore/ALCE line: decompose-then-verify works, but decomposition quality changes scores. Keep the deterministic checks primary |
| **Analytics** | ISO 22400-style OEE (A × E × Q) aggregated as ratio of sums. MTBF/MTTR with explicit window and censoring. Robust z/MAD. Isolation Forest. PELT (ruptures). Weibull/KM with censoring (scipy). Rolling-origin temporal CV | Predictive models (LightGBM) only when event counts allow. Always compared against base-rate and Weibull baselines | Deep-learning PdM (no torch; data too small). Reporting a probability without calibration evidence | Spec rule: never fabricate predictive reliability |
| **UI** | Evidence-first: claim → evidence chips → original row/page. Show SQL, formula, graph path (Palantir and Apollo "explainer" pattern). Status badges Verified/Inferred/Insufficient | Canvas-like investigation workspace (Cognite Industrial Canvas idea) built on our timeline + subgraph + charts | Free-form chat-only UI | Trust and inspectability are product requirements |

---

## 2. Per-system notes

### 2.1 Apollo Tyres — Manufacturing Reasoner (AWS Bedrock Agents)

Public information comes from a vendor-co-authored AWS blog and a ZenML LLMOps summary.

**Architecture:**
- A primary orchestration agent classifies question complexity and routes the question.
- Specialist agents: a "complex transformation engine" agent, a multi-step RCA agent, an **explainer agent** (Claude Haiku) and a **visualization agent** (Claude Sonnet, writes Plotly code).
- The explainer outputs an evidence section, a step-by-step explanation of the queries it executed, and a conclusion that references Redshift records.
- The explainer and visualization agents run in parallel.

**Data:**
- Curing-press IoT streams into an S3 data lake, with Amazon Redshift as the analytical store.
- A Bedrock Knowledge Base (OpenSearch) holds *records of {question, transformation script, metadata}*. In effect this is a retrieval-augmented library of verified analysis recipes.
- Guardrails are applied on top.

**Results (self-reported):**
- RCA time fell from up to 7 h to under 10 min.
- Manual effort fell by 88%.
- A target of about INR 15M per year in savings. This is a target, not a realized figure.
- Coverage: more than 250 presses.

**Lessons:** the first version took >1 min across three agents. Responses fell to 30–40 s after changing models and disabling unused workflows. Generated chart code often failed on large data.

**What we take:**
- (a) An "explainer" that cites executed queries and records. Our verifier and evidence panel already do this.
- (b) A **library of verified query recipes** retrieved as few-shot examples. Our eval and Text-to-SQL "SQL pairs" serve this role.
- (c) Charts come from **typed ChartSpec, not LLM-generated code**. This avoids the failure mode Apollo reported.
- (d) Latency budget discipline: minimize sequential LLM hops.

### 2.2 Mahindra — Industrial Data Fabric + Process Investigation Agent (AWS)

Public information comes from an AWS for Industries blog (2026-09) and a summary page. The full article body could not be fetched, so detail is thin.

**Architecture:**
- SCADA/MES/operational data unified into a **contextualized knowledge graph (Amazon Neptune)** that preserves machine–process–material–operator relationships.
- SageMaker anomaly models, Athena for time-series analysis, and OpenSearch for documents (P&IDs, historical RCA reports).
- Two agents on Bedrock AgentCore:
  - an **Operations Advisor** (shift briefings, machine health);
  - a **Process Investigation Agent** that correlates time-series data, KG relationships and historical RCA patterns.
- Published example: a topcoat defect traced upstream through the graph to a pre-treatment tank chemical imbalance three process stages earlier.

**Results (self-reported):** MTTR −20%, "horizontal deployment" 30% faster.

**What we take:** *upstream traversal along process-flow edges (FEEDS) within a time window* is the core RCA move, followed by checking anomalies on the upstream assets and retrieving similar historical incidents and documents. That maps directly onto our `equipment_dependency` + temporal graph + anomaly + doc tools. Also keep the split between "monitoring/briefing" and "investigation" agents. In our system these are two orchestrator *modes*, not two agents.

### 2.3 Cognite Data Fusion (CDF) + Atlas AI + Industrial Canvas

Public information is mostly vendor marketing; there is no independent technical evaluation.

**How it is built:**
- CDF builds an **Industrial Knowledge Graph** from heterogeneous OT/IT sources through "contextualization": entity matching of tags and time series to assets, P&ID parsing, and similar steps.
- Contextualization uses ML-suggested matches that humans approve.
- Atlas AI is a low-code **agent workbench**. Its agents use purpose-built tools (query assets, time series, work orders, documents) over the KG, under the same permissions as the user.
- 2025-09 release: "agentic knowledge graph queries" (multi-step).
- 2026 releases: agents embedded in Industrial Canvas and Charts, RCA workflows in Canvas, Fabric OneLake zero-copy integration.

**What we take:**
- (a) **Entity-matching suggestions + human approval** as a first-class workflow. This already matches our `meta.entity_aliases.status` queue.
- (b) Tools are typed, permission-scoped and read-only.
- (c) The **Canvas** idea for the Investigation Workspace: a pinned board of evidence items (timeline, subgraph, chart, doc snippet), each linked to its source.
- (d) Equipment-class "templates" for RCA (see Aker BP).

**What we reject:** reproducing a time-series database or a P&ID parsing stack. Neither is needed for our file-based scope.

### 2.4 Aker BP — AI-supported RCA (on Cognite)

Sources are Aker BP and Cognite press releases plus a Cognite Hub article, so the claims are self-reported.

- Agents identify relevant information, build **cause maps** and suggest RCA steps.
- They use **Equipment Reliability Templates per equipment class and per repeatable failure mode**, with a **human reviewing the assessment**.
- Claimed time saving: >70% (unverified).
- 2026-03: an anomaly-detection program with NVIDIA, aiming for an agent that detects an anomaly, gathers drawings and maintenance history, and proposes a path forward.

**What we take:**
- Structure RCA output as a **cause map**: a hypothesis tree where each node has a `CauseBasis` (documented / statistical / temporal / hypothesis) and evidence ids.
- Make failure-mode **templates data-driven**: derived from `failure.failure_mode` frequencies and documents, never hardcoded per demo.
- RCA output is advisory and always needs a human sign-off.

### 2.5 Palantir Foundry / AIP

Source: Palantir's public documentation, which is good quality.

**The Ontology:**
- Rows become **objects**, columns become **properties**, relationships become **links**.
- **Functions** hold server-side logic.
- **Actions** are typed, validated writebacks with submission criteria.

**How AIP Logic and Agent Studio give LLMs tools:** query objects (filter, aggregate, traverse links), call function, apply action, calculator. An Ontology MCP exposes object types, actions and query functions to external agents, with scopes.

**What we take:**
- (a) **The semantic layer *is* the tool surface.** Tools are generated from ontology classes and metrics: `get_entity`, `traverse(rel, time)`, `metric(name, filters, grain)`. This is better than raw SQL everywhere.
- (b) A **calculator/compute tool**, so derived numbers have provenance.
- (c) "Actions" become **proposed actions only**, rendered as recommendations with an approval stub. We never write back. That satisfies the read-only rule.

**What we reject:** a writeback/action framework.

### 2.6 Siemens Industrial Copilot

Public information is press material (2025). We found no 2026 technical architecture.

- Operations Copilot: machine data Q&A and error resolution for operators.
- Maintenance Copilot built on Senseye PdM, on Azure.
- An orchestrator deploying specialized agents across copilots.
- Claim: about 25% less reactive maintenance time in pilots (self-reported).

**What we take:** little technically. Mainly the confirmation that the market is moving toward role-specific copilots, an orchestrator, and PdM signals feeding maintenance guidance. Treat Siemens as positioning, not a design source.

### 2.7 Microsoft GraphRAG, DRIFT search, LazyGraphRAG

**GraphRAG** (arXiv 2404.16130):
- An LLM extracts entities and relations from text, Leiden clustering forms communities, and an LLM writes community reports.
- **Global search** maps-reduces over the reports and suits "sensemaking" questions. **Local search** works around entities.
- Indexing is expensive: many LLM calls per chunk.

**DRIFT search:**
- Starts from the community reports: an initial answer plus follow-up questions.
- Then runs each follow-up as a *local* search.
- Microsoft reports DRIFT beat local search on comprehensiveness (78%) and diversity (81%) on 50 local questions. The judging was done by an LLM.

**LazyGraphRAG:**
- Defers LLM work to query time and uses cheap NLP concept graphs at index time.
- Microsoft claims quality comparable to Global Search at >700× lower query cost (self-reported).

**Decision:** do not build an LLM-extracted entity graph. Our entities and relations come from tables, and an LLM graph would be unverifiable. Two ideas are worth adapting:
- (1) **DRIFT's control flow** for broad questions ("what's wrong with line 2 this month?"):
  1. Build a deterministic **primer**: per-asset or per-line KPI and anomaly summary cards computed by SQL.
  2. Have the LLM generate 2–4 follow-ups.
  3. Run them as targeted tool calls.
- (2) **Lazy** document concepts: noun-phrase and entity co-occurrence at index time, with LLM work deferred to query time.

### 2.8 LightRAG (HKUDS, arXiv 2410.05779)

- Graph-augmented RAG with **dual-level retrieval**. The query is split into *low-level keywords* (specific entities and relations) and *high-level keywords* (themes).
- Each level is matched against vector-indexed entity and relation descriptions.
- The index updates incrementally.
- Cheaper than GraphRAG, but still relies on LLM extraction of the graph.

**What we take:** the **dual-level query analysis**. The planner extracts (a) entity mentions, which go to the entity resolver over aliases (fuzzy + embedding), and (b) thematic intents (failure mode, quality, delivery), which select metrics, relations and doc filters. We also embed node labels, aliases and relation descriptions, so entities can be linked cross-lingually (AZ/EN).

**What we reject:** LightRAG's LLM graph extraction and its library.

### 2.9 KAG — Knowledge-Augmented Generation (Ant Group, arXiv 2409.13731, OpenSPG/KAG)

- **KAG-Builder:** a schema-constrained KG with **mutual indexing** between graph nodes and source text chunks.
- **KAG-Solver:** a **logical-form-guided hybrid solver**. A question becomes a plan of typed operators (retrieval, sort, math, deduce, output) that are executed by graph lookups, text retrieval or numeric computation.
- **Knowledge alignment** uses semantic relations such as isA and partOf.
- Built for professional domains (finance, medicine) where GraphRAG-style fuzziness is unacceptable.

**What we take:**
- **Logical-form planning.** The planner outputs a typed JSON plan (`[{op: "metric", ...}, {op: "traverse", ...}, {op: "compute", ...}]`) that is validated against the tool registry before execution. That makes plans inspectable, cacheable and testable offline.
- **Mutual indexing.** We already have this through `MENTIONS` edges and `chunk.entities`.
- Schema-constrained graph construction. This matches our CONTRACT.

**What we reject:** the OpenSPG engine itself, which is heavy.

### 2.10 Wren AI and semantic-layer Text-to-SQL

Sources: Wren docs and GitHub. The MDL engine is Apache-2.0; the GenBI UI and RLS are commercial.

**MDL (Modeling Definition Language)**, YAML/JSON, defines:
- **models** (table or SQL → named entity, with column descriptions);
- **relationships** (join type and cardinality + condition);
- **calculated fields**, **metrics** (dimensions, measures, time grain) and **views**.

The engine rewrites queries written against MDL models into physical SQL by injecting a CTE per model. Join paths therefore come from declared relationships, not from LLM guesses.

The AI pipeline:
1. Index the MDL into a vector store.
2. Retrieve relevant models and columns (schema linking).
3. Add SQL-pair examples and instructions.
4. Generate SQL.
5. Validate by dry run, then correct.

**What we take:**
- (a) `semantic_layer.yaml` with descriptions, synonyms (AZ/EN), declared joins with cardinality, metrics with time grain. This is the single source for the KPI tool and the SQL prompts.
- (b) The LLM writes SQL only against a **curated view surface**: canonical `main.*` tables with descriptions. It never sees `raw.*` or `meta.*` unless asked about lineage.
- (c) **Join-cardinality checks.** Warn on fan-out, where a 1:N join is aggregated without pre-aggregation. Fan-out is a classic double-counting bug.

---

## 3. Methods

### 3.1 Text-to-SQL accuracy: current practice

**What the benchmarks show:**
- **BIRD:** human data engineers reach 92.96% EX on the test set. The best single-model system reported in 2026 (Gemini-SQL2, about 80% EX) has no public details **(secondary)**.
- **Spider 2.0** (enterprise schemas, multiple dialects, workflows): accuracy is far lower. The original paper's best was about 31% (Spider 2.0-Lite), and leaderboard entries in 2026 sit around 30–40%+ depending on subset. ReFoRCE (self-refinement with bounded retries) has been at or near the top.
- **Annotation errors:** a January 2026 study (arXiv 2601.08778) reports large annotation-error rates in BIRD Mini-Dev and Spider 2.0-Snow. "Human-level" claims are therefore unreliable. Use **our own** ground-truth questions.

**Methods that consistently help:**
1. **Schema linking with high recall.** SchemaGraphSQL, AutoLink and CHESS all point the same way: recall matters more than precision. The "Death of Schema Linking?" paper (Distillery, arXiv 2408.07702) shows strong LLMs tolerate extra columns. Our schema is small, so **send all relevant canonical tables with descriptions** rather than aggressively pruning. Prune only by domain when the schema grows.
2. **Value grounding.** Map literal mentions ("Compressor A", "xətt 2", "last week") to real ids and values *before* generation, using the alias table, category values and the time resolver anchored on `as_of`. Bad literals are the largest error class in practice.
3. **Metric-first.** If the question maps to a semantic-layer metric, call the KPI tool. No free SQL is needed.
4. **Guard → EXPLAIN → execute → feedback.** Feed the parse, binder or runtime error back to the model, with at most 2 repairs. On an **empty result**, check the filters against the value index before concluding "no data". On a **suspicious result** (fan-out, more than 100% rates, negative durations), repair or flag it.
5. **Candidate selection** (CHASE-SQL, arXiv 2410.01943; self-consistency over execution results): generate 2–3 candidates and pick by result agreement. Use this only when the first attempt fails or the query has more than 2 joins, because it costs latency.
6. **Few-shot from verified pairs** (DIN-SQL, arXiv 2304.11015; Apollo's recipe library). Retrieve pairs by question similarity from a library built from *our generic eval templates*. The library must not contain heldout answers.
7. **Structured output** `{sql, tables, assumptions, time_window}`. Assumptions are surfaced in the UI.

### 3.2 Document RAG

**Hybrid retrieval:** BM25 (rank_bm25) + dense, fused with **Reciprocal Rank Fusion**, `score = Σ 1/(k + rank)`, k = 60 (Cormack et al., SIGIR 2009). RRF is parameter-light and robust to score-scale mismatch.

**Contextual retrieval (Anthropic, 2024):**
- Prepending chunk-specific context before embedding and BM25 indexing cut top-20 retrieval failure by 35% (embeddings only) and 49% (with contextual BM25).
- Adding a reranker took the reduction to 67%. The measurement is a failure rate in Anthropic's own eval.
- **Adapt:** a deterministic prefix `"{doc title} › {section path} | entities: {resolved ids} | page {n}"`, plus an optional `gpt-6-luna` one-sentence context built at build time (batch API, cacheable).

**Rerankers:**
- Online: LLM listwise rerank of top 20 → top 5 with `gpt-6-luna` (structured output of ids). Costs well under $0.001 per query.
- Offline fallback: `BAAI/bge-reranker-v2-m3-int8`. It is 0.57 GB, Apache-2.0, multilingual (Azerbaijani-capable via XLM-R), and available in our fastembed 0.9.1 (`TextCrossEncoder`).
- `Xenova/ms-marco-MiniLM-L-6-v2` (80 MB) is English-only and is a last resort.

**CRAG** (arXiv 2401.15884): a lightweight evaluator labels retrieval Correct, Incorrect or Ambiguous, then refines (strips to relevant sentences) or falls back to another source.
- **Adapt:** the evaluator is the reranker score plus an LLM relevance check. The fallback is **another engine** (SQL, graph), never the web.

**Self-RAG** (arXiv 2310.11511) needs a fine-tuned model to emit reflection tokens, so we reject it. We keep its IsRel/IsSup *questions* as verifier prompts.

**Documents are untrusted:**
- Wrap chunks in delimiters and tell the model they are data.
- Strip or neutralize instruction-like text in the snippets shown to the planner.
- Tools are read-only, so injected text cannot cause side effects. This is the main defense.

### 3.3 Evidence verification and citation faithfulness

Decompose-then-verify is the dominant paradigm: FActScore (arXiv 2305.14251), SAFE (arXiv 2403.18802). Citation quality follows ALCE (arXiv 2305.14627): citation **recall** (is each claim supported by its citations?) and **precision** (is each citation needed?). AIS (arXiv 2112.12870) defines attribution.

Caveats: decomposition choices change scores (Wanner et al., arXiv 2403.11903), and claims checked out of context lose information (DnDScore, EMNLP 2025).

**Our verifier, in order of trust:**
1. **Structural.** Every `[E#]` exists in the `EvidenceLedger` for *this* investigation. Otherwise the claim is removed.
2. **Numeric.** Extract every number and unit from the narrative and match it against values in cited evidence (`output`, `preview`, `row_count`, `inputs`), allowing rounding and %/fraction/unit conversions. A number that does not match must come from a `compute` evidence item. Otherwise the claim is downgraded or removed. This is deterministic, and it catches most hallucinated numbers.
3. **Causal language.** Claims with causal verbs ("caused", "due to") must cite evidence with `CauseBasis.documented`. Otherwise the claim is rewritten as "associated with / preceded" and marked `inferred`.
4. **Semantic entailment.** An LLM (`gpt-6.1-terra`, effort low, strict JSON) splits the answer into atomic claims, each with its cited ids, and judges `supported | partially | unsupported` using **only the cited evidence text**. Unsupported → drop. Partially → `inferred`.
5. **Cross-source consistency.** The same quantity from two sources must agree within tolerance. A disagreement becomes an explicit "contradictory evidence" finding, never silently resolved.
6. **Abstention.** If no claim of the core answer reaches `verified`, return "insufficient evidence" plus what is missing (e.g., "no cost per hour parameter in financial_parameter").

**Eval metrics we can compute:** numeric accuracy, citation recall/precision (ALCE-style, judged against ground-truth record ids), unsupported-claim rate, abstention correctness.

### 3.4 ISA-95 / IEC 62264 modelling for the KG

**Equipment hierarchy:** Enterprise → Site → Area → Work Center (Production Line / Process Cell / Storage Zone) → Work Unit. ISA-88 continues below with Equipment Module and Control Module. Our canonical schema covers Site → Line → Equipment → Component → Sensor. **Area is optional**; add it only if a source provides it.

**Part 2 resource models:** Personnel, Equipment, **Physical Asset**, Material (Class/Definition/Lot/Sublot), Process Segment, and Product definition / schedule / performance.

**Lesson most relevant to us:** ISA-95 separates the **equipment role/position** ("Compressor A on Line 2") from the **physical asset** (serial-numbered unit installed there for an interval). Our `equipment` table merges the two, which is fine for the hackathon. If sources carry serial numbers or swaps, model `INSTALLED_AT` edges with `valid_from/valid_to`. This is exactly the kind of temporal edge our graph contract already supports.

**Genealogy:** MaterialLot → consumed in ProductionRun (segment) → ProductBatch → shipped to SalesOrder. We have this through `USES_MATERIAL_LOT`, `PRODUCED` and `FOR_PRODUCT`.

**Interoperability references:** OPC UA companion spec OPC 30530 (ISA-95 common object model) and MESA B2MML. Not needed now; cite them as the extension path.

**Avoid:** full OWL axiomatization. Recent manufacturing-KG work builds on the hierarchy without it. A typed property graph plus YAML ontology is enough, and it is testable.

### 3.5 KPI definitions

The ISO 22400-2 and SEMI E10 texts are paywalled. The formulas below come from vendor docs (PTC, GE) and secondary sources, and they agree on structure.

| KPI | Definition (ISO 22400-2 naming) | Our inputs | Rules |
|---|---|---|---|
| Availability | APT / PBT (actual production time / planned busy time) | `run_time_min / planned_time_min`, or (planned − unplanned downtime) / planned | State whether planned downtime is excluded from PBT |
| Effectiveness ("Performance") | (PRI × PQ) / APT (planned run time per item × produced qty / actual production time) | `produced_qty / (run_time_h × nominal_rate_per_hour)` | Needs ideal rate. If missing → don't compute and say so. Values above 100% flag a bad ideal rate |
| Quality rate | GQ / PQ | `good_qty / produced_qty` | Rework counts as not-good unless a source defines otherwise |
| OEE | A × E × Q, equal to (ideal time for good units) / PBT | — | **Aggregate as ratio of sums** over runs/lines (time-weighted), never as an average of percentages |
| MTBF | operating time in window / number of failures in window (SEMI E10's MTBF(p) uses productive time) | runs + failures | Report n failures. If n < 3, warn. Note right-censoring at window end |
| MTTR | total repair time / number of repairs | downtime or WO start/end | Define the clock: failure→restart vs. active repair. Expose which one is used |
| Downtime | Σ duration, split planned/unplanned | `downtime_event` | Clip intervals to the query window. Merge overlapping intervals per asset |
| Throughput, capacity utilization, defect/scrap/rework rate, on-time delivery (OTIF) | standard ratios | — | Show formula, inputs, coverage (% of rows with non-null inputs) |

### 3.6 Anomaly detection and predictive maintenance with small data

**Robust z-score (Iglewicz & Hoaglin 1993):**
- z = 0.6745 · (x − median) / MAD; flag |z| > 3.5.
- Compute per asset × sensor × operating regime (e.g., running vs idle), on a rolling or trailing baseline that **excludes the evaluated window** (no look-ahead).
- If MAD = 0, fall back to IQR or mark the series "degenerate".

**Isolation Forest** (Liu, Ting, Zhou, ICDM 2008; sklearn):
- For multivariate per-asset feature vectors (rolling mean/std/slope).
- Report anomaly *ranks*, not probabilities.
- Validate on synthetic ground-truth injections. Keep `contamination` explicit.

**Change points:**
- **PELT** (Killick et al. 2012, arXiv 1101.1438) via `ruptures` (installed). Use model "l2" or "rbf", with penalty ≈ β·log(n)·σ̂², where σ̂ is estimated robustly.
- **BOCPD** (Adams & MacKay 2007, arXiv 0710.3742) only for streaming. Not needed for batch files.
- Use change points for "when did the drift start?" in timelines.

**Survival / reliability:**
- Time-between-failures per asset class with **right censoring** (assets that have not failed by `as_of`).
- Weibull fit with `scipy.stats.CensoredData` + `weibull_min.fit`, Kaplan–Meier with `scipy.stats.ecdf` (both in installed SciPy, so no lifelines needed).
- Shape k > 1 indicates wear-out, which supports PM-interval reasoning. Always report n events and the CI. Below about 5–10 events per class, report descriptive stats only.

**Supervised failure-risk models (LightGBM/XGBoost):**
- Label: "failure within next H days". Features: data strictly before the cutoff.
- **Rolling-origin temporal CV** (sklearn `TimeSeriesSplit` with `gap ≥ H`), split by time across all assets.
- Exclude post-event fields (work-order data created after the failure, post-hoc quality flags) and do not compute normalization statistics over the full series.
- Baselines: base rate, a time-since-last-failure rule, Weibull hazard.
- Metrics: PR-AUC, Brier score, calibration curve.
- Show the model's risk score **only if it beats the baselines on held-out folds**. Otherwise show the baseline with a note.
- Never show uncalibrated probabilities as probabilities.

### 3.7 Business impact of downtime

**Context figures (for narrative only, never as model inputs):**
- Siemens/Senseye *True Cost of Downtime 2024*: Fortune Global 500 companies lose about 11% of revenue, roughly $1.4T per year, to unplanned downtime. This is a survey of 181 professionals.
- Automotive: about $2.3M per hour **(secondary; not verified in the primary PDF)**.
- ABB *Value of Reliability* survey: up to $500k per hour.

**Our deterministic chain:**
1. **Lost units** = downtime_h × nominal rate (or the planned rate for that run). State which.
2. **Lost contribution margin** = lost units × (price − variable cost) from `financial_parameter` / `product`.
3. **Order exposure:** for each open order of the affected product, compute shortfall = demand − (inventory + remaining capacity before due date). Late penalty = days late × `late_penalty_per_day`.
4. **Avoid double counting:**
   - Scrap cost and lost production must not count the same units.
   - Separate **realized loss** (past) from **exposure** (at risk).
   - Separate **recoverable** (overtime capacity available) from **non-recoverable** loss.
5. Every input comes from data or `financial_parameter`. Any missing input is listed as "unavailable", and the dependent figure is not computed.

---

## 4. OpenAI model recommendations (as of 2026-12-01)

### 4.1 Current lineup and prices

Source: developers.openai.com models and pricing pages, fetched 2026-12-01. Prices are Standard tier, USD per 1M tokens, for prompts ≤272K tokens. Batch is about 50% off; Fast mode is 2×.

| Model id | Positioning (OpenAI) | In / cached in / out | Reasoning effort | Notes |
|---|---|---|---|---|
| `gpt-6.2-astra` | most capable, hardest tasks | 8.00 / 0.40 / 40.00 | low…max | Too expensive for per-query use |
| `gpt-6.2-sol` | "go-to for everyday work" | 2.00 / 0.10 / 10.00 | low…max (**rejects `none`**) | Released 2026-11-17 |
| `gpt-6.1-terra` | fast, efficient; agents | 1.00 / 0.05 / 5.00 | none…max (default medium) | "Tool calling requires the Responses API" |
| `gpt-6-luna` | most efficient, high-volume | 0.10 / 0.01 / 0.50 | none…max (default medium) | Chat Completions tools only with effort `none` |
| `text-embedding-3-small` | embeddings | 0.02 | — | 1536-d, `dimensions` param supported |
| `text-embedding-3-large` | embeddings | 0.13 | — | 3072-d. MIRACL (multilingual) 54.9 vs 44.0 for small **(secondary)** |

All four chat models have a 1.05M-token context, up to 128K output, and support structured outputs and function calling. No embedding model newer than text-embedding-3 is listed.

**Deprecations that affect us now:**
- `gpt-5`, `gpt-5-mini`, `gpt-5-nano`, `o3` and `gpt-5-pro` **shut down on 2026-12-11**. Official replacements: gpt-5 → `gpt-6.2-sol`, gpt-5-mini → `gpt-6.1-terra`, gpt-5-nano → `gpt-6-luna`.
- `gpt-4.1*` and `gpt-4o*` shut down on 2027-01-14.
- `gpt-5.4-nano` shuts down on 2027-04-01.
- **Our current `core/config.py` defaults (`gpt-5-mini`, `gpt-5`) stop working in 10 days.** See the contract change requests.

### 4.2 API choice: Responses API for OpenAI, Chat Completions adapter for later local models

From the official migration guide:
- "GPT-6 Astra and GPT-6.1 Sol require the Responses API for tool calling."
- "Starting with GPT-5.4, Chat Completions does not support tool calling with `reasoning_effort` values other than `none`."
- `gpt-6.1-terra`'s model page says tool calling requires the Responses API, and `gpt-6.2-sol` rejects effort `none`.

So **Chat Completions cannot drive our planner on current OpenAI models.**

**Design:**
- Keep the agent code API-neutral, with internal types `Message`, `ToolSpec`, `ToolCall`, `LLMResponse(usage, reasoning_items)`.
- Implement two adapters:
  - `OpenAIResponsesAdapter`: primary. Uses `text.format` json_schema strict, `tools` strict, `store=false`, and replays `encrypted_content` reasoning items across tool turns.
  - `ChatCompletionsAdapter`: for `openai_compatible` local servers (vLLM, llama.cpp, Ollama) later. This keeps the "swap in local models" requirement without architectural change.
- Use `store=false`: industrial data should not be stored server-side.
- Put the static prefix (system prompt, tool schemas, semantic-layer summary) first and keep it byte-stable. Cached input is billed at 5–10% of the normal input price.

### 4.3 Recommended model per role

| Role | Model | Effort | Why |
|---|---|---|---|
| (a) **Planner / tool calling** | `gpt-6.1-terra` | `low` (escalate to `medium` on plan-validation failure) | OpenAI's own replacement for gpt-5-mini. Agent-oriented. $1/$5. Interactive latency needs low effort. Escalate to `gpt-6.2-sol` (effort low) for multi-hop RCA, or after two failed plans |
| (b) **Text-to-SQL** | `gpt-6.1-terra` | `low`; `medium` on repair | Short structured outputs. Repair loop uses execution feedback. Escalate the 2nd repair to `gpt-6.2-sol` |
| (c) **Final synthesis** | `gpt-6.2-sol` | `low` | Best quality/cost for user-facing narrative in AZ/EN. One call per investigation |
| (c') **Verification** (claim entailment) | `gpt-6.1-terra` | `low` | Many small strict-JSON calls. A different model from synthesis reduces self-agreement bias. Deterministic checks run first |
| Utility: intent/language detection, AZ↔EN query translation, rerank, mapping suggestions, chunk context | `gpt-6-luna` | `none`/`low` | $0.10/$0.50. High-volume, simple tasks. Use Batch for build-time jobs |
| (d) **Embeddings** | `text-embedding-3-large` with `dimensions=1024` | — | Spec requires Azerbaijani + cross-lingual retrieval. Large is much stronger multilingually (MIRACL, secondary). Our corpus is small, so the cost difference is cents. 1024-d via Matryoshka keeps the index small. Fallback: `text-embedding-3-small` |
| Offline/no-key embeddings | `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` (fastembed, 0.22 GB, already configured) | — | Caveat: Azerbaijani is not in its training-language list (Turkish is). Cross-lingual quality for AZ must be measured in eval |
| Eval judge (offline only) | `gpt-6.2-sol` via Batch | `medium` | Different from the narrator where possible. Judge only claims that cannot be checked deterministically |

**Rules for embeddings:**
- Record `embedding_model` and `dimensions` in `meta.build_info` per index version.
- Never mix vectors from different models in one index. Switching provider triggers a rebuild.

### 4.4 Cost and latency reasoning

These are estimates, not measurements. Measure in WF4.

**Cost estimate for a typical investigation:**
- About 5 planner/SQL calls × (8K in, 1.5K out incl. reasoning) on Terra ≈ $0.04 + $0.04.
- 1 synthesis on Sol (15K in, 2K out) ≈ $0.05.
- Verifier ≈ $0.02.
- **Total ≈ $0.10–0.20 per investigation.** A 50-question × 4-architecture eval should cost well under $50.

**Latency:**
- No independent latency measurements for the GPT-6 family were found.
- Artificial Analysis pages show reasoning effort dominates latency. GPT-6 Luna at xhigh had about a 20 s time-to-first-answer-token, versus about 5 s for GPT-5.6 Terra at high **(secondary)**.
- Default to `low`/`none` effort on interactive paths. Run independent tools in parallel. Stream the synthesis over SSE.
- Target: ≤3 sequential LLM hops before the first streamed token. Apollo's lesson: hops, not model size, drive latency.

**Configuration (env, never hardcoded):**
- `NEXUS_LLM_MODEL=gpt-6.1-terra`, `NEXUS_LLM_MODEL_STRONG=gpt-6.2-sol`, a new `NEXUS_LLM_MODEL_FAST=gpt-6-luna`.
- Per-role effort settings.
- `NEXUS_EMBEDDING_MODEL=text-embedding-3-large` with `NEXUS_EMBEDDING_DIMENSIONS=1024`.
- Key only from `OPENAI_API_KEY`.
- Model ids are configuration, so the system survives future deprecations.

---

## 5. Public industrial datasets for validation

We downloaded nothing. Check licenses on the source page before any use, and never mix these datasets with demo data or present them as our plant data.

| Dataset | Content | License / terms | Use for |
|---|---|---|---|
| **AI4I 2020 Predictive Maintenance** (UCI #601, DOI 10.24432/C5HS5C) | 10,000 rows, **synthetic** milling-machine data: process/air temperature, torque, speed, tool wear, 5 failure modes | CC BY 4.0 | Testing ingestion on unseen schemas; failure-classification sanity checks (label it synthetic) |
| **MetroPT-3** (UCI #791, DOI 10.24432/C5VW3R) | Real metro-train air-compressor (APU) sensors: pressure, temperature, motor current, valves; documented failures | CC BY 4.0 | Robust z / IForest / change-point validation on real sensor data |
| **NASA C-MAPSS turbofan** (data.nasa.gov "CMAPSS Jet Engine Simulated Data", FD001–FD004) | Simulated run-to-failure multivariate series, train/test, RUL | US-government public data. Catalog says "No license information was provided". Simulator itself not downloadable | Survival/RUL and leakage-free temporal CV methodology |
| **Microsoft Azure PdM** (PdM_telemetry/errors/maint/failures/machines; Kaggle mirror of Microsoft sample) | Synthetic multi-table: 100 machines, hourly telemetry, errors, maintenance, failures, machine age | **License not confirmed** (Kaggle uploader-dependent; originally a Microsoft sample) | Closest match to our **multi-table** joins (telemetry ↔ errors ↔ maintenance ↔ failures). Verify the license first |
| SECOM (UCI) | Semiconductor process sensors + pass/fail | License not verified in this research (UCI datasets are typically CC BY 4.0) | High-dimensional quality analysis |
| SCANIA Component X (arXiv 2401.15199) | Real truck operational data + repair records | See paper/repository | Real-world PdM with censoring |

For held-out generalization, our own `data/heldout` synthetic variant remains primary. Public sets are for robustness checks on unseen schemas and methods.

---

## 6. References

**Industrial deployments (vendor-reported)**
- Apollo Tyres Manufacturing Reasoner — https://aws.amazon.com/blogs/machine-learning/how-apollo-tyres-is-unlocking-machine-insights-using-agentic-ai-powered-manufacturing-reasoner ; summary https://www.zenml.io/llmops-database/agentic-ai-manufacturing-reasoner-for-automated-root-cause-analysis
- Mahindra Industrial Data Fabric — https://aws.amazon.com/blogs/industries/reducing-paint-shop-downtime-with-industrial-data-fabric-on-aws/ ; https://aws-news.com/article/2026-09-10-reducing-paint-shop-downtime-with-industrial-data-fabric-on-aws
- Cognite Atlas AI — https://www.cognite.com/en/product/atlas ; https://www.cognite.com/en/resources/blog/cognite-september-2026-release ; https://www.arcweb.com/blog/cognite-atlas-ai-industrial-agent-workbench-low-code-tool-announced-cognite
- Aker BP RCA — https://hub.cognite.com/oil-and-gas-86/how-ai-supported-root-cause-analysis-rca-is-transforming-asset-reliability-at-aker-bp-the-journey-4695 ; https://akerbp.com/aker-bp-leverages-cognite-atlas-ai-to-pioneer-an-ai-first-future-in-exploration-and-production/ ; https://worldoil.com/news/2026/3/23/ai-anomaly-detection-gains-traction-offshore-as-aker-bp-deploys-cognite-nvidia-solution
- Palantir — https://www.palantir.com/docs/foundry/ontology/why-ontology ; https://palantir.com/docs/foundry/logic/blocks/ ; https://palantir.com/docs/foundry/agent-studio/tools ; https://palantir.com/docs/foundry/ontology-mcp
- Siemens Industrial Copilot — https://press.siemens.com/global/en/pressrelease/siemens-expands-industrial-copilot-new-generative-ai-powered-maintenance-offering ; https://news.siemens.com/en-us/ai-agents-manufacturing ; https://www.engineering.com/siemens-adds-ai-powered-maintenance-to-industrial-copilot/

**Retrieval / graph RAG**
- GraphRAG — https://arxiv.org/abs/2404.16130 ; DRIFT — https://www.microsoft.com/en-us/research/blog/introducing-drift-search-combining-global-and-local-search-methods-to-improve-quality-and-efficiency/ , https://microsoft.github.io/graphrag/query/drift_search ; LazyGraphRAG — https://www.microsoft.com/en-us/research/blog/lazygraphrag-setting-a-new-standard-for-quality-and-cost/
- LightRAG — https://arxiv.org/abs/2410.05779 , https://github.com/HKUDS/LightRAG
- KAG — https://arxiv.org/abs/2409.13731 , https://github.com/OpenSPG/KAG
- CRAG — https://arxiv.org/abs/2401.15884 ; Self-RAG — https://arxiv.org/abs/2310.11511
- Contextual Retrieval — https://www.anthropic.com/news/contextual-retrieval
- RRF — Cormack, Clarke, Büttcher, SIGIR 2009, https://plg.uwaterloo.ca/~gvcormac/cormacksigir09-rrf.pdf
- FastEmbed rerankers — https://qdrant.tech/documentation/fastembed/fastembed-rerankers/

**Text-to-SQL**
- Wren AI MDL — https://docs.getwren.ai/oss/concepts/what_is_mdl , https://github.com/Canner/WrenAI
- BIRD — https://bird-bench.github.io , https://arxiv.org/abs/2305.03111 ; Spider 2.0 — https://arxiv.org/abs/2411.07763 , https://spider2-sql.github.io
- Benchmark annotation errors — https://arxiv.org/abs/2601.08778
- DIN-SQL https://arxiv.org/abs/2304.11015 ; CHESS https://arxiv.org/abs/2405.16755 ; CHASE-SQL https://arxiv.org/abs/2410.01943 ; Distillery ("Death of schema linking?") https://arxiv.org/abs/2408.07702
- SchemaGraphSQL — https://aclanthology.org/2026.findings-eacl.134/ ; AutoLink — https://arxiv.org/abs/2511.17190 ; Text-to-SQL survey — https://arxiv.org/abs/2407.15186

**Verification**
- FActScore https://arxiv.org/abs/2305.14251 ; SAFE https://arxiv.org/abs/2403.18802 ; ALCE https://arxiv.org/abs/2305.14627 ; AIS https://arxiv.org/abs/2112.12870
- Claim decomposition — https://arxiv.org/abs/2403.11903 ; DnDScore — https://aclanthology.org/2025.emnlp-main.1205 ; DecMetrics https://arxiv.org/abs/2509.04483

**Standards, KPIs, methods**
- ISO 22400-2 (paywalled) — https://www.iso.org/standard/54497.html ; KPI formulas as implemented by vendors: https://support.ptc.com/help/thingworx_apps/r8.5/en/thingworx_apps/ThingWorxAppsCust/calculating_kpis.html ; https://en.wikipedia.org/wiki/Overall_equipment_effectiveness
- ISA-95 / IEC 62264 — https://www.isa.org/standards-and-publications/isa-standards/isa-95-standard ; OPC 30530 ISA-95 companion spec — https://reference.opcfoundation.org/ISA-95/v100/docs/ ; ISA-95-based manufacturing KG example — https://arxiv.org/abs/2608.24918
- SEMI E10 (paywalled) — https://www.semi.org/en/standards
- Isolation Forest — Liu, Ting, Zhou, ICDM 2008, doi:10.1109/ICDM.2008.17 ; PELT — https://arxiv.org/abs/1101.1438 ; BOCPD — https://arxiv.org/abs/0710.3742 ; ruptures — https://centre-borelli.github.io/ruptures-docs/
- SciPy censored data — https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.CensoredData.html
- Downtime cost — Siemens TCOD 2024 https://assets.new.siemens.com/siemens/assets/api/uuid:1b43afb5-2d07-47f7-9eb7-893fe7d0bc59/TCOD-2024_original.pdf ; ABB https://new.abb.com/news/detail/129763

**OpenAI**
- Models — https://developers.openai.com/api/docs/models ; gpt-6.1-terra https://developers.openai.com/api/docs/models/gpt-6.1-terra ; gpt-6-luna https://developers.openai.com/api/docs/models/gpt-6-luna ; gpt-6.2-sol https://developers.openai.com/api/docs/models/gpt-6.2-sol
- Pricing — https://developers.openai.com/api/docs/pricing ; Deprecations — https://developers.openai.com/api/docs/deprecations
- Responses migration — https://developers.openai.com/api/docs/guides/migrate-to-responses ; Embeddings — https://developers.openai.com/api/docs/guides/embeddings
- Latency comparisons (secondary) — https://artificialanalysis.ai/models/comparisons/gpt-6-luna-xhigh-vs-gpt-5-6-terra-high

**Datasets**
- AI4I 2020 — https://archive.ics.uci.edu/dataset/601/ai4i+2020+predictive+maintenance+dataset ; MetroPT-3 — https://archive.ics.uci.edu/dataset/791/metropt+3+dataset ; C-MAPSS — https://catalog.data.gov/dataset/cmapss-jet-engine-simulated-data ; Azure PdM guide — https://learn.microsoft.com/en-us/archive/blogs/machinelearning/predictive-maintenance-modelling-guide-in-the-cortana-intelligence-gallery ; SCANIA Component X — https://arxiv.org/abs/2401.15199
