import type { JobEvent } from './api'

export type EventRow = JobEvent & { id: string }

export function retainEvent(rows: EventRow[], id: string, event: JobEvent): EventRow[] {
  if (!id || rows.some((row) => row.id === id)) return rows
  return [...rows, { ...event, id }].slice(-250)
}

export function statusTone(value: string | null | undefined) {
  if (['completed', 'verified', 'verified_on_tested_behaviour', 'equivalent_on_tested_inputs', 'approve', 'passed', 'no_changes'].includes(value ?? '')) return 'good'
  if (['failed', 'error', 'regression_detected', 'timeout', 'mismatched'].includes(value ?? '')) return 'bad'
  if (['needs_review', 'running', 'queued', 'cancel_requested', 'partial', 'unsupported', 'warning', 'incomplete'].includes(value ?? '')) return 'attention'
  return 'muted'
}
