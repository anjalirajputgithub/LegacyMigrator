# Repository migration

Phase 8 extends the single-file migration flow to small local Python 2 and legacy JavaScript repositories. It creates a candidate ZIP, Git-compatible patch, reports and original observations. Work on a clean checkout when reviewing and applying a patch.

## Architecture

```mermaid
flowchart LR
    A[JSON files or ZIP] --> B[Validate and hash files]
    B --> C[Scan source and build import graph]
    C --> D[Plan dependency-first batches]
    D --> E[Capture original behaviour]
    E --> F[Stage file migrations]
    F --> G[Run linked tests and replay observations]
    G --> H[Publish ZIP, patch and report]
```

```mermaid
flowchart TD
    A[Scan imports] --> B[Consumer to prerequisite graph]
    B --> C[Compute strongly connected components]
    C --> D[Collapse components into DAG]
    D --> E[Sort prerequisite batches first]
    B --> F[Find direct and transitive consumers]
    F --> G[Report impact and risks]
```

```mermaid
flowchart TD
    A[Start dependency batch] --> B[Build current dependency context]
    B --> C[Run existing LangGraph generation and checks]
    C -->|All members pass| D[Commit staged batch]
    C -->|A member fails| E[Discard batch changes]
    E --> F[Block batches that require it]
    D --> G[Verify full candidate]
    F --> G
```

```mermaid
flowchart LR
    A[Original snapshot] --> B[Isolated legacy module invocation]
    B --> C[Original observations and arguments]
    D[Candidate snapshot] --> E[Isolated target module invocation]
    C -->|Same inputs| E
    C --> F[Compare observable behaviour]
    E --> F
    G[Target repository tests] --> H[Aggregate verification]
    F --> H
```

```mermaid
flowchart TD
    A[Repository verification] --> B{Eligible visible regression?}
    B -->|Yes and budget available| C[Send original, previous candidate and visible evidence]
    C --> D[Stage targeted repair]
    D --> E[Replay all applicable checks]
    E -->|Verified| F[Accept staged repair]
    E -->|Incomplete or regression| G[Keep last published candidate and report evidence]
    B -->|No| G
```

Edges are directed from consumer to prerequisite. The response lists local, standard-library, external, unresolved and computed imports. NetworkX condenses cycles into strongly connected components. Sorted component membership breaks ties in dependency-first traversal. Independent layers describe ordering possibilities. Execution is sequential. Impact includes direct and transitive consumers, public bindings, linked tests and uncertainty. Python package initializers count as dependencies. Supported imports include Python absolute and relative imports, CommonJS relative require and native ESM import and re-export with explicit extensions. Import aliases and export maps appear in the analysis.

The migration service reuses the Phase 5 through Phase 7 LangGraph workflow. Each batch stages edits together. Public symbols and signatures and newly problematic imports get conservative checks. A failed batch blocks its dependents. Stable source files, tests, manifests and safe assets stay in the candidate archive. The coordinator never creates or deletes user files. Its candidate stays separate from the original. The prompt prioritizes current dependency and dependent snippets, then optional Qdrant context scoped to the snapshot. Qdrant results from edited files are filtered out. RAG defaults to off. Local deterministic dependency context works with RAG off.

Before editing, the service snapshots up to four affected entry files and generates bounded inputs. It captures return values, tagged types, exceptions, observable exit differences and supported stdout from real original-runtime invocations. It runs each probe in a fresh isolated process with the full snapshot. Replay uses the same inputs and the same Phase 7 comparison policy. Repository tests use fixed Python unittest and Node test commands. Linked execution is based on static imports and is a measure of which modules were exercised in that context. Statement and branch coverage are unavailable.

Repair investigates a bounded set of changed files linked to visible regressions or failed tests. Prompt feedback is capped and the original observation data remains fixed. Held-out inputs and expected observations stay out of prompts. A held-out failure or infrastructure error stops automatic repository repair. Each staged repair rechecks the affected files and reruns applicable repository verification before publishing it. Repair history captures findings before and after each staged repair. Sources and outputs sent to the LLM are treated as data.

## API

All endpoints are available in local Swagger at `http://127.0.0.1:8000/docs`. Existing single-file routes remain available.

| Method and route | Contract |
| --- | --- |
| `POST /repositories/analyze` | JSON `{"files":[{"path":"util.py","content":"def divide(a, b):\n    return a / b\n"}]}`. Returns the repository ID and source hash with static evidence and exclusions. |
| `POST /repositories/analyze/zip` | Raw ZIP request body with `Content-Type: application/zip`. Returns the same analysis structure. Paths are relative to the ZIP root. |
| `POST /repositories/plan` | JSON with `repository_id`. Returns the source hash, plan ID, batches, prerequisites, independent layers, affected files, dependency and impact evidence. |
| `POST /repositories/migrate` | JSON with `repository_id`, `source_sha256`, `plan_id` and optional `options`. A mismatched plan or hash returns HTTP 409. |
| `GET /repositories/{repository_id}/report` | Latest migration report for that snapshot. |
| `GET /repositories/{repository_id}/artifacts/{artifact_id}` | Download an artifact using a server-generated ID from the report. |

