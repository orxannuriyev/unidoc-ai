# UniDocAI

**Disconnected data. Connected intelligence.**

![UniDocAI home page](docs/screenshots/home.png)

UniDocAI turns scattered factory data (Excel sheets, PDF reports, 1C, SAP, databases, APIs) into one connected model and answers managers' questions in plain Azerbaijani or English in seconds. Every number in an answer is linked to the source row it came from.

## Why

Production data usually lives in separate places: downtime in Excel, incident reports in PDF, orders in ERP, work orders in a maintenance system. Answering "Why did line 1 stop yesterday?" or "Did our sales fall last month?" means collecting and comparing these sources by hand, often over several days.

## What it does

- **Connects any source, read-only.** File upload (Excel, CSV, JSON, PDF) plus connectors for 1C / SAP (OData), MS SQL, PostgreSQL and REST APIs. Nothing is ever written back.
- **Data mapping.** Recognises columns in any language, SAP field codes and abbreviations, and maps them to one data model. Rules come first, then AI suggestions that are checked against the data. Uncertain cases go to a person.
- **Data quality.** Finds duplicates, empty and impossible values, conflicts between sources, and stale data, each with its file and row.
- **Knowledge Graph.** Links plants, lines, machines, products, batches, orders and documents, so a stop can be traced to the orders it put at risk.
- **Questions → verified answers.** Numbers are computed by SQL and a KPI engine, never by the language model. Every claim is checked against its evidence, and unsupported claims are removed. If the data has no answer, the system says so.
- **Dynamic measures and comparisons.** Metrics that were never predefined (sales value, margin, costs) are derived from the schema, compared with the previous period like-for-like, and broken down by product, customer or line.
- **Methodology and editable filters.** Each answer shows what was calculated and how: period, comparison, filters, assumptions and source coverage. Filters can be changed and the answer recalculated.
- **Integration API.** Other systems call `POST /api/v1/ask` with an API key and receive the verified answer as JSON.
- **Two modes.** *Standard* is rule-based, fast and free. *AI* produces the same numbers with a natural-language explanation.

## Architecture

```
Sources (files, 1C, SAP, SQL, REST)
   → reading & data mapping → quality checks
   → versioned DuckDB warehouse + Knowledge Graph + document index (BM25 + embeddings)
   → question → router → planner → read-only tools (SQL, KPI, root cause, impact, graph, documents)
   → answer writer → verifier → answer with evidence, charts and methodology
```

| Layer | Technology |
|---|---|
| Backend | Python, FastAPI |
| Analytics store | DuckDB (versioned warehouse) |
| Graph | NetworkX |
| Documents | hybrid retrieval: BM25 + dense embeddings, RRF fusion |
| LLM | provider-independent layer (OpenAI by default) |
| Frontend | Next.js, React, TypeScript, Tailwind, ECharts |

## Quick start

Requirements: Python 3.13, Node.js 20+.

```bash
# backend
python -m venv .venv && .venv/bin/pip install -r backend/requirements.txt
cp .env.example .env        # add OPENAI_API_KEY for AI mode (optional)
cd backend && ../.venv/bin/python -m uvicorn nexus.api.main:app --port 8000
```

```bash
# frontend
cd frontend && npm install && npm run dev -- --port 3001
```

Open http://localhost:3001, go to **Data**, load the sample plant files and press **Update data**. Then ask, for example, "Dünən istehsal niyə dayandı?" or "Did our sales fall last month?".

Tests:

```bash
cd backend && ../.venv/bin/python -m pytest -q
```

## Repository layout

```
backend/    API, ingestion, data mapping, analytics, agent, tests
frontend/   Next.js web app
data/       synthetic demo plant data, held-out and blind test sets
eval/       end-to-end evaluation scripts
docs/       presentation material
```

All sample data in this repository is synthetic and is labelled as such in the app.

## Author

Orxan Nuriyev
