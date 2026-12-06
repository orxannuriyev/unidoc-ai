NexusFactory AI — Master Development Specification
Act as an elite Principal AI Engineer, Industrial AI Researcher, Senior Software Architect, Data Engineer, and Full-Stack Developer.
Take full ownership of designing, implementing, testing, and delivering a fully functional industrial intelligence platform for an Industry 4.0 hackathon.
1. Problem Statement
Industrial enterprises store production, equipment maintenance, product quality, inventory, and sales information across disconnected files, databases, and operational systems.
When a manager asks a question such as "Why did production stop yesterday?", employees must manually collect information from multiple departments, investigate relationships, perform calculations, and prepare reports.
Build an intelligent platform that eliminates this fragmentation and enables evidence-grounded, cross-domain industrial investigations through natural language.
The minimum hackathon requirement is to demonstrate a natural-language question over multiple data sources, a correct analytical answer, and the exact source records used to generate that answer.
Our objective is to substantially exceed this requirement.
2. Product Vision
Project name: NexusFactory AI
Product category: Agentic Industrial Intelligence & Decision Support Platform.
Build an industrial intelligence system capable of answering:

* What happened?
* Why did it happen?
* What other processes were affected?
* What is the operational and financial impact?
* What could happen next?
* What actions should management consider?

The platform must go beyond conventional document chatbots and generic RAG applications.
3. Research and Technical Direction
Before implementation, conduct targeted research into real industrial AI deployments, relevant scientific literature, open-source implementations, and modern agentic retrieval architectures.
Study the approaches used by:

* Apollo Tyres Manufacturing Reasoner
* Mahindra Industrial Data Fabric and Process Investigation Agents
* Cognite Data Fusion and Atlas AI
* Aker BP industrial Root Cause Analysis
* Palantir Foundry and AIP
* Siemens Industrial Copilots
* Microsoft GraphRAG and DRIFT Search
* LightRAG
* Knowledge-Augmented Generation (KAG)
* Wren AI and semantic Text-to-SQL
* Advanced Agentic RAG and evidence verification architectures

Extract technically valuable approaches from these systems and adapt them to our problem.
Prioritize proven engineering approaches over unnecessary architectural complexity.
You have the freedom to discover and implement stronger alternatives when justified by research, reliability, performance, or implementation quality.
4. Proposed Core Architecture
Build a Hybrid Neuro-Symbolic Agentic Industrial Intelligence Architecture combining:

* Intelligent Data Integration
* Industrial Semantic Layer
* Temporal Knowledge Graph
* Adaptive Agentic Retrieval
* Semantic Text-to-SQL
* Graph-based Retrieval
* Advanced Hybrid Document RAG
* Deterministic Analytical Tools
* Evidence-grounded Generation
* Corrective Verification Workflows

Use a modular, extensible architecture that can evolve into an enterprise-grade industrial intelligence platform.
Do not force every query through the same retrieval mechanism.
Structured numerical queries should primarily use SQL and deterministic analytical tools. Relationship-oriented questions should use graph traversal. Document-oriented questions should use hybrid retrieval. Complex investigations should dynamically combine these mechanisms.
5. Intelligent Data Integration
Implement a functional data ingestion pipeline supporting:

* CSV
* Excel
* JSON
* Parquet
* PDF and technical documents

Implement:

* Automatic schema discovery
* Data profiling
* Schema mapping
* Missing-value detection
* Duplicate detection
* Data normalization
* Timestamp standardization
* Unit normalization
* Entity resolution
* Relationship discovery
* Data quality assessment
* Source metadata registration
* Record-level data lineage

Use statistical methods, deterministic validation, fuzzy matching, embeddings, and LLM-assisted semantic mapping where appropriate.
Handle inconsistent naming conventions across different data sources.
For example, Machine_01, M-001, and Compressor A may refer to the same asset. Identify potential matches, validate them, and expose uncertain mappings for human confirmation.
Preserve all original source records and ensure traceability from analytical results back to their original files, sheets, rows, or document pages.
Do not silently merge ambiguous entities.
6. Industrial Semantic Layer and Knowledge Graph
Create a domain-specific industrial ontology inspired by ISA-95 / IEC 62264 principles.
Model relevant entities such as:

