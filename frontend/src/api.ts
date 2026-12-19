export type Language = 'python' | 'javascript'
export type Finding = { line: number; rule_id: string; severity: 'info' | 'warning' | 'error'; message: string; snippet: string }
export type Analysis = { finding_count: number; findings: Finding[] }
export type ResultObject = Record<string, unknown>

export type Comparison = {
  status: string; matched_cases: number; mismatched_cases: number; eligible_cases: number;
  skipped_cases: number; unsupported_cases?: number; holdout?: { status: string; planned: number; matched: number; mismatched: number }; cases: ResultObject[]; limitations: string[]; counterexamples: ResultObject[];
}
export type Characterization = {
  status: string; generated_cases: number; captured_cases: number; dataset_id: string | null;
  functions: ResultObject[]; cases: ResultObject[]; issues: string[];
}
export type Migration = {
  final_code: string; explanation: string; migration_status: string; findings_fixed: number;
  findings_before: number; findings_after: number | null; verified: boolean; syntax_valid: boolean | null;
  verification: { status: string; output: string; tests_run: number | null; tests_failed: number | null };
  failure_reason: string | null; reviewer_verdict: string | null; syntax_errors: string[];
  resolved_findings?: Finding[]; remaining_findings: Finding[]; introduced_findings: Finding[]; differential: Comparison | null;
  evidence?: { resolved_findings: Finding[] } | null;
  characterization: Characterization | null; repair_history: ResultObject[];
}
export type Repository = {
  repository_id: string; total_files: number; supported_source_files: number;
  files_requiring_migration: string[]; excluded: { path: string; reason: string }[]; unsupported_files: string[];
  files: { path: string; language: string | null; kind: string; findings: Finding[]; semantic_review: string[] }[];
}
export type Plan = {
  plan_id: string; repository_id: string; source_sha256: string; affected_files: string[];
  migration_files: string[]; order: string[]; cycles: string[][]; required_verification: string[]; warnings: string[];
  batches: { id: number; files: string[]; migrate: string[]; depends_on: number[]; cyclic: boolean }[];
  dependencies: { source: string; target: string | null; reference: string; status: string; reason: string | null }[];
}
export type JobStatus = 'queued' | 'running' | 'cancel_requested' | 'cancelled' | 'completed' | 'failed'
export type Job = {
  job_id: string; repository_id: string; status: JobStatus; stage: string; created_at: number;
  updated_at: number; finished_at: number | null; error: string | null; provider: string;
  migration_status: string | null; verification_status: string | null;
}
export type JobEvent = {
  stage: string; state: JobStatus; at: number; path?: string; batch?: number; attempt?: number; mismatches?: number;
}
export type RepositoryReport = {
  status: string; termination_reason: string; modified_files: string[]; llm_requests: number;
  repository_repair_attempts: number; duration_s: number; artifacts: Record<string, string>;
  verification: { status: string; issues: string[]; comparisons: number; regressions: number; counterexamples: ResultObject[]; entrypoints?: Record<string, Comparison>; tests?: Record<string, ResultObject> };
  files: { path: string; status: string; detail: string; syntax_valid?: boolean | null; syntax_errors?: string[]; file_verification?: string | null; remaining_findings?: Finding[]; resolved_findings?: Finding[] }[];
  repair_history: ResultObject[]; limitations: string[];
}
export type Metrics = ResultObject & { repository?: ResultObject; differential?: ResultObject; characterization?: ResultObject }

const prefix = (import.meta.env.VITE_API_BASE ?? (import.meta.env.DEV ? '/api' : '')).replace(/\/$/, '')
export const apiUrl = (path: string) => prefix + path

export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

export function errorDetail(detail: unknown, fallback: string): string {
  if (typeof detail === 'string' && detail) return detail
  if (Array.isArray(detail)) {
    return detail.map((item) => {
      if (typeof item !== 'object' || item === null || !('msg' in item)) return ''
      const key = 'loc' in item && Array.isArray(item.loc) ? item.loc.slice(1).join('.') : ''
      return key ? `${key}: ${item.msg}` : String(item.msg)
    }).filter(Boolean).join(' · ') || fallback
  }
  return fallback
}

export async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  let response: Response
  try {
    response = await fetch(apiUrl(path), { ...options, cache: 'no-store' })
  } catch (error) {
    if (error instanceof Error && error.name === 'AbortError') throw error
    throw new Error('Could not reach LegacyMigrator. Check that the API is running.')
  }
  const payload: unknown = await response.json().catch(() => null)
  if (!response.ok) {
    const detail = typeof payload === 'object' && payload !== null && 'detail' in payload ? payload.detail : null
    throw new ApiError(response.status, errorDetail(detail, `Request failed (HTTP ${response.status}).`))
  }
  if (payload === null) throw new Error('The API returned an unreadable response.')
  return payload as T
}

export function post<T>(path: string, body: unknown, headers?: Record<string, string>): Promise<T> {
  return api<T>(path, { method: 'POST', headers: { 'Content-Type': 'application/json', ...headers }, body: JSON.stringify(body) })
}

export const message = (error: unknown) => error instanceof Error ? error.message : 'The request could not be completed.'
export const label = (value: string | null | undefined) => value?.replaceAll('_', ' ') ?? 'Unavailable'
export const terminal = (status: JobStatus | undefined) => status === 'completed' || status === 'cancelled' || status === 'failed'
export const idRoute = (value: string) => encodeURIComponent(value)
