import { expect, test, type Page } from '@playwright/test'

test.skip(!!process.env.LEGACY_E2E_URL, 'API fixture tests run on the frontend development server')

const jobId = 'a'.repeat(32)
const repoId = 'b'.repeat(32)
const artifactId = 'c'.repeat(32)
const finding = { line: 2, rule_id: 'print-statement', severity: 'warning', message: 'Legacy print statement.', snippet: 'print value' }
const job = {
  job_id: jobId, repository_id: repoId, status: 'running', stage: 'file', created_at: Date.now() / 1000,
  updated_at: Date.now() / 1000, finished_at: null, error: null, provider: 'groq',
  migration_status: null, verification_status: null,
}

async function standardRoutes(page: Page) {
  await page.route('**/api/health', (route) => route.fulfill({ json: { status: 'ok' } }))
  await page.route('**/api/jobs?limit=5', (route) => route.fulfill({ json: [] }))
  await page.route('**/api/metrics', (route) => route.fulfill({ json: {
    total_migrations: 7, findings_fixed: 9, verification_pass_rate: 0.5, repository: { attempts: 3, verification: { partial: 1 } },
  } }))
}

test('dashboard uses backend counts and persists the theme at narrow widths', async ({ page }) => {
  await standardRoutes(page)
  await page.goto('./')
  await expect(page.getByRole('heading', { name: 'Migration dashboard' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Backend online' })).toBeVisible()
  await expect(page.locator('.stat').filter({ hasText: 'Single-file migrations' })).toContainText('7')
  await page.getByRole('button', { name: 'Switch to dark theme' }).click()
  await page.reload()
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
  await page.setViewportSize({ width: 390, height: 844 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390)
})

test('upload, analyze and open a Monaco diff without calling partial verification successful', async ({ page }) => {
  await standardRoutes(page)
  await page.route('**/api/analyze', async (route) => {
    expect(route.request().postDataJSON()).toEqual({ code: 'value = 1\nprint value\n', language: 'python' })
    await route.fulfill({ json: { finding_count: 1, findings: [finding] } })
  })
  await page.route('**/api/migrate', async (route) => {
    expect(route.request().postDataJSON().differential_verification.auto_repair).toBe(true)
    await route.fulfill({ json: {
      final_code: 'value = 1\nprint(value)\n', explanation: 'Review the remaining behavioral evidence.',
      migration_status: 'needs_review', findings_fixed: 1, findings_after: 0, syntax_valid: true,
      verification: { status: 'skipped', tests_run: null }, remaining_findings: [], introduced_findings: [],
      repair_history: [], differential: { status: 'partial', matched_cases: 1, mismatched_cases: 0, skipped_cases: 1,
        eligible_cases: 2, cases: [], limitations: ['One case could not run.'], counterexamples: [] },
    } })
  })
  await page.goto('./#workbench')
  await page.getByLabel('Upload source file').setInputFiles({ name: 'legacy.py', mimeType: 'text/plain', buffer: Buffer.from('value = 1\nprint value\n') })
  await expect(page.getByText('legacy.py')).toBeVisible()
  await expect(page.locator('.monaco-editor')).toBeVisible()
  await page.getByRole('button', { name: 'Analyze', exact: true }).click()
  await expect(page.getByText('Line 2')).toBeVisible()
  await expect(page.getByText('Legacy print statement.')).toBeVisible()
  await page.getByText('Tests and verification').click()
  await page.getByLabel('Require behavioral verification').check()
  await page.getByRole('button', { name: 'Run migration' }).click()
  await expect(page.getByText('needs review', { exact: true })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Code comparison' })).toBeVisible()
  await expect(page.locator('.monaco-diff-editor')).toBeVisible()
  await page.getByRole('button', { name: 'Behavior', exact: true }).click()
  await expect(page.getByText('partial', { exact: true })).toHaveClass(/attention/)
})

test('validate ZIP, review circular dependencies, follow SSE and cancel', async ({ page }) => {
  await standardRoutes(page)
  let state = job
  await page.route('**/api/repositories/analyze/zip', (route) => route.fulfill({ json: {
    repository_id: repoId, total_files: 2, supported_source_files: 2, files_requiring_migration: ['pkg/main.py'],
    excluded: [], unsupported_files: [], files: [
      { path: 'pkg/main.py', kind: 'source', language: 'python', findings: [finding], semantic_review: [] },
      { path: 'pkg/helper.py', kind: 'source', language: 'python', findings: [], semantic_review: [] },
    ],
  } }))
  await page.route('**/api/repositories/plan', (route) => route.fulfill({ json: {
    repository_id: repoId, plan_id: 'd'.repeat(64), source_sha256: 'e'.repeat(64), order: ['pkg/main.py', 'pkg/helper.py'],
    affected_files: ['pkg/main.py'], migration_files: ['pkg/main.py'], cycles: [['pkg/main.py', 'pkg/helper.py']],
    dependencies: [{ source: 'pkg/main.py', target: 'pkg/helper.py', reference: 'helper', status: 'local' }],
    batches: [{ id: 1, files: ['pkg/main.py', 'pkg/helper.py'], migrate: ['pkg/main.py'], depends_on: [], cyclic: true }],
    warnings: [], required_verification: ['Repository tests'],
  } }))
  await page.route('**/api/jobs', (route) => {
    expect(route.request().headers()['idempotency-key']).toBeTruthy()
    expect(route.request().postDataJSON().plan_id).toBe('d'.repeat(64))
    return route.fulfill({ status: 202, json: state })
  })
  await page.route(`**/api/jobs/${jobId}`, (route) => route.fulfill({ json: state }))
  await page.route(`**/api/jobs/${jobId}/events`, (route) => route.fulfill({ contentType: 'text/event-stream',
    body: 'id: 1\nevent: progress\ndata: {"stage":"file","state":"running","path":"pkg/main.py","batch":1,"at":100}\n\n' }))
  await page.route(`**/api/jobs/${jobId}/cancel`, (route) => {
    state = { ...job, status: 'cancel_requested' }
    return route.fulfill({ json: state })
  })

  await page.goto('./#repositories')
  await page.getByLabel('Repository ZIP').setInputFiles({ name: 'bad.zip', mimeType: 'application/zip', buffer: Buffer.from('bad') })
  await expect(page.getByRole('alert')).toContainText('ZIP')
  await page.getByLabel('Repository ZIP').setInputFiles({ name: 'source.zip', mimeType: 'application/zip', buffer: Buffer.from([80,75,3,4]) })
  await page.getByRole('button', { name: 'Analyze repository' }).click()
  await expect(page.getByText('Circular dependencies')).toBeVisible()
  await expect(page.locator('.react-flow__node.cycle-node')).toHaveCount(2)
  await page.getByRole('button', { name: 'Migration plan', exact: true }).click()
  await expect(page.getByText('Batch 1', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Queue migration' }).click()
  await expect(page).toHaveURL(new RegExp(jobId))
  await expect(page.getByText('file · Batch 1')).toBeVisible()
  await page.getByRole('button', { name: 'Cancel job' }).click()
  await expect(page.getByText('cancel requested', { exact: true })).toBeVisible()
})

test('reload a completed job, review held-out evidence and download its artifact', async ({ page }) => {
  await standardRoutes(page)
  await page.route(`**/api/jobs/${jobId}`, (route) => route.fulfill({ json: {
    ...job, status: 'completed', migration_status: 'needs_review', verification_status: 'regression_detected',
  } }))
  await page.route(`**/api/jobs/${jobId}/events`, (route) => route.fulfill({ contentType: 'text/event-stream',
    body: 'id: 2\nevent: progress\ndata: {"stage":"completed","state":"completed","at":100}\n\n' }))
  await page.route(`**/api/jobs/${jobId}/report`, (route) => route.fulfill({ json: {
    status: 'needs_review', termination_reason: 'Held-out regression requires review.', modified_files: ['pkg/main.py'],
    llm_requests: 2, repository_repair_attempts: 1, duration_s: 1, files: [], limitations: [], repair_history: [],
    artifacts: { archive: artifactId }, verification: { status: 'regression_detected', comparisons: 2, regressions: 1,
      issues: ['Held-out verification failed.'], counterexamples: [], entrypoints: {
        'pkg/main.py': { status: 'regression_detected', matched_cases: 1, mismatched_cases: 1, skipped_cases: 0,
          holdout: { status: 'failed', planned: 1, matched: 0 }, limitations: [], cases: [], counterexamples: [] },
      } },
  } }))
  await page.route(`**/api/jobs/${jobId}/artifacts/${artifactId}`, (route) => route.fulfill({
    contentType: 'application/zip', headers: { 'Content-Disposition': 'attachment; filename=candidate.zip' }, body: 'PK',
  }))
  await page.goto(`./#jobs/${jobId}`)
  await page.reload()
  await expect(page.getByText('Held-out regression requires review.')).toBeVisible()
  await page.getByText('pkg/main.py', { exact: true }).click()
  await expect(page.getByText('Held-out cases', { exact: true })).toBeVisible()
  const downloaded = page.waitForEvent('download')
  await page.getByRole('button', { name: 'Migrated ZIP' }).click()
  expect((await downloaded).suggestedFilename()).toBe('candidate.zip')
})

test('benchmark analytics displays missing behavioural measurements explicitly', async ({ page }) => {
  await standardRoutes(page)
  await page.route('**/api/benchmarks/summary', (route) => route.fulfill({ json: {
    configuration: { mode: 'smoke', benchmark_version: '11.1', model: null },
    recorded_rows: 3, planned_rows: 3,
    summary: { smoke: {
      runs: 3, target_syntax_validity: 2 / 3, behavioural_correctness_rate: null,
      independent_verification_coverage: null, infrastructure_failures: 0, p95_migration_s: null, llm_requests: 0,
    } },
  } }))
  await page.goto('./#metrics')
  const results = page.getByRole('region', { name: 'Benchmark results' })
  await expect(results.getByText('Behavioural measurements are unavailable for this run.')).toBeVisible()
  await expect(results.getByRole('row', { name: /Static analysis smoke/ })).toContainText('66.7%')
  await expect(results.getByRole('meter')).toHaveCount(0)
})
