import type { ReactNode } from 'react'
import { AlertCircle, ArrowDownToLine, FileCode2, LoaderCircle } from 'lucide-react'
import { label } from './api'
import type { Finding, ResultObject } from './api'
import { statusTone } from './job-events'

export function Status({ value }: { value: string | null | undefined }) {
  const tone = statusTone(value)
  return <span className={`status ${tone}`}><i />{label(value)}</span>
}

export function ErrorNotice({ children }: { children: ReactNode }) {
  return <div className="notice error" role="alert"><AlertCircle size={17} /><span>{children}</span></div>
}

export function Loading({ children = 'Loading…' }: { children?: ReactNode }) {
  return <div className="loading" role="status"><LoaderCircle size={17} className="spin" />{children}</div>
}

export function Empty({ title, children, icon }: { title: string; children?: ReactNode; icon?: ReactNode }) {
  return <div className="empty"><div className="empty-icon">{icon ?? <FileCode2 size={24} />}</div><strong>{title}</strong>{children && <p>{children}</p>}</div>
}

export function PageTitle({ title, description, actions }: { title: string; description: string; actions?: ReactNode }) {
  return <div className="page-title"><div><h1>{title}</h1><p>{description}</p></div>{actions && <div className="page-actions">{actions}</div>}</div>
}

export function Stat({ title, value }: { title: string; value: ReactNode }) {
  return <div className="stat"><span>{title}</span><strong>{value}</strong></div>
}

export function FindingList({ findings }: { findings: Finding[] }) {
  return findings.length ? <ul className="finding-list">{findings.map((finding, index) =>
    <li key={`${finding.rule_id}-${finding.line}-${index}`}><div className="inline"><Status value={finding.severity} /><span className="mono muted">Line {finding.line}</span></div><strong>{finding.message}</strong><code>{finding.snippet}</code></li>
  )}</ul> : <Empty title="No findings">The analyzer found no matching legacy patterns.</Empty>
}

export function EvidenceList({ rows, title }: { rows: ResultObject[]; title: string }) {
  if (!rows.length) return null
  return <details className="details"><summary>{title} <span>{rows.length}</span></summary>
    {rows.map((row, index) => <details key={index} className="detail-row"><summary>{String(row.function ?? row.function_name ?? row.source_file ?? row.case_id ?? `Entry ${index + 1}`)} {typeof row.status === 'string' && <Status value={row.status} />}</summary><pre>{JSON.stringify(row, null, 2)}</pre></details>)}
  </details>
}

export function downloadBlob(filename: string, payload: Blob) {
  const href = URL.createObjectURL(payload)
  const link = document.createElement('a')
  link.href = href
  link.download = filename
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(href), 1000)
}

export function downloadText(filename: string, text: string) {
  downloadBlob(filename, new Blob([text], { type: 'text/plain;charset=utf-8' }))
}

export function Download({ filename, text }: { filename: string; text: string }) {
  return <button type="button" className="button small" onClick={() => downloadText(filename, text)}><ArrowDownToLine size={15} /> Download</button>
}
