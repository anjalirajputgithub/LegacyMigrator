# LegacyMigrator

LegacyMigrator analyzes legacy JavaScript and Python code, proposes modernizations, and checks candidates before returning them. You can submit a single file or a small repository. It uses Tree-sitter, FastAPI, a LangGraph workflow, Groq inference, optional Qdrant style context, Docker test verification, and SQLite metrics.

## Evaluation and project validation

LegacyMigrator helps developers modernize Python 2 and legacy JavaScript when existing tests are incomplete. It measures observable behaviour with isolated original-code execution, compares proposed migrations and records the evidence behind the final decision.

Phase 11 includes an independent benchmark corpus, model comparison and ablation runners, pinned public repository fixtures, and measured reports in the Metrics page. The checked-in evidence covers static analysis and planning. See the [reproduction commands and metric definitions](docs/evaluation.md), [architecture](docs/architecture.md), and [step-by-step GitHub Actions setup](docs/ci-setup.md).

## Run locally

Use Python 3.12 and Node.js 20 or newer. JavaScript candidates are checked with Node's syntax-only mode. Docker is needed for user-supplied tests. Use a Linux Docker engine or Docker Desktop configured with memory, swap, CPU, and PID controls. You can analyze code and request unverified migrations without Docker.

From the repository root on macOS or Linux:

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
cd backend
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

