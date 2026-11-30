## Legacy Migrator

An AI-assisted backend service that analyzes legacy JavaScript (ES5 / jQuery) and Python 2 code using **tree-sitter**, retrieves codebase style context via **RAG (Qdrant + FastEmbed)**, and migrates code to modern standards using a **LangGraph** propose-and-critique agent.

---

## Current Status (Phases 1–3 Complete)

- **Phase 1 — Static Analysis & API:** Tree-sitter AST rule engine (`backend/app/analyzer/`) + FastAPI endpoints (`/health`, `/analyze`).
- **Phase 2 — Migration Agent:** LangGraph workflow (`retrieve` → `propose` → `critique` → `finalize`, up to `MAX_REVISIONS = 2`) powered by Groq (`ChatGroq`) + `/migrate` endpoint.
- **Phase 3 — Codebase RAG:** Tree-sitter function/class chunking, local ONNX embeddings (`FastEmbedEmbedder` with `BAAI/bge-small-en-v1.5`), Qdrant vector store (`docker-compose.yml`), `/index` endpoint, and optional `repo_id` context retrieval in `/migrate`.

---

## Project Structure

```text
legacy-migrator/
├── backend/
│   ├── app/
│   │   ├── main.py                  # FastAPI app & router registration
│   │   ├── agent/
│   │   │   ├── graph.py             # LangGraph migration workflow
│   │   │   ├── llm.py               # Groq LLM client (ChatGroq)
│   │   │   ├── prompt.py            # Propose & critique prompt templates
│   │   │   └── state.py             # MigrationState TypedDict
│   │   ├── analyzer/
│   │   │   ├── engine.py            # Tree-sitter rule engine
│   │   │   └── rules.yaml           # Legacy pattern rules (JS & Python)
│   │   ├── api/routes/
│   │   │   ├── analyze.py           # POST /analyze
│   │   │   ├── index.py             # POST /index
│   │   │   └── migrate.py           # POST /migrate
│   │   ├── models/
│   │   │   └── schemas.py           # Pydantic request/response schemas
│   │   └── rag/
│   │       ├── chunker.py           # Tree-sitter AST code chunker
│   │       ├── embedder.py          # FastEmbedEmbedder & HashEmbedder
│   │       ├── retrieve.py          # index_files & retrieve_context
│   │       └── store.py             # Qdrant CodeStore wrapper
│   └── tests/
│       ├── conftest.py              # Forces offline Qdrant (:memory:) & HashEmbedder
│       ├── samples/                 # Sample legacy JS & Python 2 files
│       ├── test_agent_graph.py
│       ├── test_analyze_api.py
│       └── test_rag.py
├── docker-compose.yml               # Qdrant vector DB service
├── requirements.txt
└── .env                             # Local environment variables (gitignored)
```

---

## Setup & Running Locally

### 1. Create & activate a virtual environment, then install dependencies

From the project root (`d:\legacy-migrator`):

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. Configure `.env`

Create a `.env` file at the project root:

```env
GROQ_API_KEY=your_groq_api_key_here
QDRANT_URL=http://localhost:6333
EMBEDDER=fastembed
# Optional: override default Groq model (default: qwen/qwen3.8-27b)
# MIGRATION_AGENT_MODEL=qwen/qwen3.8-27b
```

- Omit `QDRANT_URL` to fall back to in-memory Qdrant (ephemeral, wiped on restart).
- Set `EMBEDDER=hash` for lightweight offline testing without downloading the FastEmbed model (~130 MB).

### 3. Start Qdrant (Docker Desktop)

Make sure Docker Desktop is running, then from the project root:

```powershell
docker compose up -d
```

Verify Qdrant is healthy at `http://localhost:6333/healthz` (or view the dashboard at `http://localhost:6333/dashboard`).

### 4. Start the FastAPI server

From `backend/`:

```powershell
uvicorn app.main:app --reload
```

Interactive Swagger docs will be available at **`http://localhost:8000/docs`**.

---

## API Endpoints

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/health` | Health check (`{"status": "ok"}`) |
| `POST` | `/analyze` | Detect legacy JS/Python patterns via tree-sitter |
| `POST` | `/index` | Chunk, embed, and store repository files in Qdrant under a `repo_id` |
| `POST` | `/migrate` | Analyze code and run the LangGraph agent (optionally using `repo_id` RAG context) |

### Quick Example Flow (PowerShell)

```powershell
# 1. Analyze legacy code
Invoke-RestMethod -Method Post -Uri http://localhost:8000/analyze `
  -ContentType "application/json" `
  -Body '{"code":"var x = 1;","language":"javascript"}'

# 2. Index codebase style/context for RAG
Invoke-RestMethod -Method Post -Uri http://localhost:8000/index `
  -ContentType "application/json" `
  -Body '{"repo_id":"demo","files":[{"path":"style.js","content":"const userName = \"alice\";\nfunction greet(name) { return name; }"}]}'

# 3. Migrate code using the indexed repo context
Invoke-RestMethod -Method Post -Uri http://localhost:8000/migrate `
  -ContentType "application/json" `
  -Body '{"code":"var x = 1;","language":"javascript","repo_id":"demo"}'
```

---

## Running Tests

Tests run completely offline (no Docker, no model downloads, no API key needed) thanks to [conftest.py](backend/tests/conftest.py), which configures in-memory Qdrant and `HashEmbedder`:

```powershell
cd backend
python -m pytest -v
```

---

## Roadmap

- **Phase 4 — Sandboxing:** Isolated Docker execution to verify migrated code behavior (`docker` dependency).
- **Phase 5 — Async Jobs:** Background migration queue for large repositories (`redis`, `rq` dependencies).
