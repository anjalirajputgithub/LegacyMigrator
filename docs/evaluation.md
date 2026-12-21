# Phase 11 evaluation

The benchmark asks whether each migration strategy produces syntax-valid code, resolves legacy findings, and preserves observed behaviour on independent inputs. The versioned suite contains 35 cases, including Python 2 division, iterators, Unicode and exceptions, JavaScript coercion, hoisting and closures, unsupported interactive and DOM input, and three multi-file fixtures. One fixture contains a CommonJS dependency cycle.

## Experimental design

| Strategy | Migration method |
| --- | --- |
| A | One direct Groq proposal per selected source file |
| B | The same proposal with production static findings |
| C | Static findings and Qdrant retrieval, followed by structured critique and at most one critique-driven revision |
| D | The production LangGraph and repository pipelines, with characterization, static validation, RAG, critique, differential verification, held-out cases, and bounded repair |
| D-no-static | Omit explicit static findings from model prompts while leaving deterministic validation and repository planning in place |
| D-no-rag | Disable RAG retrieval while preserving structural dependency context for repository migrations |
| D-no-critique | Skip model critique in the experimental pipeline while keeping deterministic validation and sandbox verification |
| D-no-repair | Disable differential counterexample repair while retaining ordinary static and reviewer-driven repairs and final verification |

Each strategy sees the same original sources for the case. The repository plan defines the edit targets for every strategy. The runner uses the configured Groq model at temperature zero and one fixed set of limits per strategy. Single-file retrieval uses the same small style corpus for C and D. Repository retrieval uses the original source tree. If no context reaches the model, `rag_context_requests` records that. Py2 original execution, analysis and held-out checks remain independent of the model. Experimental controls are process-local and unavailable in the API.

The independent checks are human-authored and live in [the fixture manifest](../benchmarks/cases.py). They are separate from production characterization, held-out checks and any tests visible during repair. The external evaluator applies identical syntax and legacy checks to every candidate and runs the same unit and behavioural observations in the target Docker sandbox. Comparisons include nested types, return values, stdout, exit status and exception categories. Exception messages are unspecified by this oracle. Runtime-generated observations remain evidence. The runner never executes candidate source on the host. An unverified candidate may score well on these independent cases while the production report still requires manual review.

## Measured results

The [static corpus report](../benchmarks/results/smoke/report.md) recorded 35 of 35 cases, 32 originals that parse in the target language, three planned multi-file migrations and two scenarios outside supported characterization. The [pinned repository report](../benchmarks/results/public-static/report.md) planned edits in `humanize/filesize.py`, `humanize/number.py`, and `index.js`. Both original slices passed target syntax checks and had no unresolved dependency warnings in their scoped plans. Each includes JSON, CSV, Markdown, and comparison SVGs. Behavioural measurements are unavailable in these static reports. The current data supports no conclusion about which strategy or component improves migrations.