Default options enable automatic characterization, differential verification, repository tests and repair. Defaults allow up to 12 edited files, two candidate attempts per file invocation, one repository repair, 24 total model requests, a 120-second shared deadline, 12 differential cases and 4,600 dependency-context characters. Synchronous requests share one repository operation lock. Phase 9 adds asynchronous processing through [repository jobs](jobs.md).

The original snapshot and the latest report and artifacts are kept locally under `backend/data/repositories` by default. An installation retains up to 12 snapshots. Snapshots expire after 24 hours and a successful run refreshes retention. The next upload removes expired snapshots. Temporary staging is removed as each run ends. Filesystem access is limited to API-created IDs and validated paths. No API parameter selects a host path, runtime image or shell command. Use a single worker bound to localhost.

### Outcomes

| Repository outcome | Meaning |
| --- | --- |
| `no_changes` | No file was selected for migration. |
| `completed` | All planned edits passed their checks and required verification. With the optional `available` policy, explicitly skipped verification can also accompany completion. Read the separate verification field. |
| `partial` | Some edits were staged and at least one required edit was not accepted. |
| `failed` | No edits were staged and a planned file failed candidate checks. |
| `needs_review` | Outstanding checks, regressions, missing verification or blocked work require review. |

Repository verification gives observed regressions priority. It reports `error` for infrastructure failure without meaningful evidence, `partial` for incomplete or failing verification with some evidence, `unsupported` when requested execution yields no supported evidence and `skipped` when no verification applies. `verified_on_tested_behaviour` requires meaningful passing execution, linked checks for every changed file, required comparisons when differential verification is enabled, and no unresolved verification issues. A staged ZIP can be downloaded for review even when verification fails.

The JSON report contains the full graph evidence, plan, file outcomes, initial findings and remaining counts, observed counterexamples, repair stages and artifact IDs. Markdown summarizes that evidence. The characterization artifact attaches original datasets to the full snapshot hash. Review the patch with `git apply --check migration.patch` from a matching checkout before applying it. Archives contain the sanitized candidate tree and preserve included tests and configuration.

## Run and reproduce

From the project root in PowerShell, install updated dependencies. Preserve your existing root `.env` and set `GROQ_API_KEY` there for live model calls. Keep Python 2 off unless you are using trusted legacy code. Set `CHARACTERIZATION_ENABLE_PYTHON2=1` in the root `.env` for the Python demonstration.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
docker pull python:3.12-slim
docker pull python:2.7.18-slim
docker pull node:20-slim
Set-Location backend
..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

From the repository root in a second PowerShell terminal, run both live demonstrations. The Python package replays pricing through relative imports and a receipt entrypoint. The CommonJS example replays eligibility through a consumer. The live model generates all candidates. A first passing candidate means no repair is needed. A visible recorded regression can trigger automatic repair.

```powershell
.\.venv\Scripts\python.exe .\examples\run_repository_demo.py python --output .\demo-python
.\.venv\Scripts\python.exe .\examples\run_repository_demo.py javascript --output .\demo-js
```

Append `--plan-only` to run the same ZIP ingestion, analysis and planning steps without a model or Docker. Detailed reports, original observations, ZIPs and patches are written to the requested output directories in live mode.

Run tests from the repository root.

```powershell
.\.venv\Scripts\python.exe -m pytest -q backend/tests -m "not docker"
$env:CHARACTERIZATION_ENABLE_PYTHON2 = "1"
.\.venv\Scripts\python.exe -m pytest -q backend/tests -m docker -rs
```

The repository Docker suite exercises original, regressing and corrected snapshots as well as native test discovery. The controlled repair test uses prescribed model responses, real Docker capture and the production repository coordinator. It differs from the live demo, which uses Groq for generation and repair. The offline suite uses fixtures or mocked execution.

### Example artifacts

The [sample plan](examples/plan.controlled.json) puts the CommonJS pricing module before the receipt. The [sample report](examples/repository-report.controlled.json) and [Git patch](examples/repository.controlled.patch) came from one offline API run with a controlled model. The report records `needs_review` and zero comparisons because behavioural execution was disabled for that sample.

## Runtime limits and security

Upload ceilings are 120 entries, 130 KB per file, 1.6 MB unpacked and 1 MB compressed. Supported source is capped at 50,000 characters per file. Portable repository-relative paths, regular ZIP entries, bounded inflation, UTF-8 text and a small safe-asset allowlist are enforced. Credential paths, known credential patterns, dependency directories, artifacts and caches are excluded. Credential detection is heuristic. Remove arbitrary secrets and review the upload before enabling the model or semantic indexing. Groq receives the migrated file and bounded related snippets and verification feedback when enabled.

