# Set up CI on GitHub

These instructions are for the repository owner. Create the workflow files yourself after reviewing the commands. This project runs locally, so the checks have no deployment step and require no Groq secrets.

## 1. Add standard checks on a branch

From `D:\legacy-migrator` in PowerShell, run:

```powershell
git switch main
git pull --ff-only
git switch -c ci/phase11-checks
New-Item -ItemType Directory -Force .github/workflows | Out-Null
notepad .github/workflows/checks.yml
```

Save the following as `checks.yml`.

```yaml
name: Checks
on:
  push:
    branches: [main]
  pull_request:
  workflow_dispatch:

permissions:
  contents: read

jobs:
  backend:
    runs-on: ubuntu-latest
    env:
      EMBEDDER: hash
      METRICS_DB: ${{ runner.temp }}/legacy-test.sqlite
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: '3.12'
          cache: pip
      - uses: actions/setup-node@v4
        with:
          node-version: '22'
      - run: python -m pip install -r requirements.txt
      - run: python -m pytest -q backend/tests -m "not docker and not redis"
      - name: Offline benchmark smoke
        run: >-
          python -m benchmarks smoke --case integer-division --case loose-equality
          --case commonjs-cycle --output bench-runs/ci-smoke
      - uses: actions/upload-artifact@v4
        with:
          name: benchmark-smoke
          path: bench-runs/ci-smoke/
  frontend:
    runs-on: ubuntu-latest
    defaults:
      run:
        working-directory: frontend
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with:
          node-version: '22'
          cache: npm
          cache-dependency-path: frontend/package-lock.json
      - run: npm ci
      - run: npm run lint
      - run: npm test
      - run: npm run build
      - run: npx playwright install --with-deps chromium
      - run: npm run test:e2e -- app.spec.ts
```

## 2. Add a separate Docker integration workflow

Run `notepad .github/workflows/docker-integration.yml`. Save the following in that file. Use the manual trigger for trusted repository code and the checked-in fixtures. Leave Groq credentials unset.

```yaml
name: Docker integration
on:
  workflow_dispatch:

permissions:
  contents: read

jobs:
  sandbox:
    runs-on: ubuntu-latest
    env:
      CHARACTERIZATION_ENABLE_PYTHON2: '1'
      EMBEDDER: hash
      METRICS_DB: ${{ runner.temp }}/legacy-docker.sqlite
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: '3.12'
          cache: pip
      - uses: actions/setup-node@v4
        with:
          node-version: '22'
      - run: python -m pip install -r requirements.txt
      - name: Check required Docker controls
        run: |
          PYTHONPATH=backend python -c 'from app.sandbox.docker_runner import docker_resource_error; reason = docker_resource_error(); raise SystemExit(reason if reason else 0)'
      - name: Pull approved runtime images
        run: |
          docker pull python:2.7.18-slim
          docker pull python:3.12-slim
          docker pull node:20-slim
      - run: python -m pytest -q backend/tests -m docker -rs --junitxml=docker-tests.xml
      - name: Require real execution
        if: success()
        run: |
          python - <<'PY'
          from xml.etree import ElementTree as ET
          tests = ET.parse("docker-tests.xml").findall(".//testcase")
          assert tests and all(test.find("skipped") is None for test in tests), "At least one Docker case did not run"
          PY
      - uses: actions/upload-artifact@v4
        if: always()
        with:
          name: docker-test-report
          path: docker-tests.xml
          if-no-files-found: ignore
```

## 3. Push, review, and enable the checks

```powershell
git diff --check
git add .github/workflows/checks.yml .github/workflows/docker-integration.yml
git commit -m "Add offline checks and manual sandbox integration"
git push -u origin ci/phase11-checks
```

1. Open the repository on GitHub and create a pull request from `ci/phase11-checks` into `main`.
2. In the pull request's **Checks** tab, verify that both standard jobs pass. In **Actions**, open the run and download **benchmark-smoke** to inspect the emitted report.
3. Merge the pull request. Open **Actions → Docker integration → Run workflow**, choose `main`, and review its test results. The manual workflow becomes available once it exists on the default branch.
4. Optionally use **Settings → Rules → Rulesets** to require the successful **backend** and **frontend** checks on `main`. Leave the separate manual check out of required pull request checks.
5. Run the local Windows live-validation commands in [the evaluation guide](evaluation.md) for the Groq-backed full workflow.