| Public evaluation slice | Pinned commit | License |
| --- | --- | --- |
| [humanize 0.5.1](https://github.com/jmoiron/humanize/tree/a34c4e86fdc4804d1de287c34e7e007627fbe7c7), Python | `a34c4e86fdc4804d1de287c34e7e007627fbe7c7` | MIT, `LICENCE` |
| [deep-equal v0.1.0](https://github.com/inspect-js/node-deep-equal/tree/6261a56a70ca6d3a1cc03f6074e18405869312e8), JavaScript | `6261a56a70ca6d3a1cc03f6074e18405869312e8` | MIT, package manifest and upstream readme |

The runner fetches only the pinned commits and reads tracked files without executing checkout or build scripts. Each slice adds a small independent consumer for cross-file evaluation. The Python slice uses the runtime package with its default locale. It excludes translation catalogs, upstream tests and build tools. The JavaScript slice uses the library and consumer, excluding upstream tests that require tap or tape. The benchmark uses local candidates and never writes upstream. The pinned live runs will produce patches, ZIPs and original observation reports where the migration pipeline can stage and verify candidates. Full live testing remains pending because the validation environment had no Groq key and Docker did not expose the required resource controls.

## Metric definitions

| Metric | Definition |
| --- | --- |
| Target syntax validity | Target-valid results divided by results whose syntax was assessed. In static runs this evaluates original code. |
| Legacy issue resolution | Resolved original finding instances divided by original instances across syntax-assessed live results. Invalid candidates contribute zero resolved issues. |
| Unit and differential pass rates | All external checks passed divided by runs with a conclusive result in that suite. Any confirmed failure makes the suite fail. Incomplete runs without a confirmed failure are outside the denominator. |
| Behavioural correctness | Runs passing both suites divided by runs with conclusive outcomes in both. |
| Regression rate | Cases failing the external behavioural suite divided by cases with a conclusive behavioural suite result. This is per fixture and strategy, against the independent expected behaviour. |
| Verification coverage | Cases with a conclusive external behavioural outcome divided by attempted live runs. Check coverage counts scored individual behavioural inputs over planned individual inputs. Neither measures branch or statement coverage. |
| Independent check match rate | Passing behavioural inputs over scored behavioural inputs. |
| Unsupported and infrastructure failures | Unsupported fixture or observation counts and run counts with an infrastructure failure. A confirmed mismatch remains visible even if another input suffers an infrastructure error. |
| Behavioural repair success | Runs with an accepted counterexample-driven repair that also passes both external suites divided by runs that attempted counterexample-driven repair. Critique-only C revisions and static repairs are excluded. |
| Manual review rate | Attempted runs flagged by internal migration or independent evaluation divided by attempted live runs. |
| Usage and estimated cost | All reserved SDK requests, including failures and interrupted calls. Token totals cover requests with known input and output usage. Cost appears only with complete token usage and both user-supplied USD-per-million prices. |
| Migration latency | P50 median and P95 nearest rank over attempted migration wall times, including infrastructure failures. External evaluator duration is emitted per input and excluded from migration latency. |
| CPU and memory | Python CLI process CPU time includes analysis and reporting. RSS is the process high-water mark where the OS exposes it. Neither represents Docker or Groq usage. |
| Paired strategy and ablation effects | D correctness minus the alternative on the intersection of fixture IDs scored by both. The report includes the pair count and direction of differences. Inspect exclusions and sample size before interpreting effects. |

The report exposes absent measurements as null. Groq model IDs and parameters, seed, source corpus hash, configured runtime image names and UTC start time are recorded. Temperature zero reduces variability, while provider changes can still affect results. Image tags and hosted model IDs can move. Save image digests separately when comparing runs across machines.

## Reproduce on Windows

Use PowerShell from `D:\legacy-migrator`. Install Python 3.12, Node.js 22, Git and Docker Desktop in Linux-container mode. Run:

```powershell
Set-Location D:\legacy-migrator
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm --prefix frontend ci
npm --prefix frontend run build
docker compose up -d redis qdrant
docker compose exec redis redis-cli ping
Invoke-RestMethod http://127.0.0.1:6333/healthz
docker pull python:2.7.18-slim
docker pull python:3.12-slim
docker pull node:20-slim
```

Keep your existing root `.env` if present. Otherwise copy `.env.example` to `.env`. Set `GROQ_API_KEY` to your key and `MIGRATION_AGENT_MODEL` to an available model. Set `JOB_REDIS_URL=redis://127.0.0.1:6379/0`, `QDRANT_URL=http://127.0.0.1:6333`, and `CHARACTERIZATION_ENABLE_PYTHON2=1` for trusted local fixtures. Use `EMBEDDER=hash` for a run with no embedding model download. Record the same choice for every strategy. Use `fastembed` for an independent experiment in a different output directory.

```powershell
.\.venv\Scripts\python.exe -m pytest -q backend/tests -m "not redis and not docker"
$env:TEST_JOB_REDIS_URL = "redis://127.0.0.1:6379/12"
.\.venv\Scripts\python.exe -m pytest -q backend/tests -m redis -rs
$env:CHARACTERIZATION_ENABLE_PYTHON2 = "1"
.\.venv\Scripts\python.exe -m pytest -q backend/tests -m docker -rs
npm --prefix frontend run lint
npm --prefix frontend test
Set-Location frontend
npx playwright install chromium
npm run test:e2e -- app.spec.ts
Set-Location ..
```

Run one offline smoke or the full static corpus. Public static planning fetches the pinned repositories and needs network access to GitHub. No Groq key is used in these three commands.

```powershell
.\.venv\Scripts\python.exe -m benchmarks smoke --case integer-division --case loose-equality --case commonjs-cycle --output .\bench-runs\quick
.\.venv\Scripts\python.exe -m benchmarks smoke --output .\bench-runs\smoke
.\.venv\Scripts\python.exe -m benchmarks public --public-offline --output .\bench-runs\public-static
```

Run a small live experiment across all strategies first. The request limit is cumulative across resumptions. A trial starts only if its fixed allowance fits. Single-file D trials reserve room for six calls, and repository D trials need room for up to 24. Cases already recorded are skipped. On HTTP 429, wait for the provider's rate window to reset and reissue the same command with a sufficient cumulative cap. Other provider, runtime and evaluation errors are recorded in the results. Start a new output folder to intentionally rerun completed cases or change model, seeds, corpus or strategy selection.

```powershell
.\.venv\Scripts\python.exe -m benchmarks run --case integer-division --case loose-equality --seed 42 --max-llm-requests 80 --output .\bench-runs\live-small
.\.venv\Scripts\python.exe -m benchmarks run --seed 42 --max-llm-requests 100 --output .\bench-runs\live-full
.\.venv\Scripts\python.exe -m benchmarks public --seed 42 --max-llm-requests 48 --output .\bench-runs\public-live
```

Inspect `report.md`, `results.json`, `results.csv`, `baseline.svg` and `ablation.svg`. Live repository folders also contain migration outputs such as `patch.patch`, `archive.zip`, `json.json` and `characterization.json`. Track changes and active provider quotas before increasing the cap.

For the browser demo, configure `BENCHMARK_SUMMARY_PATH=D:/legacy-migrator/bench-runs/live-small/summary.json` in your root `.env` to view your own results. Leave it unset to view the checked-in smoke summary. In two separate terminals:

```powershell
# Terminal 1
Set-Location D:\legacy-migrator\backend
..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

```powershell
# Terminal 2
Set-Location D:\legacy-migrator\backend
..\.venv\Scripts\python.exe -m app.jobs.worker
```

Open [the local application](http://127.0.0.1:8000/ui/). The Metrics page displays the actual summary. For the live browser check, use a third terminal. The verified-outcome requirement makes the test fail if either migration requires review.

```powershell
Set-Location D:\legacy-migrator\frontend
$env:LEGACY_E2E_URL = "http://127.0.0.1:8000/ui/"
$env:LEGACY_TEST_PYTHON = "D:\legacy-migrator\.venv\Scripts\python.exe"
$env:LEGACY_REQUIRE_VERIFIED = "1"
$env:LEGACY_E2E_USE_RAG = "1"
npm run test:e2e -- live.spec.ts
```

The benchmark passes untrusted source and output through the existing prompt-data and Docker isolation boundaries. Groq receives source, retrieved snippets, and eligible bounded repair diagnostics. Keep secrets out of upstream snapshots, source and generated report folders. Verify trusted Python 2 fixtures only. Review candidate patches and incomplete reports before use. See the [architecture](architecture.md) and the [manual GitHub CI guide](ci-setup.md).

## Application validation record

| Check | Observed result |
| --- | --- |
| Phase 8–10 backend baseline | 182 passed before Phase 11 changes |
| Backend offline regression suite | 191 passed, 26 deselected |
| Benchmark-focused regression suite | 9 passed |
| Offline benchmark smoke and resume | 3 selected cases recorded twice using one checkpoint directory and zero provider requests |
| Frontend | ESLint, TypeScript and production build passed. Four Vitest tests and five browser fixture tests passed. Vite reported its existing large editor chunk warning. |
| Real Redis and RQ integration | Two tests passed, including running cancellation against a controlled model endpoint. The test now allows up to 60 seconds for a fresh worker to reach that endpoint. |
| Real browser, FastAPI, Redis and RQ | Both repository jobs submitted, streamed progress and produced downloadable JSON and ZIP artifacts. Both ended in `needs_review` with verification skipped. |
| Real Qdrant | Indexed two CommonJS files into five chunks and returned retrieval hits from both files. |
| Docker suite | All 24 integration tests skipped. The daemon did not expose the required memory, swap, CPU and PID controls. |
| Live benchmark | Preflight stopped before any model call because `GROQ_API_KEY` was missing. |

The screenshots were captured from the running application during this validation. [Dashboard and benchmark screenshots](frontend.md#phase-11-screenshots)
