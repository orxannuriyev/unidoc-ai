<div align="center">

<img src="docs/logo.svg" width="96" alt="UniDocAI logo" />

# UniDocAI

**Disconnected data. Connected intelligence.**

Evidence-grounded AI for factory data: ask a question in plain language and get an answer in seconds,<br/>with every number linked to the source row it came from.

<p>
  <img src="https://img.shields.io/badge/Python-3.13-3776AB?logo=python&logoColor=white" alt="Python" />
  <img src="https://img.shields.io/badge/FastAPI-backend-009688?logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/Next.js-16-000000?logo=nextdotjs&logoColor=white" alt="Next.js" />
  <img src="https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black" alt="React" />
  <img src="https://img.shields.io/badge/DuckDB-analytics-FFF000?logo=duckdb&logoColor=black" alt="DuckDB" />
  <img src="https://img.shields.io/badge/Knowledge%20Graph-NetworkX-2563EB" alt="Knowledge Graph" />
  <img src="https://img.shields.io/badge/UI-AZ%20%7C%20EN-7C3AED" alt="Languages" />
</p>

<a href="#what-it-does">Features</a> ·
<a href="#how-it-works">How it works</a> ·
<a href="#results">Results</a> ·
<a href="#integrations">Integrations</a> ·
<a href="#quick-start">Quick start</a>

<br/><br/>

<img src="docs/screenshots/home.png" alt="UniDocAI home page" width="900" />

</div>

---

## The problem

Factory data lives in separate places: downtime in Excel, incident reports in PDF, orders in 1C, maintenance in SAP. A simple question such as *"Why did line 1 stop yesterday?"* or *"Did our sales fall last month?"* means collecting and comparing these sources by hand, often for days.

## The answer

```text
Q:  Keçən ay satışlarımız düşdümü?   (Did our sales fall last month?)

A:  No, sales rose 1.6% in October 2026 compared with September:
    10 863 575 AZN vs 10 689 290 AZN.                              [E2][E3][E4]
    Largest contributions: BK-SW15 +124 929 AZN, BK-CL33 +100 379 AZN.  [E7][E8]

    Methodology: Σ qty × unit_price · by order date · cancelled orders excluded
    Verification: 5 / 5 claims confirmed against source records
```

Each `[E…]` opens the original file row, PDF page or SQL query behind the number.

## What it does

<table>
<tr>
<td width="50%" valign="top">

**Connect any source, read-only**<br/>
Excel, CSV, JSON, PDF uploads plus 1C / SAP (OData), MS SQL, PostgreSQL and REST connectors. Nothing is ever written back.

</td>
<td width="50%" valign="top">

**Data mapping**<br/>
Columns in any language, SAP field codes and abbreviations are matched to one data model. AI proposes; the data confirms; unclear cases go to a person.

</td>
</tr>
<tr>
<td valign="top">

**Data quality**<br/>
Duplicates, empty or impossible values, conflicts between sources and stale data — each shown with its file and row.

</td>
<td valign="top">

**Knowledge Graph**<br/>
Plants, lines, machines, products, batches, orders and documents are linked, so a stop can be traced to the orders it put at risk.

</td>
</tr>
<tr>
<td valign="top">

**Numbers from calculation, not from AI**<br/>
SQL and a KPI engine compute every figure. A verifier checks each claim against its evidence and removes what it cannot confirm.

</td>
<td valign="top">

**Dynamic measures and comparisons**<br/>
Metrics that were never predefined (sales value, margin, costs) are derived from the schema and compared with the previous period like-for-like.

</td>
</tr>
<tr>
<td valign="top">

**Methodology and editable filters**<br/>
Every answer shows the metric, formula, period, comparison, filters and source coverage. Change a filter and the answer is recalculated.

</td>
<td valign="top">

**Integration API**<br/>
Other systems send <code>POST /api/v1/ask</code> with an API key and receive the verified answer as JSON.

</td>
</tr>
</table>

## How it works