* Enterprise
* Factory
* Production Line
* Equipment
* Component
* Sensor
* Production Event
* Downtime Event
* Failure
* Maintenance Work Order
* Operator
* Product
* Product Batch
* Quality Inspection
* Defect
* Inventory
* Sales Order
* Customer

Represent meaningful relationships between these entities.
Build a Temporal Industrial Knowledge Graph that supports:

* Multi-hop relationship discovery
* Asset dependency analysis
* Event timelines
* Production genealogy
* Failure propagation analysis
* Cross-department relationships
* Timestamp-aware graph traversal
* Source-level evidence attribution

Where structured relationships are available, construct the graph deterministically from validated data rather than relying entirely on LLM-generated relationships.
Create a Semantic Layer containing business definitions, KPI formulas, valid joins, entity mappings, units, temporal semantics, and relationship constraints.
Keep the analytical database and knowledge graph synchronized as data changes.
7. Agentic AI Engine
Build a stateful Agentic AI Orchestrator capable of dynamically planning and executing industrial investigations.
Implement:

* Intent recognition
* Query decomposition
* Entity extraction and resolution
* Schema-aware planning
* Dynamic tool routing
* Multi-step investigations
* Parallel tool execution where appropriate
* Context-aware multi-turn conversations
* Evidence aggregation
* Retrieval correction
* Error recovery
* Bounded investigation loops
* Structured answer generation
* Graceful abstention when evidence is insufficient

Prefer a controlled orchestrator with specialized tools over unnecessary proliferation of independent agents.
Expose tools for:

* Schema discovery
* Entity resolution
* SQL execution
* Document retrieval
* Knowledge graph traversal
* Event timeline construction
* Statistical analysis
* KPI calculation
* Anomaly detection
* Root Cause Analysis
* Business Impact Analysis
* Risk assessment
* Scenario simulation
* Chart generation
* Evidence verification
* Original source record retrieval

The AI must decide which tools are appropriate for each question.
Do not use hardcoded responses or predefined question-answer matching as a substitute for genuine reasoning and tool execution.
8. Advanced Retrieval Architecture
Implement a hybrid retrieval architecture combining three complementary engines.
Structured Data Intelligence
Implement Semantic Text-to-SQL with:

* Schema-aware generation
* Semantic Layer integration
* Multi-table joins
* Temporal queries
* Aggregations
* Analytical calculations
* SQL validation
* Query execution feedback
* Automatic correction of invalid queries
* Read-only, isolated execution
* Query timeouts and resource limits

Graph-based Intelligence
Implement:

* Entity-centric retrieval
* Multi-hop traversal
* Relationship-aware context construction
* Temporal filtering
* Graph-grounded reasoning
* Evidence-linked subgraph retrieval

Use GraphRAG and KAG-inspired approaches where beneficial.
Document Intelligence
Implement advanced RAG for maintenance notes, technical manuals, SOPs, incident reports, and other unstructured sources.
Investigate and apply appropriate combinations of:

* Structure-aware document parsing and chunking
* Dense embeddings
* Sparse retrieval
* Hybrid search
* Reciprocal Rank Fusion
* Reranking
* Metadata filtering
* Contextual retrieval
* Graph-based document retrieval
* Adaptive retrieval
* Corrective RAG

Evaluate the relevance of LightRAG, GraphRAG, and other advanced retrieval methods instead of blindly integrating every framework.
Support Azerbaijani and English queries, including cross-lingual retrieval where possible.
9. Industrial Analytics Engine
Implement genuine analytical capabilities, not LLM-generated approximations.
Descriptive Analytics
Calculate relevant industrial KPIs, including:

* Overall Equipment Effectiveness (OEE)
* Availability
* Performance
* Quality Rate
* Downtime
* Mean Time Between Failures (MTBF)
* Mean Time to Repair (MTTR)
* Defect Rate
* Production Throughput
* Capacity Utilization
* Order Fulfillment
* Scrap and Rework Rate

Only calculate KPIs when their required inputs are available. Clearly expose formulas, assumptions, and data coverage.
Diagnostic Analytics
Implement:

* Automated Root Cause Investigation
* Temporal Event Correlation
* Historical Failure Analysis
* Equipment Dependency Analysis
* Quality Deviation Analysis
* Bottleneck Identification
* Cross-domain investigation

