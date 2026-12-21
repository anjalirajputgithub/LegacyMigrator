import { execFileSync } from 'node:child_process'
import { resolve } from 'node:path'
import { expect, test } from '@playwright/test'

test.skip(!process.env.LEGACY_E2E_URL, 'Requires the built frontend, FastAPI, Redis and the RQ worker')

for (const language of ['python', 'javascript']) test(`uploads a real ${language} repository and downloads RQ artifacts`, async ({ page }) => {
  test.setTimeout(300_000)
  const fixture = resolve('../examples/repository', language)
  const python = process.env.LEGACY_TEST_PYTHON ?? 'python'
  const zip = execFileSync(python, ['-c', 'from pathlib import Path; from io import BytesIO; import sys,zipfile; root=Path(sys.argv[1]); mem=BytesIO(); z=zipfile.ZipFile(mem,"w"); [z.write(p,p.relative_to(root)) for p in root.rglob("*") if p.suffix in {".py",".cjs",".js"}]; z.close(); sys.stdout.buffer.write(mem.getvalue())', fixture])
  await page.goto('./#repositories')
  await expect(page.getByRole('button', { name: 'Backend online' })).toBeVisible()
  await page.getByLabel('Repository ZIP').setInputFiles({ name: `${language}-fixture.zip`, mimeType: 'application/zip', buffer: zip })
  await page.getByRole('button', { name: 'Analyze repository' }).click()
  await expect(page.locator('.react-flow__node').first()).toBeVisible({ timeout: 30_000 })
  await page.getByRole('button', { name: 'Migration plan', exact: true }).click()
  await expect(page.getByText('Batch 1', { exact: true })).toBeVisible()
  if (process.env.LEGACY_E2E_USE_RAG === '1') {
    await page.getByLabel('Index repository context').check()
  }
  await page.getByRole('button', { name: 'Queue migration' }).click()
  await expect(page.getByRole('heading', { name: 'Migration report' })).toBeVisible({ timeout: 240_000 })
  await expect(page.locator('.event-list').getByText('artifacts', { exact: true })).toBeVisible()
  const reportStatus = page.locator('section').filter({ has: page.getByRole('heading', { name: 'Migration report' }) })
  if (process.env.LEGACY_REQUIRE_VERIFIED === '1') {
    await expect(reportStatus.getByText('verified on tested behaviour', { exact: true })).toBeVisible()
  }
  console.log(language, await reportStatus.locator('.status').first().textContent(),
    await reportStatus.locator('.status').nth(1).textContent())
  const download = page.waitForEvent('download')
  await page.getByRole('button', { name: 'JSON report' }).click()
  expect((await download).suggestedFilename()).toBe('report.json')
  const zipDownload = page.waitForEvent('download')
  await page.getByRole('button', { name: 'Migrated ZIP' }).click()
  expect((await zipDownload).suggestedFilename()).toBe('candidate.zip')
})
