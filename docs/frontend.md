# Phase 10 web interface

Use the dashboard to check API health and migration statistics. Open the workbench to paste or upload Python or JavaScript, change language, analyze findings, and review the original and migrated code in Monaco. Use the Behavior tab to capture original observations and compare a candidate independently. Test and differential verification options are available before starting a migration.

For repositories, upload a ZIP of up to 1 MB. Review the file tree, findings, circular dependencies, execution batches and affected files. Then queue the plan. Use Migration jobs to filter saved runs, reconnect to live events, request cancellation and open artifacts. Job execution, migration results and verification results display separate statuses. The report shows original observations when available, expected and actual behavior, held-out outcomes, limitations and repair evidence. ZIP, patch, JSON, Markdown, and characterization downloads use the backend artifact endpoints.

The browser renders source and output as text. The backend performs all migration and verification. Groq credentials belong in the root backend configuration and are never needed in the frontend environment.

## Windows setup

Use Node.js 20.19+ or 22.12+ and the existing Python virtual environment. From the repository root:

```powershell
Set-Location D:\legacy-migrator
git switch main
git pull --ff-only
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm --prefix frontend ci
npm --prefix frontend run build
docker compose up -d redis qdrant
docker pull python:2.7.18-slim
docker pull python:3.12-slim
docker pull node:20-slim
```

Keep the existing Groq key in the root `.env`. For trusted Python 2 fixtures, set `CHARACTERIZATION_ENABLE_PYTHON2=1` in that file. Docker Desktop should run Linux containers with the repository's required resource controls.

Start FastAPI from the repository root in one terminal. Restart it after an initial build so that the production bundle is mounted.

```powershell
Set-Location D:\legacy-migrator
Set-Location backend
..\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Start the RQ worker in another terminal:

```powershell
Set-Location D:\legacy-migrator\backend
..\.venv\Scripts\python.exe -m app.jobs.worker
```

Open `http://127.0.0.1:8000/ui/` in your browser. For development, run `npm --prefix frontend run dev` from the root and open `http://127.0.0.1:5173/`. The Vite server proxies API requests to port 8000. To use a different origin, set `VITE_API_BASE` in `frontend/.env.local` and rebuild or restart Vite. FastAPI defaults to allowing the two local Vite origins. For another local frontend port, set `LEGACY_UI_CORS_ORIGINS` to a comma-separated list of exact loopback origins in the root `.env`. The API and worker share the Phase 9 database and snapshot settings.

## Verification commands

Run from the repository root. Browser fixture tests use controlled API responses to exercise failure and success states. The real browser test uses the built frontend, local FastAPI, Redis and the RQ worker.

```powershell
npm --prefix frontend run lint
npm --prefix frontend test
npm --prefix frontend run build
Set-Location frontend
npx playwright install chromium
npm run test:e2e
Set-Location ..
.\.venv\Scripts\python.exe -m pytest -q backend/tests -m "not docker and not redis"
```

With FastAPI and the worker running and the Python 2 image enabled for the trusted fixture:

```powershell
$env:LEGACY_E2E_URL = "http://127.0.0.1:8000/ui/"
$env:LEGACY_TEST_PYTHON = "D:\legacy-migrator\.venv\Scripts\python.exe"
Set-Location frontend
npm run test:e2e
Remove-Item Env:LEGACY_E2E_URL
Remove-Item Env:LEGACY_TEST_PYTHON
```

The real browser test validates submission, plan review and artifact retrieval. Review the resulting job report to confirm migration and verification outcomes. Live Groq calls require a valid API key and live behavior replay requires the supported Docker resource controls.

Set `$env:LEGACY_REQUIRE_VERIFIED = "1"` before the real browser test to require both demo reports to show `verified_on_tested_behaviour`. Run this only with the trusted fixtures, a configured Groq key, and Docker with the required resource controls.

## Validation record

- ESLint, TypeScript and the production build passed.
- Four frontend unit tests and four browser fixture tests passed. Browser tests covered theme persistence, source and ZIP upload, plan review, Monaco diffs, SSE, cancellation, held-out evidence, and artifact downloads.
- The backend passed 179 offline tests and two Redis integration tests.
- The Python and JavaScript browser demos used FastAPI, actual Redis and a separate RQ worker. Both replayed progress events and downloaded the report and candidate ZIP. Both recorded `needs_review` with verification skipped because the environment lacked Groq credentials and the Docker daemon did not expose the required resource controls.
- All 24 Docker sandbox integration tests skipped for those missing controls. Full Groq-backed and Docker-verified browser runs remain to be confirmed on a configured host.

## Phase 11 screenshots

The built interface was captured from Chromium talking to the local FastAPI server. The Metrics screenshot shows the measured static corpus and marks behavioural results as unavailable. See the [Phase 11 evaluation](evaluation.md) for the live-run setup.

![LegacyMigrator dashboard served by FastAPI](images/dashboard.jpg)

![Measured benchmark summary on the Metrics page](images/benchmark-results.jpg)
