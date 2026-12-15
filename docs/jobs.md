# Phase 9 repository jobs

Phase 9A adds an asynchronous API backed by Redis and RQ. The Phase 8 synchronous APIs remain available. Phase 9B adds selection between Groq and local Ollama for the same generation, review and repair pipeline.

## Architecture and execution guarantees

```mermaid
flowchart LR
    A[Analyze and plan a repository] --> B[Submit job]
    B --> C[SQLite job and event history]
    B --> D[Private immutable job snapshot]
    C --> E[Redis delivery by job ID]
    E --> F[RQ worker]
    D --> F
    F --> G[Phase 8 pipeline]
    G --> H[Job report and artifacts]
    G --> C
    C --> I[Polling and SSE]
```

- The request references the repository ID, source hash and plan ID already returned by the repository endpoints. The API validates them and copies the bounded snapshot into the job's local directory. Redis receives only the RQ function and a job identifier, serialized as JSON.
- SQLite stores job state, timestamps, the request, provider selection and progress events. The worker claims each job transactionally. An OS file lock protects execution across processes on the same PC.
- The worker uses RQ's `SimpleWorker` and timer-based timeouts, which do not require Unix fork or SIGALRM. One worker is the default. The API and worker must share the same local SQLite and job directories, provider settings, and sandbox slot directory.
- The worker retries Redis dispatch up to four consecutive failures. Reconciliation redelivers queued jobs if Redis loses the delivery. Local snapshot-read errors before any migration starts can be retried twice. A worker interruption during migration is reported as a failed job after the lease expires. The coordinator does not automatically replay an interrupted run that may have already used model or execution budget.
- Running cancellation is cooperative. Active Docker CLI processes are polled so they can be stopped promptly. The worker removes the recorded sandbox container and acknowledges cancellation after execution stops. An in-flight model call can take until its configured timeout. After a worker crash, reconciliation checks the ownership lock and retries cleanup of the recorded container. If Docker is down, cancellation can remain pending until the daemon returns.
- Progress describes real stage transitions. The job preserves progress for diagnosis after cancellation. Unpublished candidate output is discarded so it cannot be mistaken for a verified report.
- Published artifacts are job-scoped. The worker stages them on the same filesystem before the completion transaction records the result and migration metrics. Duplicate delivery does not duplicate execution or metrics. The synchronous latest-result pointers remain independent of asynchronous job results.
- The existing Phase 8 limits and verification policies apply. Sandbox slots are shared across API and worker processes through OS file locks. The worker retains the same Docker flags and protected original observations. Configure the same `SANDBOX_MAX_CONCURRENT` and `SANDBOX_LOCK_DIR` across processes.

## API

| Method | Endpoint | Result |
| --- | --- | --- |
| POST | `/jobs` | Phase 8 migration-request body. Returns HTTP 202 and a job ID. Optional `Idempotency-Key` reuses the existing job for the same request. |
| GET | `/jobs?limit=25&offset=0` | Recent jobs with execution state, provider and outcome. |
| GET | `/jobs/{job_id}` | Status, current stage, error, migration outcome and verification outcome. Timestamps are Unix seconds. |
| GET | `/jobs/{job_id}/events` | SSE `progress` events with IDs, JSON stage details and idle heartbeats. |
| POST | `/jobs/{job_id}/cancel` | Cancel a queued job or request cancellation of an active job. Repeated cancellation is safe. |
| GET | `/jobs/{job_id}/report` | Phase 8 JSON report for a completed job. |
| GET | `/jobs/{job_id}/artifacts/{artifact_id}` | Download one artifact ID from that job's report. |

Job states are `queued`, `running`, `cancel_requested`, `cancelled`, `completed`, and `failed`. A completed job can have a migration outcome of `needs_review` and incomplete verification. A mismatched plan, server duration cap, or reused idempotency key with different input returns 409. A full queue or storage budget returns 429. Reports and artifacts that are unavailable or expired return 404.

The SSE stream sends `id`, `event: progress`, and JSON `data`. Reconnect with `Last-Event-ID` or `?after=`. A `reset` event provides the current snapshot if the cursor predates retained events. The stream closes after terminal status and gives idle heartbeats about every 15 seconds. Poll the job endpoint when SSE is unavailable.

## Windows PowerShell setup

Use the repository root. Keep the API and worker connected to the same checkout and `.env`. For Groq, set `MIGRATION_LLM_PROVIDER=groq` and a valid `GROQ_API_KEY` in the root `.env`. Enable `CHARACTERIZATION_ENABLE_PYTHON2=1` only for trusted legacy code.

```powershell
Set-Location D:\legacy-migrator
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
docker compose up -d redis qdrant
docker pull python:2.7.18-slim
docker pull python:3.12-slim
docker pull node:20-slim
```

In the API terminal:

