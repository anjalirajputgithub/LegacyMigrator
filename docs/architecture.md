# LegacyMigrator architecture

Legacy code often has sparse tests and behaviour that changes when syntax is modernized. LegacyMigrator gathers reproducible evidence for Python 2 to Python 3 and legacy Node-compatible JavaScript. It runs locally, with explicit calls to Groq for candidate generation, review, and eligible repair.

```mermaid
flowchart LR
    Browser["React, Monaco, React Flow and Recharts"] -->|HTTP and SSE| API["FastAPI"]
    API --> Source["Immutable repository snapshot"]
    API --> Redis["Redis and RQ"]
    API --> Metrics["SQLite jobs and migration metrics"]
    Redis --> Worker["RQ worker"]
    Worker --> Pipeline["Repository planner and LangGraph"]
    API --> Pipeline
    Source --> Pipeline
    Pipeline --> AST["Tree-sitter and YAML rules"]
    Pipeline --> RAG["Qdrant and embeddings"]
    Pipeline --> Groq["Groq generation, critique and repair"]
    Pipeline --> Sandbox["Hardened Docker runtimes"]
    Sandbox --> Evidence["Original observations, differential tests and held-out checks"]
    Evidence --> Pipeline
    Pipeline --> Reports["Local ZIP, patch, reports and characterization"]
    Reports --> API
    Bench["Phase 11 experiment CLI"] --> Pipeline
    Bench --> Sandbox
    Bench --> Data["Independent fixtures and measured reports"]
    Data --> API
```

The planner follows dependencies first and groups cycles. Batches stage source edits while keeping originals read-only to the application. FastAPI uses RQ for asynchronous repository jobs. Workers share persisted snapshots, job metadata, cancellation signals and budgets. The synchronous APIs use the same underlying verification service.

Docker runs source in approved images with network access disabled, a read-only root, non-root users, bounded resources, and no host mounts. Filesystem, browser APIs, many dynamic imports, third-party libraries, side effects and nondeterministic cases can prevent full verification. Python 2 stays disabled until enabled for trusted local source. Results cover only observed cases. Reported limitations remain visible in the application.

Independent Phase 11 tests live beside the benchmark corpus. They exercise the candidates without handing their expected outputs to Groq or relaxing production API settings. The read-only benchmark endpoint serves a small summary and runs no experiments. See [the evaluation method](evaluation.md), [repository migration](repository.md) and [job API](jobs.md).