Docker runs with disabled networking, read-only roots, non-root users, dropped capabilities, no new privileges, resource limits, restricted temporary storage and no host mounts. It consumes input snapshots through bounded tar streams and blocks execution when required Docker controls are unavailable. The harness is not tamper-proof against malicious repository code. Python 2.7 is end-of-life. Enable it only for trusted local inputs.

Unsupported cases include browser and jQuery execution, arbitrary module loaders, service and database dependencies, npm lifecycle scripts, external dependency installation, pytest or Jest orchestration, and package aliases that need bundlers or nonstandard resolution. Python tests should follow root unittest discovery conventions, including packages with `__init__.py`. Node tests should follow `node --test` discovery conventions and use the built-in runner. Async entrypoints, arbitrary object state, file or network side effects, and dynamically defined exports have limited or unavailable characterization. CommonJS can use extensionless local JavaScript paths where Node supports them. ESM imports use explicit suffixes. Captured behavior is limited to selected deterministic cases and supported observations.

## Metrics

`GET /metrics` adds a repository section backed by additive SQLite tables. Attempts are one row per finished repository request. File outcomes are one row per analyzed retained file within a repository request. Repository-internal candidate generation is excluded from single-file metric counts. Changed-file rate is changed files divided by planned files across runs. Repair success rate is accepted repair stages divided by attempted repository repair stages. Regression count sums each run’s highest observed mismatch count across its verification stages, avoiding repeated counting of the same failing cases across retries. Empty rate denominators return null. Counts of edges, cycles, unresolved imports, model requests, infrastructure issues and duration are totals across runs.

## Validation record

The merged Phase 7 baseline passed 139 offline tests. The Phase 8 offline suite passed 158 tests. Both Phase 8 plan-only HTTP demonstrations completed. The sample Git patch passed `git apply --check` and applied to a separate copy of the CommonJS fixture.

The Docker suite collected 24 tests, including six Phase 8 tests. All 24 skipped because the available daemon did not expose memory, swap, CPU or process limits. The Python 2.7 and Node 20 images were also absent from this host. Both live API demo requests produced `needs_review` reports, with zero model requests and zero executed differential comparisons. Groq credentials were absent. Python 2 was disabled in the demo server. The JavaScript request recorded the Docker resource-control error. Real Docker execution and live model repair remain to be demonstrated on a configured local machine.

## Diagnose a stopped repository run

The demo prints the final migration decision, the repository repair stop reason, and separate counts for file-level and repository-level repair. `report.json` gives each comparison's input, expected and actual observations, exception or return type, partition, execution time and exit status. It also records file-level syntax and interface failures. If a candidate changes a public signature or introduces an unsupported import, the file-level repair loop can revise it within the existing budget before review and staging. Original datasets, including files with incomplete capture, are in `original-observations.json`.

If all proposed changes fail file checks or staging, the candidate ZIP contains the original snapshot and target-runtime replay is skipped. Running the original Python 2 bytes under Python 3 can expose a real interpreter difference. A difference from that run cannot be attributed to a migration candidate. Compare the original and candidate hashes and inspect the file outcomes when reading older reports.

The repository repair budget defaults to one attempt. It is distinct from file-level attempts, with a shared deadline and total model-call budget. A repair requires a staged candidate and visible evidence linked to its changes. Held-out failure, sandbox infrastructure failure, exhausted budgets, and oversized feedback each have a reported stop reason. Incomplete capture or replay preserves the partial verification result. A staged repair only replaces the current candidate when the required replay and tests pass.

### Controlled seed with live Groq

Run these commands from the repository root in PowerShell. Set `GROQ_API_KEY` in the root `.env`. For the trusted Python fixture also set `CHARACTERIZATION_ENABLE_PYTHON2=1`. Docker must advertise memory, swap, CPU and PID limits.

```powershell
docker pull python:2.7.18-slim
docker pull python:3.12-slim
docker pull node:20-slim
.\.venv\Scripts\python.exe .\examples\run_repository_demo.py python --controlled-seed --output .\controlled-python
.\.venv\Scripts\python.exe .\examples\run_repository_demo.py javascript --controlled-seed --output .\controlled-js
```

This command runs locally in-process. It captures original behavior in Docker, then applies a known bad initial proposal to a staged snapshot. Python's seed changes division behavior through checkout and receipt. JavaScript's seed changes coercion through the CommonJS consumer. Groq generates and reviews any repaired code. A verified result requires a subsequent reviewed candidate. The public API has no candidate-injection parameter. The Docker integration tests use the same workflow with deterministic model responses.

Use a new output directory to retain the original Windows evidence. If a binary upload is unavailable, make text copies of the reports for attachment.

```powershell
Copy-Item .\demo-python\report.json .\phase8-python-report.txt
Copy-Item .\demo-js\report.json .\phase8-js-report.txt
Copy-Item .\demo-python\original-observations.json .\phase8-python-observations.txt
Copy-Item .\demo-js\original-observations.json .\phase8-js-observations.txt
```