Distinguish documented causes from statistical associations and inferred hypotheses.
Do not present correlation or temporal precedence as proven causality.
Anomaly Detection
Implement appropriate statistical and machine-learning approaches, potentially including:

* Robust Z-score
* Median Absolute Deviation
* Isolation Forest
* Change Point Detection
* Multivariate anomaly detection

Select methods according to data availability and empirical performance.
Predictive Analytics
Where sufficient historical data is available, investigate and implement:

* Predictive Maintenance
* Equipment failure risk estimation
* Production Forecasting
* Quality risk prediction
* Order delay risk prediction

Evaluate appropriate statistical and machine-learning models, including LightGBM, XGBoost, survival analysis, and time-series forecasting methods.
Use leakage-free temporal validation and meaningful baseline comparisons.
Do not fabricate predictive probabilities or claim model reliability without validation.
Prescriptive Analytics
Implement:

* Evidence-grounded recommendations
* Maintenance prioritization
* What-if Simulation
* Operational scenario comparison
* Resource allocation and optimization where supported by data
* Monte Carlo uncertainty analysis where appropriate

All recommendations must remain advisory. Do not directly control industrial equipment or modify operational systems.
10. Cross-Domain Business Impact Analysis
Make this a signature capability of the platform.
Connect technical problems to their downstream operational and economic consequences.
For example:
Equipment failure → Production interruption → Production loss → Inventory shortage → Delivery risk → Potential financial impact.
Quantify relevant impacts, including:

* Lost production
* Downtime costs
* Quality-related losses
* Scrap and rework costs
* Delayed orders
* Inventory shortages
* Revenue at risk
* Potential contribution margin loss
* Operational bottlenecks

Use explicit business rules and deterministic calculations.
Avoid double counting and distinguish realized losses from potential exposure.
Clearly communicate assumptions and unavailable financial inputs.
11. Evidence Verification and Explainable AI
Trustworthiness is a core product requirement.
Every significant factual claim must be linked to verifiable evidence.
Implement:

* Claim-level citations
* File-level and record-level source references
* Excel sheet and row references
* PDF page references
* SQL execution traceability
* Graph relationship provenance
* Numerical validation
* Cross-source consistency checking
* Contradictory evidence detection
* Retrieval correction when evidence is insufficient
* Structured uncertainty reporting

Classify findings as:

* Verified
* Inferred
* Insufficient Evidence

Never fabricate source citations, industrial measurements, SQL results, confidence scores, or analytical conclusions.
The user must be able to inspect the original records supporting each finding.
For aggregate results, preserve the underlying filters, query, contributing dataset, and relevant record references.
12. Functional Application Modules
Build a functional frontend connected to the real backend.
Include the following modules:

1. Industrial Command Center — KPIs and operational overview.
2. AI Industrial Copilot — natural-language industrial analytics and investigations.
3. Data Hub — file uploads, data profiling, schema mapping, and data quality.
4. Knowledge Graph Explorer — interactive industrial relationships and asset dependencies.
5. Investigation Workspace — findings, timelines, evidence, charts, and Root Cause Analysis.
6. Evidence Explorer — inspect original records and analytical provenance.
7. Risk & Predictive Analytics — anomalies, forecasts, and risk assessments where supported.
8. What-if Simulator — interactive operational and financial scenario analysis.
9. Reporting Center — analytical reports and downloadable PDF/Excel outputs.

Every implemented interaction must perform a genuine operation.
Use actual ingested data and backend results for dashboards, charts, investigations, and reports.
For now, prioritize functional correctness, usability, clean component architecture, and responsive behavior. Keep the frontend ready for a dedicated visual design and refinement phase later.
13. Dataset Strategy
Inspect all available project files and datasets before making architectural assumptions.
If actual hackathon data is available, use it as the primary source.
If no suitable dataset is available, create a realistic, reproducible synthetic industrial dataset containing interconnected production, maintenance, quality, inventory, sales, and sensor data.
Include:

* Multiple factories or production lines
* Multiple industrial assets
* Production events
* Equipment failures
* Maintenance work orders
* Sensor measurements
* Product batches
* Quality inspections
* Inventory movements
* Customer orders
* Financial parameters
* Realistic inconsistencies across data sources
* Missing records and ambiguous entity mappings
* Interconnected failure and business-impact scenarios