```mermaid
flowchart LR
    subgraph S[Sources]
        A1[Excel / CSV]
        A2[PDF reports]
        A3[1C / SAP]
        A4[SQL / REST]
    end
    S --> M[Data mapping<br/>AI + rules]
    M --> Q[Data quality]
    Q --> W[(DuckDB warehouse<br/>versioned)]
    Q --> G[(Knowledge Graph)]
    Q --> D[(Document index<br/>BM25 + embeddings)]

    U([Manager question]) --> R[Understanding<br/>metric · period · filters]
    R --> T[Read-only tools<br/>SQL · KPI · root cause · impact · graph · documents]
    W --> T
    G --> T
    D --> T
    T --> V[Verifier<br/>every claim vs evidence]
    V --> O([Answer + sources + methodology])
```

<details>
<summary><b>Standard and AI mode</b></summary>

<br/>

| | Standard | AI |
|---|---|---|
| Numbers | SQL + KPI engine | SQL + KPI engine (same) |
| Answer text | templates | natural language, AZ / EN |
| Verification | every claim checked | every claim checked |
| Typical time | 0.3 – 2 s | 2 – 3.5 s for direct questions |
| Cost | free | about $0.007 per question |

</details>

<details>
<summary><b>Where AI is used — and where it is not</b></summary>

<br/>

AI is used to write the answer, decide on extra tools for complex "why" questions, propose column mappings for unknown files, search documents by meaning, draft guarded SQL, and suggest the meaning of plant-specific terms.

AI never produces the numbers, never verifies its own claims, and never merges uncertain entities on its own — those are done by the calculation engine, the verifier and a person.

</details>

## Results

| Check | Result |
|---|---|
| Ground-truth numbers on the demo plant | **10 / 10** correct |
| Answers with complete, valid citations | **16 / 16** |
| Unseen files mapped automatically (blind set) | **15 / 17** tables, **93 / 120** columns |
| Typical answer time | **< 3 s** |
| Automated tests | **290+** passing, incl. held-out data |

## Integrations

| Direction | How |
|---|---|
| Into UniDocAI | file upload; 1C and SAP via OData; MS SQL, PostgreSQL; REST APIs — all read-only, secrets kept in environment variables |
| Out of UniDocAI | `/api/v1` with API keys: `ask`, `answers/{id}`, `health` |

<details>
<summary><b>API example</b></summary>

```bash
curl -X POST http://localhost:8000/api/v1/ask \
  -H "Authorization: Bearer <API_KEY>" \
  -H "Content-Type: application/json" \
  -d '{"question": "Did our sales fall last month?", "mode": "standard"}'
```

The reply contains `headline`, `findings` (each with its sources), `methodology`, `filters`, `verification` and `answer_url`. Keys are created and revoked in the app under **Data → API**.

</details>

## Quick start

<details open>
<summary><b>Run locally</b></summary>

Requirements: Python 3.13, Node.js 20+.

```bash
# backend
python -m venv .venv && .venv/bin/pip install -r backend/requirements.txt
cp .env.example .env            # optional: OPENAI_API_KEY for AI mode
cd backend && ../.venv/bin/python -m uvicorn nexus.api.main:app --port 8000
```

```bash
# frontend
cd frontend && npm install && npm run dev -- --port 3001
```

Open http://localhost:3001 → **Data** → load the sample plant files → **Update data**. Then ask, for example, *"Dünən istehsal niyə dayandı?"*.

</details>

<details>
<summary><b>Run the tests</b></summary>

```bash
cd backend && ../.venv/bin/python -m pytest -q
```

</details>

<details>
<summary><b>Repository layout</b></summary>

```text
backend/    API, ingestion, data mapping, analytics, agent, tests
frontend/   Next.js web app
data/       synthetic demo plant data, held-out and blind test sets
eval/       end-to-end evaluation scripts
docs/       screenshots and presentation material
```

</details>

All sample data in this repository is synthetic and is labelled as such in the app.

---

<div align="center">

**Orxan Nuriyev**

</div>