```powershell
Set-Location D:\legacy-migrator\backend
..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

In the worker terminal:

```powershell
Set-Location D:\legacy-migrator\backend
..\.venv\Scripts\python.exe -m app.jobs.worker
```

In a third terminal, submit the real demo fixtures and save their artifacts. These commands use the configured live provider. They preserve the actual migration outcome and exit with a failure code on incomplete migration.

```powershell
Set-Location D:\legacy-migrator
.\.venv\Scripts\python.exe .\examples\run_repository_job_demo.py python --output .\demo-job-python
.\.venv\Scripts\python.exe .\examples\run_repository_job_demo.py javascript --output .\demo-job-js
.\.venv\Scripts\python.exe .\examples\run_repository_job_demo.py python --cancel-running --output .\demo-job-cancel
```

To submit and inspect a job manually, use the following example. It uses an existing demo's saved plan to provide a repository ID, hash and plan ID. If the snapshot has expired, rerun the demo's analysis first.

```powershell
$base = "http://127.0.0.1:8000"
$plan = Get-Content .\demo-job-python\plan.json -Raw | ConvertFrom-Json
$payload = @{
    repository_id = $plan.repository_id
    source_sha256 = $plan.source_sha256
    plan_id = $plan.plan_id
} | ConvertTo-Json
$job = Invoke-RestMethod "$base/jobs" -Method Post -ContentType "application/json" -Body $payload -Headers @{"Idempotency-Key" = [guid]::NewGuid().ToString()}
$id = $job.job_id
Invoke-RestMethod "$base/jobs"
Invoke-RestMethod "$base/jobs/$id"
curl.exe -N "$base/jobs/$id/events"
```

Use a separate terminal for cancellation while monitoring, or stop the SSE command with Ctrl+C and then send the cancel request.

```powershell
Invoke-RestMethod "$base/jobs/$id/cancel" -Method Post
Invoke-RestMethod "$base/jobs/$id"
```

For a completed job, retrieve its report and download the candidate artifact.

```powershell
$report = Invoke-RestMethod "$base/jobs/$id/report"
Invoke-WebRequest "$base/jobs/$id/artifacts/$($report.artifacts.archive)" -OutFile .\candidate.zip
```

## Ollama

Install Ollama on the same PC and start its server. Pull a model that fits your local resources. The repository does not download models or start Ollama automatically.

```powershell
ollama pull qwen2.5-coder:7b
ollama list
Invoke-RestMethod "http://127.0.0.1:11434/api/tags"
```

Set the following in the root `.env` and restart both API and worker:

```dotenv
MIGRATION_LLM_PROVIDER=ollama
OLLAMA_BASE_URL=http://127.0.0.1:11434
OLLAMA_MODEL=qwen2.5-coder:7b
```

```powershell
Set-Location D:\legacy-migrator
.\.venv\Scripts\python.exe .\examples\run_repository_job_demo.py javascript --output .\demo-job-ollama
```

Ollama uses a loopback HTTP endpoint, disables HTTP proxy inheritance, and uses the same typed review and suggestion schemas as Groq. A missing model, invalid response or unavailable Ollama server produces explicit failure evidence. There is no automatic provider fallback. Jobs retain the provider name, model and local endpoint configuration that was selected at submission. A worker with different settings reports an execution failure. To switch providers, finish or cancel existing jobs, update the settings, and restart both processes.

## Limits and tests

The default limit is eight queued jobs and one concurrently executing asynchronous job. Queue entries expire after one hour. Terminal jobs, progress and artifacts are retained for 24 hours by default. The worker performs cleanup and reconciles jobs every two seconds. Defaults reserve up to 16 MB of artifact storage per job within a 160 MB local job limit and retain 250 events per job. The Phase 8 request supplies its existing migration, model, repair and sandbox budgets. `JOB_MAX_DURATION_SECONDS` can lower the 300-second request ceiling. See `.env.example` for local overrides. Keep services bound to localhost. The queue and worker are designed for a trusted local PC.

From the project root:

```powershell
.\.venv\Scripts\python.exe -m pytest -q backend/tests -m "not docker and not redis" -rs
$env:TEST_JOB_REDIS_URL = "redis://127.0.0.1:6379/12"
.\.venv\Scripts\python.exe -m pytest -q backend/tests -m redis -rs
Remove-Item Env:TEST_JOB_REDIS_URL
$env:CHARACTERIZATION_ENABLE_PYTHON2 = "1"
.\.venv\Scripts\python.exe -m pytest -q backend/tests -m docker -rs
```

Use a Redis logical database reserved for integration tests. The Redis integration starts a separate real worker process. Docker tests require a Docker Desktop Linux engine that exposes memory, swap, CPU and PID controls.

## Validation record

The Phase 8 baseline passed 167 offline tests. Phase 9 passed 180 offline tests and two integration tests with an actual Redis server and a separate RQ worker. The Redis tests covered API restart, durable artifacts, and cancellation of an in-flight request to a controlled local model endpoint. Groq and Ollama selection and structured output were tested with controlled responses.

Both asynchronous demo fixtures ran through the real API and worker. They produced job reports with a migration outcome of `needs_review`, zero live model requests and skipped behavioral replay. The Cloud host lacked Groq credentials and the Docker daemon did not expose the required memory, swap, CPU and PID controls. All 24 Docker sandbox integration tests skipped. The autonomous cancellation demo finished before it could observe a running job in this environment. Windows worker execution, live Groq verification and a live Ollama model remain local validation steps.