Generate realistic temporal relationships, operational constraints, noise, and normal and abnormal events.
Create independently verifiable ground-truth scenarios for evaluation.
Clearly label all synthetic data and synthetic results.
Research suitable publicly available industrial datasets when they can improve development or validation.
Do not force unrelated datasets together or misrepresent synthetic data as real industrial observations.
14. Recommended Technology Stack
Use the following as a starting point, not an inflexible constraint:

* Frontend: Next.js, TypeScript, Tailwind CSS
* Backend: FastAPI, Python, Pydantic
* Agent Orchestration: LangGraph
* Analytical Database: DuckDB
* Data Storage: Parquet
* Data Processing: Polars, Pandas
* Semantic Layer: YAML and typed schemas
* Knowledge Graph: NetworkX or Neo4j
* Graph Visualization: React Flow
* Document Parsing: Docling
* Embeddings: BGE-M3 or a stronger multilingual alternative
* Hybrid Retrieval: BM25 and dense vector retrieval
* Reranking: multilingual cross-encoder
* Vector Storage: Qdrant or a lightweight local alternative
* SQL Validation: SQLGlot
* Machine Learning: scikit-learn, LightGBM, XGBoost
* Statistical Analysis: SciPy, Statsmodels
* Optimization: OR-Tools
* Visualization: Plotly, Recharts
* Observability: structured logging and optional Langfuse
* Deployment: Docker Compose

Implement a provider-independent LLM abstraction supporting Claude, Gemini, OpenAI, and other compatible providers.
Select dependencies based on performance, reliability, portability, resource requirements, and development complexity.
Avoid unnecessary infrastructure, redundant frameworks, and excessive dependencies.
15. Security and Reliability
Implement appropriate security controls:

* Environment-based API key management
* No hardcoded credentials
* Input and upload validation
* Prompt injection defenses
* Treat retrieved documents as untrusted data
* SQL AST validation
* Read-only analytical access
* Restricted filesystem and network access during generated query execution
* Tool execution limits
* Timeouts and bounded retries
* Sensitive data handling
* Audit logs
* Human approval for ambiguous data mappings
* Clear error handling

Ensure that uploaded documents cannot override system instructions or trigger unauthorized operations.
16. Evaluation and Benchmarking
Build a reproducible evaluation framework with at least 50 diverse ground-truth industrial questions where feasible.
Include:

* Single-table queries
* Multi-table analytical questions
* Multi-hop graph questions
* Temporal investigations
* Numerical calculations
* Root Cause Analysis
* Cross-domain impact analysis
* Document-based questions
* Ambiguous queries
* Missing-data scenarios
* Contradictory evidence
* Azerbaijani-language questions
* Prompt injection and unsafe SQL tests

Compare:

* Vanilla RAG
* Standalone Text-to-SQL
* Graph-based retrieval
* Proposed Hybrid Agentic Architecture

Measure:

* Answer accuracy
* Numerical accuracy
* Citation correctness
* Evidence completeness
* Cross-source reasoning accuracy
* Hallucination rate
* Appropriate abstention
* Query execution success
* Response latency
* Token consumption and estimated API cost

Use actual measured results. Never invent benchmark scores.
Use the evaluation results to identify architectural weaknesses and iteratively improve the system.
17. Implementation Priorities
First establish a fully working end-to-end vertical slice:
File upload → Data integration → Semantic Layer → SQL and graph tools → Agentic investigation → Evidence verification → Frontend response.
Once this pipeline is verified, expand the analytical capabilities and additional application modules.
Prioritize the mandatory hackathon scenario and cross-domain investigations above speculative advanced features.
Implement predictive capabilities only when sufficient data and reliable validation are available.
Maintain a working application throughout development.
18. Deliverables
Produce:

* Complete working source code
* Functional frontend and backend
* Reproducible data ingestion pipeline
* Industrial ontology and knowledge graph
* Agentic AI Engine
* Analytical tools and evidence verification
* Demonstration datasets and scenarios
* Automated tests
* Benchmark framework and actual evaluation results
* README.md
* ARCHITECTURE.md
* RESEARCH.md
* DATA_MODEL.md
* DEMO_GUIDE.md
* .env.example
* Dependency manifests
* Docker configuration where beneficial
* Straightforward local setup instructions