From the repository root in PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
Set-Location backend
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Set `GROQ_API_KEY` in the root `.env` to generate candidates with Groq. Open [Swagger UI](http://127.0.0.1:8000/docs) to try the API. The application serves the docs assets locally. Groq receives the source and any retrieved style context. If verification fails, a bounded excerpt of sanitized test output may be sent during repair. Use trusted local inputs and remove secrets from source, tests, and indexed files before using the provider.

For persistent style context, run `docker compose up -d qdrant` from the root and set `QDRANT_URL=http://127.0.0.1:6333`. With the variable unset, Qdrant runs in memory and resets on restart. The default FastEmbed model downloads on first use. Set `EMBEDDER=hash` for offline testing. Reindex repositories after switching embedding models.

For sandbox verification, preload the configured images:

```sh
docker pull python:3.12-slim
docker pull node:20-slim
```

## Web interface

Phase 10 adds a React dashboard, Monaco workbench, repository dependency graph, live job history, verification reports and metrics. Build the frontend with `npm --prefix frontend ci` and `npm --prefix frontend run build`, then start the API and open `http://127.0.0.1:8000/ui/`. See the [Windows setup and frontend test guide](docs/frontend.md) for API, Redis and worker commands.

## Asynchronous repository jobs

Phase 9 adds persistent repository jobs with Redis and an RQ worker. Submit a plan, follow progress by SSE or polling, cancel work, and download each job's report and artifacts. Jobs use the existing Groq migration and verification pipeline. The [job architecture and Windows guide](docs/jobs.md) includes setup, API requests, tests, and both live job demos.

## Repository migration

Phase 8 accepts a bounded ZIP or a collection of relative file paths. It plans edits in dependency order, tests the candidate against captured original behaviour and exports a ZIP, Git patch and evidence reports. See the [repository API, architecture and runtime guide](docs/repository.md) for details.

With the API running locally, run these from the root in PowerShell. Set `CHARACTERIZATION_ENABLE_PYTHON2=1` for the Python demo and preload the three sandbox images listed in the guide.

```powershell
.\.venv\Scripts\python.exe .\examples\run_repository_demo.py python --output .\demo-python
.\.venv\Scripts\python.exe .\examples\run_repository_demo.py javascript --output .\demo-js
```

Add `--plan-only` to demonstrate upload, scanning and planning without Docker or Groq.

## Migration workflow

The workflow uses a single shared budget of three candidate attempts by default. `MIGRATION_MAX_ATTEMPTS` sets the budget from 1 to 10. Generation and repair use the same counter. An unavailable model, syntax checker, or test infrastructure ends the loop.

```mermaid
flowchart TD
    R[Retrieve optional style context] --> P[Propose candidate]
    P -->|Candidate generated| V[Validate syntax and static findings]
    P -->|Provider failure| F[Finalize]
    V -->|Valid and findings resolved| C[Critique behavior]
    V -->|Invalid syntax or unresolved findings| S[Keep best available candidate]
    V -->|Checker unavailable| S
    C -->|Approved| T[Verify with supplied tests]
    C -->|Rejected or reviewer unavailable| S
    T --> S
    S -->|Repairable failure and attempts remain| A[Repair using candidate and diagnostics]
    A -->|Candidate generated| V
    A -->|Provider failure| F
    S -->|Success, no attempts left, or infrastructure failure| F
```

Python syntax is checked by compiling to a code object without executing it. JavaScript syntax is checked with `node --check`. Candidate findings are matched by rule and syntax tokens independent of line numbers. Variable declarations are matched per binding, so editing an initializer does not earn a modernization fix. Invalid syntax earns zero resolution credit. The static checks cover the configured rule set, and passing supplied tests establishes behavior only for those tests.

When tests are supplied, Python uses `unittest` with `from solution import ...`; JavaScript uses `node:test` with `require('./solution')`. LegacyMigrator sends the selected candidate and unchanged tests to Docker. The container runs without network access, host mounts, capabilities, or privilege escalation. It has a read-only root, a bounded scratch filesystem, resource limits, and a non-root user. Docker output is bounded and containers are removed after completion or forcibly cleaned up on failure. A runner that executes zero tests cannot verify a migration.

## API

| Method and path | Purpose |
| --- | --- |
| `GET /health` | Check the API process |
| `POST /analyze` | Return detected rules for `code` and `language` |
| `POST /verify/differential` | Replay characterization cases against a migrated candidate |
| `POST /characterize` | Capture original Python 2 or Node-compatible legacy JavaScript behavior using generated inputs |
| `POST /migrate` | Migrate one file. Accepts `code`, `language`, optional `repo_id` and optional `tests` |
| `POST /index` | Replace the style index for a `repo_id` with an array of `{path, content}` files |
| `GET /metrics` | Report migration, review, and verification outcomes |

Example:

```sh
curl -sS http://127.0.0.1:8000/migrate \\
  -H 'Content-Type: application/json' \\
  -d '{"language":"javascript","code":"var count = 1;"}'
```

`/migrate` reports `no_changes` for clean valid source, `completed` for a validated and approved candidate whose verification passed or was skipped without supplied tests, `needs_review` when a candidate is available for inspection, and `failed` when no usable candidate is produced. Check `verified` and `verification.status` separately. The latter remains `verified`, `failed`, `timeout`, `error`, or `skipped`. Operational migration outcomes are returned as HTTP 200 with a structured failure reason. Malformed requests are rejected with a validation error.

- `findings_before` and `findings_after` are counts. `findings_after` is null if no candidate was analyzed. `remaining_findings` lists original rules still present. `introduced_findings` lists new occurrences. `findings_fixed` counts matched original issues removed from a syntactically valid candidate.
- `syntax_valid` is null when the checker did not evaluate the candidate. `syntax_errors` contains diagnostics. `reviewer_verdict` applies to the returned candidate, and `first_attempt_verdict` records the reviewer’s actual first-attempt verdict, if any.
- `attempt_count`, `repair_count`, `selected_attempt`, `llm_request_count`, and `migration_duration_s` describe what the workflow did. `revisions` is retained as the candidate attempt count. A partial or rejected candidate can be returned for manual inspection. `failure_reason` explains why it requires review or why migration failed.
- Request bodies are limited to 2 MiB, migration and analysis source to 50,000 characters, and tests to 100,000 characters.

The index route accepts an empty array to clear a repository. Qdrant stages replacements in a new collection before atomically moving that repository's alias. A failed replacement keeps its previous successful index. Successful replacement hides deleted chunks. Context remains scoped by repository and capped at 5,000 characters. An interrupted write or unavailable Qdrant may leave an inactive snapshot for manual cleanup. Run a single local app process for indexing.

## Phase 6 characterization

Use `POST /characterize` to record observed results from the original program even when you have no unit tests. An optional `characterization` settings object on `/migrate` captures the same dataset before migration. The migration agent receives the existing source, findings, context and test inputs through the Phase 5 workflow. The captured expectations stay in a separate JSON dataset.

The original code runs inside the existing Docker sandbox with a fresh container for each observation. Enable Python 2.7 explicitly with `CHARACTERIZATION_ENABLE_PYTHON2=1` and preload `python:2.7.18-slim`. Python 2 is end-of-life. JavaScript uses the configured Node image and supports standalone Node-compatible functions. Browser DOM and jQuery execution are outside the supported subset.

See [the characterization guide](docs/characterization.md) for request and response examples, a Mermaid diagram, limitations, and a reproducible demo. See [the Phase 6 specification](specs/006-characterization/spec.md) for the scope.

## Metrics and tests

Metrics default to `backend/data/metrics.db`. The SQLite schema is extended in place. Before switching from a revision that tracked this file, keep a copy of your database and restore it to the same path after switching. The metrics endpoint reports observed finding resolution, reviewer approval, first-attempt approval, verification, manual review, repairs, duration, and model requests. Historical rows continue to contribute to totals and stored verification status. Rates requiring fields missing from historical rows use the newer measured data. First-attempt approval uses migrations with an attempted generation as its denominator. Verification pass rate includes completed test failures and timeouts and excludes infrastructure errors and skipped tests.

From `backend/`, with the virtual environment active:

```sh
python -m pytest -q -m "not docker"
python -m pytest -q -m docker -rs
```

The offline tests use mocked inference, in-memory Qdrant, and deterministic hash embeddings. Docker-marked tests require resource controls and the configured Python sandbox image. Additional feature phases are tracked separately from [the Phase 5 spec](specs/005-migration-reliability/spec.md).

To include the Python 2 characterization integration tests, explicitly enable that runtime and preload its image. On PowerShell, run `$env:CHARACTERIZATION_ENABLE_PYTHON2 = '1'` before the Docker test command. The Docker tests include a separate runtime preflight and explain when an image or resource control is unavailable.

## Phase 7 differential verification

Replay Phase 6 characterization inputs against candidates using the configured Python 3 or Node sandbox. Add `differential_verification` to `POST /migrate` to require this evidence and enable bounded counterexample-driven repair. Supported cases can be compared without user-written tests. The report uses `equivalent_on_tested_inputs` for a complete observed match and includes explicit limits and exclusions.

See [the differential guide](docs/differential.md) for API contracts, Mermaid diagrams, comparison rules, metrics, and runnable Python division and JavaScript coercion demonstrations.

### Live Groq repair demonstration

The standalone differential demo uses fixed candidates to check Docker behavior. The live demo calls the same migration service as `POST /migrate`, characterizes the original automatically, and uses the configured Groq model for real generation and repair. It prints original observations, each candidate and its evidence, counterexamples, holdout status, match rate, call counts, and the final verdict as JSON.

Run from the repository root with your existing virtual environment. Start Docker Desktop in Linux-container mode with the required resource controls. Configure `GROQ_API_KEY` in the root `.env`. Enable `CHARACTERIZATION_ENABLE_PYTHON2=1` for the Python scenarios. Preload `python:2.7.18-slim`, `python:3.12-slim`, and `node:20-slim` as needed. JavaScript syntax checking also needs Node.js 20+ on your PATH. The script uses temporary local data and does not require a running Uvicorn server.

```powershell
.\.venv\Scripts\python.exe .\examples\demo_live_agent_repair.py python-division
.\.venv\Scripts\python.exe .\examples\demo_live_agent_repair.py javascript-coercion
.\.venv\Scripts\python.exe .\examples\demo_live_agent_repair.py python-division --mode controlled-initial
.\.venv\Scripts\python.exe .\examples\demo_live_agent_repair.py javascript-coercion --mode controlled-initial
```

Available scenarios are `python-division` (positive, negative, and mixed-type division), `python-iterator`, `javascript-coercion`, `javascript-scope` (scope and hoisting), and `javascript-nullish`.

- **Autonomous** uses Groq for the initial proposal and any repairs. A passing first candidate is reported as first-attempt success.
- **Controlled initial candidate** supplies a known incorrect first candidate through an in-process developer hook. The seed undergoes syntax and static validation plus Docker replay and receives no model approval. Any repair and review use live Groq and run through all required gates again. The public API has no candidate override field.
- The defaults select three inputs and explicitly report independent holdout as unavailable. Use `--cases 6` for a larger sample when you want held-out verification. A held-out regression stops repair under the normal Phase 7 rules.

For a repeatable integration test that controls model responses while executing both runtimes in Docker, run from `backend/`:

```powershell
..\.venv\Scripts\python.exe -m pytest -q -m docker -rs tests/test_differential_docker.py -k test_real_repair_with_controlled_llm
```
