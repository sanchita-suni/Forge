# Forge

**Multi-agent AI pipeline that turns one document into publish-ready content for five channels — with built-in compliance guardrails.**

Upload a product spec, press Ship It, and get back a blog post, LinkedIn update, email newsletter, tweet thread, and Hindi localizations — all checked against your brand guide and legal rules.

---

## Architecture

```mermaid
graph LR
    A[Upload Document] --> B[Strategist Agent]
    B --> C[Drafter Agents ×4]
    C --> D{Compliance Checker}
    D -->|PASS| E[Localizer Agent]
    D -->|FAIL| F[Drafter Rewrite]
    F --> D
    E --> G[Publisher Agent]

    style D fill:#f59e0b,color:#000
    style F fill:#ef4444,color:#fff
```

### The Compliance Loop

The compliance checker runs **two passes** on every draft:

1. **Rule-based** (deterministic) — banned terms, terminology map, exclamation marks, legal claims, capitalization, required sections
2. **LLM-based** (semantic) — tone analysis, brand voice alignment, disclaimer detection

If a draft fails, it goes back to the drafter with specific violation feedback. This loops **up to 3 times** per channel before escalating. Every iteration is logged to the audit trail.

### Pipeline State Machine

```
Upload → Strategize → Draft (parallel) → Compliance Check
                                              ↓
                                    ┌─── PASS ──→ Localize → Publish → Done
                                    └─── FAIL ──→ Rewrite → Compliance Check (loop max 3×)
```

---

## Tech Stack

| Layer | Technology |
|-------|-----------|
| **Orchestration** | LangGraph StateGraph (6 nodes, conditional edges) |
| **Backend** | FastAPI + SQLAlchemy + SQLite |
| **Frontend** | React + TypeScript + Tailwind CSS v4 |
| **LLM** | GPT-4o via OpenRouter (OpenAI-compatible API) |
| **Document Parsing** | PyMuPDF (PDF) + python-docx (DOCX) |
| **Real-time** | WebSocket status streaming + REST polling fallback |

---

## Setup

### Prerequisites

- Python 3.11+
- Node.js 18+
- A Google Gemini API key

### 1. Clone and install backend

```bash
git clone <repo-url> && cd Forge

pip install fastapi uvicorn langchain langgraph langchain-openai openai \
  sqlalchemy python-multipart pymupdf python-docx pydantic-settings websockets
```

### 2. Configure environment

```bash
cp .env.example .env
```

Edit `.env` and add your Gemini API key:

```
GEMINI_API_KEY=your-google-gemini-api-key
GEMINI_API_BASE=https://generativelanguage.googleapis.com/v1beta/openai/
GEMINI_MODEL=gemini-2.5-flash
DATABASE_URL=sqlite:///./forge.db
```

### 3. Start the backend

```bash
python -m uvicorn backend.main:app --reload
```

The API will be available at `http://localhost:8000`. The SQLite database is created automatically on first startup.

### 4. Install and start the frontend

```bash
cd frontend
npm install
npm start
```

The dashboard opens at `http://localhost:3000`.

### 5. Run the pipeline

**Option A — Dashboard:** Open `http://localhost:3000`, drop in a document or paste text, click **Ship It**.

**Option B — CLI test:**

```bash
python -m backend.agents.orchestrator
```

This runs the full pipeline against `sample_docs/product_spec.md` and prints strategy, drafts, compliance results, localizations, and the full audit timeline.

**Option C — API:**

```bash
curl -X POST http://localhost:8000/api/run \
  -F "file=@sample_docs/product_spec.md"
```

---

## Demo Walkthrough

1. **Upload** — Drop `sample_docs/product_spec.md` into the upload zone
2. **Watch the pipeline** — Each stage lights up in real-time as agents work
3. **See the compliance loop** — The compliance node shows "Loop 1/3" as it catches violations and sends drafts back for revision
4. **Review content** — Expand each channel card to see the full draft
5. **Check compliance** — Click the Compliance node to open the detailed report showing rules checked, violations caught, and fixes applied
6. **View Hindi** — Toggle the language button on any card to see the localized version
7. **Audit trail** — The right panel shows every agent decision with timing

<!-- Add screenshots here -->

---

## Impact Model

| Metric | Manual Process | Forge | Improvement |
|--------|---------------|-------|-------------|
| Content cycle time | 6-8 hours | ~60 seconds | 99%+ reduction |
| Channels produced | 1 at a time | 4 in parallel | 4× throughput |
| Compliance review | Manual checklist | Automated (rule + LLM) | Consistent, auditable |
| Localization | Separate vendor | Inline, concurrent | Same-run delivery |
| Audit trail | None | Every decision logged | Full traceability |

---

## API Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/api/run` | Start a pipeline run (file upload or text) |
| `GET` | `/api/run/{id}` | Get run status, drafts, compliance results |
| `GET` | `/api/run/{id}/audit` | Get audit timeline |
| `WS` | `/ws/run/{id}` | Real-time status stream |

---

## Project Structure

```
Forge/
├── backend/
│   ├── main.py              # FastAPI app + routes + WebSocket
│   ├── config.py             # pydantic-settings (.env loader)
│   ├── db.py                 # SQLAlchemy models (content_runs, drafts, compliance, audit)
│   ├── models/schemas.py     # Pydantic schemas
│   ├── agents/
│   │   ├── orchestrator.py   # LangGraph pipeline (6 nodes + compliance loop)
│   │   ├── strategist.py     # Content strategy from document analysis
│   │   ├── drafter.py        # Channel-specific drafting (parallel)
│   │   ├── compliance.py     # Rule-based + LLM compliance checking
│   │   ├── localizer.py      # Hindi localization
│   │   └── publisher.py      # Final packaging
│   ├── rules/
│   │   ├── brand_guide.json  # NovaTech brand rules
│   │   ├── legal_rules.json  # Legal compliance rules
│   │   └── channel_specs.json# Per-channel format specs
│   ├── parsers/
│   │   └── document_parser.py# PDF, DOCX, TXT, MD parsing
│   └── utils/
│       └── audit.py          # Audit trail logging
├── frontend/
│   └── src/
│       ├── App.tsx           # Main layout + state management
│       ├── components/       # UploadPanel, PipelineView, ContentCards,
│       │                     # AuditTimeline, ComplianceReport, MetricsBar
│       ├── services/api.ts   # REST + WebSocket client
│       └── types.ts          # Shared TypeScript types
├── sample_docs/
│   └── product_spec.md      # Demo input document
├── .env.example
├── CLAUDE.md
└── README.md
```

---

## Team

<!-- Add team member names and roles here -->

Built for the ET AI Hackathon 2026 — PS1: Multi-Agent Content Operations.