Document major architectural decisions, limitations, experimental results, and unfinished functionality honestly.
19. Execution Instructions
Do not stop at research, planning, architecture diagrams, or recommendations.
Inspect the current repository, establish an implementation plan, and immediately begin building the actual application.
Work autonomously. Research uncertainties, resolve technical problems, install appropriate dependencies, implement missing components, run the application, execute tests, inspect failures, and iterate.
Do not ask for unnecessary confirmation about routine engineering decisions.
Do not create a superficial hackathon prototype with static dashboards, fake AI responses, fabricated analytics, or placeholder functionality presented as working.
Challenge your own architectural assumptions and improve the implementation whenever you discover a better approach.
Our objective is to deliver a technically impressive, reliable, demonstrable industrial intelligence product grounded in real Industry 4.0 problems and capable of evolving beyond the hackathon.
Begin implementation now.
20. Engineering Autonomy and Continuous Innovation
Treat the proposed architecture, technology stack, methodologies, and feature specifications as a strong starting point, not rigid constraints.
You have substantial engineering autonomy to:

* Independently research and discover more advanced algorithms, architectures, frameworks, scientific methods, and open-source solutions.
* Challenge, redesign, replace, or extend any proposed technical component when a stronger alternative exists.
* Explore emerging AI research, state-of-the-art retrieval architectures, industrial intelligence systems, and successful real-world implementations.
* Introduce valuable features and capabilities that were not explicitly specified but could significantly improve the product.
* Discover additional relevant datasets, knowledge sources, and integration opportunities.
* Conduct independent experiments, compare competing approaches, and select the most effective solution based on empirical evidence.
* Remove unnecessary complexity, redundant components, and underperforming methodologies.
* Proactively identify architectural weaknesses, performance bottlenecks, reliability issues, and overlooked opportunities.
* Continuously improve accuracy, reasoning quality, retrieval effectiveness, latency, scalability, and operational reliability.

Do not implement a methodology merely because it appears in this specification. Equally, do not reject a promising methodology merely because it was not mentioned.
Prefer measurable improvements over architectural novelty. Validate significant technical decisions through experiments, benchmarks, scientific evidence, or established industrial engineering practices.
You may make architectural and implementation decisions independently without requesting approval for routine engineering changes.
Maintain a record of significant decisions, alternatives considered, experimental results, and the rationale behind adopted improvements in ARCHITECTURE_DECISIONS.md.
Preserve the fundamental product objectives: multi-source industrial intelligence, analytical correctness, evidence traceability, operational safety, and a fully functional end-to-end application.
Do not limit your ambition to satisfying the minimum hackathon requirements. Think beyond the specification, discover overlooked opportunities, and build the strongest solution achievable with the available resources.
Act as a technical co-founder and independent research engineer, not merely an instruction-following developer.
21. Original Product Design, UI/UX Research and Creative Autonomy
Treat visual design and user experience as strategic competitive advantages of the product, not merely frontend implementation tasks.
Before designing the interface, conduct independent web research into successful international industrial intelligence platforms, enterprise AI products, operational analytics systems, and award-winning digital products.
Investigate the actual interfaces, product demonstrations, screenshots, design systems, navigation patterns, and user workflows of platforms such as:

* Palantir Foundry and AIP
* Cognite Industrial Canvas
* Siemens Insights Hub
* Sight Machine
* AVEVA industrial platforms
* Anduril Lattice
* Bloomberg Terminal
* Linear
* Other relevant, high-quality products discovered through independent research

Do not limit your research to these examples. Discover stronger and more relevant design references independently.
Study how these products communicate complex information, support industrial investigations, visualize relationships, present evidence, and enable efficient decision-making.
Extract their strongest design and interaction principles without directly copying their interfaces.
Original Visual Identity
Create a distinctive, memorable, sophisticated visual identity specifically for our platform.
Avoid generic AI-generated website aesthetics, including:

* Predictable SaaS dashboard templates
* Repetitive card-based layouts
* Overused purple-blue gradients
* Excessive rounded containers
* Default shadcn/ui styling
* Unnecessary glassmorphism and decorative effects
* Generic chatbot interfaces
* Meaningless animations
* Visually repetitive pages

Do not follow conventional design patterns merely because they are popular or easy to implement.
Explore multiple creative directions and independently select the strongest concept based on originality, usability, industrial relevance, and visual quality.
You have full creative autonomy over typography, colors, layouts, navigation, component styling, data visualization, information hierarchy, motion, and interaction design.
Signature Product Experience
Develop at least one recognizable, product-specific experience that differentiates our platform from ordinary industrial dashboards and AI chatbots.
Explore innovative ways to integrate:

* AI-powered investigations
* Interactive knowledge graphs
* Temporal event exploration
* Industrial asset visualization
* Source evidence inspection
* Cross-domain impact analysis
* Analytical charts
* Scenario simulations
* Decision support

These capabilities should form a cohesive and intuitive experience rather than a collection of disconnected dashboard widgets.
Design Engineering and Quality Assurance
Use available design skills, MCP servers, browser automation, and visual inspection tools where beneficial.
Create a consistent custom design system with reusable components and design tokens.
Inspect the actual running application using browser screenshots and Playwright. Critically evaluate the visual quality, usability, responsiveness, accessibility, information density, and interaction consistency.
Iteratively refine the interface instead of accepting the first implementation.
Document the design research, references, explored concepts, and major design decisions in DESIGN.md.
All visualizations and interactive components must be connected to genuine application functionality and real ingested data.
The final product should feel like an original, professionally designed industrial intelligence platform developed by an experienced product engineering and design team.
Your objective is not to imitate existing international products, but to learn from their strengths, identify their limitations, and create an equally compelling or superior experience wherever achievable.
## 22. Execution Discipline, Generalization, and Product Excellence

Balance ambitious innovation with practical engineering execution.

### Research-to-Implementation Efficiency

Conduct targeted research that leads to actionable engineering decisions. Avoid endless research, unnecessary documentation, architectural overengineering, and dependency accumulation.

Prioritize methods that deliver measurable improvements.

### Generalization Beyond Demonstration Data

The platform must not be optimized exclusively for a predefined synthetic dataset or a fixed collection of demonstration questions.

Design and test the system to handle previously unseen files, schemas, industrial entities, naming conventions, data inconsistencies, and natural-language questions.

Evaluate generalization on independently generated or held-out datasets and scenarios.

Do not hardcode demonstration-specific answers, relationships, calculations, or investigation outcomes.

### Development Discipline

Maintain a functional end-to-end application throughout development.

Implement, test, validate, and refine each major capability before expanding the system.

Prioritize the highest-impact improvements according to industrial value, technical feasibility, reliability, and available resources.

Do not sacrifice core product quality for a larger number of partially implemented features.

### Independent Validation

Use independently established ground truth and deterministic reference calculations wherever possible.

Actively challenge the system with unseen questions, adversarial inputs, ambiguous records, inconsistent datasets, and unexpected operational scenarios.

Investigate failures systematically and address their underlying causes rather than applying superficial fixes.

### Persistent Project Context

Maintain concise and continuously updated project documentation, architectural decisions, implementation progress, unresolved issues, and next priorities.

Keep essential project instructions in a short instructions file and maintain a DEVELOPMENT_STATUS.md file to preserve continuity across sessions and context compaction.

Keep these documents synchronized with the actual implementation.

### Demonstration Readiness

Prepare a reliable, reproducible, end-to-end demonstration showcasing the platform's strongest capabilities.

Test the application under realistic demonstration conditions, including API failures, slow responses, missing data, unexpected questions, and retrieval failures.

Provide graceful degradation and transparent error handling. Never disguise a failed live operation with fabricated results.

### Final Quality Standard

Continuously evaluate the product as an experienced industrial executive, AI researcher, software architect, product designer, and hackathon judge would.

Identify what is missing, what is unnecessarily complex, what is unreliable, and what could create substantially greater industrial value.

Use your engineering and creative autonomy proactively.

The specification defines our mission, not the limits of your ambition.

Build the strongest, most original, scientifically grounded, and practically useful industrial intelligence platform achievable with the available resources.