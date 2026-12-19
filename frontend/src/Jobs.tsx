import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Activity, ArrowLeft, ArrowRight, ArrowDownToLine, Clock3, FileDiff, Radio, RefreshCw, Square } from 'lucide-react'
import { api, ApiError, apiUrl, type Characterization, idRoute, type Job, type JobEvent, type JobStatus, label, message, post, type RepositoryReport, terminal } from './api'
import { downloadBlob, Empty, ErrorNotice, EvidenceList, FindingList, Loading, PageTitle, Stat, Status } from './components'
import { retainEvent, type EventRow } from './job-events'
import { ComparisonEvidence } from './Workbench'

const pageSize = 25
const artifacts: Record<string, { title: string; name: string }> = {
  archive: { title: 'Migrated ZIP', name: 'candidate.zip' },
  patch: { title: 'Git patch', name: 'migration.patch' },
  json: { title: 'JSON report', name: 'report.json' },
  markdown: { title: 'Markdown report', name: 'report.md' },
  characterization: { title: 'Characterization dataset', name: 'original-observations.json' },
}

const duration = (seconds: number) => seconds < 60 ? `${Math.round(seconds)}s` : `${Math.floor(seconds / 60)}m ${Math.floor(seconds % 60)}s`

export function JobsTable({ jobs }: { jobs: Job[] }) {
  if (!jobs.length) return <Empty title="No jobs to show" icon={<Activity size={24} />}>Queue a repository migration to see it here.</Empty>
  return <div className="table-wrap"><table className="data-table">
    <thead><tr><th>Job</th><th>Execution</th><th>Migration</th><th>Verification</th><th>Submitted</th><th><span className="visually-hidden">Open</span></th></tr></thead>
    <tbody>{jobs.map((job) => <tr key={job.job_id}>
      <td><a className="mono job-id" href={`#jobs/${job.job_id}`}>{job.job_id.slice(0, 10)}</a></td>
      <td><Status value={job.status} /></td><td><Status value={job.migration_status} /></td><td><Status value={job.verification_status} /></td>
      <td className="subtle">{new Date(job.created_at * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })}</td>
      <td><a href={`#jobs/${job.job_id}`} aria-label={`Open job ${job.job_id.slice(0, 10)}`} className="icon-button"><ArrowRight size={17} /></a></td>
    </tr>)}</tbody>
  </table></div>
}

export function History() {
  const [filter, setFilter] = useState('')
  const [page, setPage] = useState(0)
  const jobs = useQuery({ queryKey: ['jobs', page, filter], queryFn: ({ signal }) =>
    api<Job[]>(`/jobs?limit=${pageSize}&offset=${page * pageSize}${filter ? `&status=${filter}` : ''}`, { signal }), refetchInterval: 8_000 })
  return <>
    <PageTitle title="Migration jobs" description="Browse repository runs, monitor active work, and open saved reports."
      actions={<a className="button primary" href="#repositories">New repository job <ArrowRight size={16} /></a>} />
    <section className="panel">
      <div className="panel-header"><div><h2>Job history</h2><p>Execution, migration, and verification are tracked separately.</p></div>
        <div className="inline wrap"><select aria-label="Filter by execution status" value={filter} onChange={(event) => { setFilter(event.target.value); setPage(0) }}>
          <option value="">All statuses</option>{(['queued', 'running', 'cancel_requested', 'cancelled', 'completed', 'failed'] as JobStatus[]).map((state) => <option key={state} value={state}>{label(state)}</option>)}
        </select><button aria-label="Refresh jobs" className="icon-button" onClick={() => void jobs.refetch()}><RefreshCw size={17} /></button></div>
      </div>
      {jobs.isPending ? <Loading>Loading job history…</Loading> : jobs.isError ? <ErrorNotice>{message(jobs.error)}</ErrorNotice> : <JobsTable jobs={jobs.data} />}
      <div className="panel-actions"><button className="button small" disabled={page === 0} onClick={() => setPage(page - 1)}>Previous</button>
        <span className="muted">Page {page + 1}</span><button className="button small" disabled={(jobs.data?.length ?? 0) < pageSize} onClick={() => setPage(page + 1)}>Next</button></div>
    </section>
  </>
}

function Patch({ path }: { path: string }) {
  const patch = useQuery({
    queryKey: ['patch', path],
    queryFn: async ({ signal }) => {
      const response = await fetch(apiUrl(path), { signal })
      if (!response.ok) throw new Error(`Patch could not be loaded (HTTP ${response.status}).`)
      return response.text()
    },
    enabled: false,
  })
  return <div className="patch">
    <button className="button small" disabled={patch.isFetching} onClick={() => void patch.refetch()}><FileDiff size={16} />{patch.isFetching ? 'Loading…' : 'Preview code changes'}</button>
    {patch.isError && <ErrorNotice>{message(patch.error)}</ErrorNotice>}
    {patch.data !== undefined && (patch.data ? <pre aria-label="Original and migrated code differences">{patch.data.split('\n').map((line, index) =>
      <span className={line.startsWith('+') ? 'added-line' : line.startsWith('-') ? 'removed-line' : line.startsWith('@@') ? 'context-line' : ''} key={index}>{line}{'\n'}</span>)}</pre> : <p className="muted">The report contains no source changes.</p>)}
  </div>
}

function ArtifactDownload({ path, kind }: { path: string; kind: string }) {
  const artifact = artifacts[kind] ?? { title: label(kind), name: 'artifact' }
  const download = useMutation({
    mutationFn: async () => {
      const response = await fetch(apiUrl(path))
      if (!response.ok) throw new Error(`Download failed (HTTP ${response.status}).`)
      downloadBlob(artifact.name, await response.blob())
    },
  })
  return <div>
    <button className="button small" disabled={download.isPending} onClick={() => download.mutate()}>
      <ArrowDownToLine size={15} />{download.isPending ? 'Downloading…' : artifact.title}
    </button>
    {download.isError && <ErrorNotice>{message(download.error)}</ErrorNotice>}
  </div>
}

function OriginalObservations({ path }: { path: string }) {
  const captures = useQuery({
    queryKey: ['observations', path],
    queryFn: ({ signal }) => api<{ entrypoints?: Record<string, Characterization>; issues?: string[] }>(path, { signal }),
    enabled: false,
  })
  const entries = Object.entries(captures.data?.entrypoints ?? {})
  return <div className="evidence-stack">
    <button className="button small justify-self-start" disabled={captures.isFetching} onClick={() => void captures.refetch()}>
      {captures.isFetching ? 'Loading observations…' : 'View original observations'}
    </button>
    {captures.isError && <ErrorNotice>{message(captures.error)}</ErrorNotice>}
    {captures.data && !entries.length && <p>No original observations were captured.</p>}
    {captures.data?.issues?.map((issue) => <p key={issue}>{issue}</p>)}
    {entries.map(([file, dataset]) => <details className="details" key={file}><summary><code>{file}</code> <Status value={dataset.status} /></summary>
      <p>{dataset.captured_cases} of {dataset.generated_cases} cases captured</p>
      <EvidenceList rows={dataset.functions ?? []} title="Discovered functions" />
      <EvidenceList rows={dataset.cases ?? []} title="Original observations" />
    </details>)}
  </div>
}

function Report({ value, route }: { value: RepositoryReport; route: string }) {
  const artifactPath = (id: string) => `${route}/artifacts/${idRoute(id)}`
  return <section className="panel">
    <div className="panel-header"><div><h2>Migration report</h2><p>File outcomes and behavioral verification evidence.</p></div></div>
    <div className="panel-body evidence-stack">
      <div className="inline wrap"><strong>Migration</strong> <Status value={value.status} /><strong>Verification</strong> <Status value={value.verification.status} /></div>
      {value.termination_reason && <p>{value.termination_reason}</p>}
      <div className="stat-grid four"><Stat title="Files changed" value={value.modified_files.length} /><Stat title="Comparisons" value={value.verification.comparisons} />
        <Stat title="Regressions" value={value.verification.regressions} /><Stat title="Repair attempts" value={value.repository_repair_attempts} /></div>
      <div className="inline wrap subtle"><span>{value.llm_requests} model requests</span><span>{duration(value.duration_s)} migration duration</span></div>
      {!!value.verification.issues.length && <details className="details" open><summary>Verification issues</summary><ul>{value.verification.issues.map((item) => <li key={item}>{item}</li>)}</ul></details>}
      {value.verification.tests && <details className="details"><summary>Repository unit tests</summary><pre>{JSON.stringify(value.verification.tests, null, 2)}</pre></details>}
      <details className="details"><summary>File outcomes <span>{value.files.length}</span></summary>
        {value.files.map((file) => <details key={file.path} className="detail-row"><summary><code>{file.path}</code><Status value={file.status} /></summary>
          <p>{file.detail}</p><div className="inline wrap">Syntax <Status value={file.syntax_valid === true ? 'passed' : file.syntax_valid === false ? 'failed' : null} /> File verification <Status value={file.file_verification} /></div>
          {!!file.syntax_errors?.length && <p>{file.syntax_errors.join(' · ')}</p>}
          <details className="details"><summary>Resolved findings</summary><FindingList findings={file.resolved_findings ?? []} /></details>
          <details className="details"><summary>Remaining findings</summary><FindingList findings={file.remaining_findings ?? []} /></details>
        </details>)}
      </details>
      <EvidenceList title="Regression counterexamples" rows={value.verification.counterexamples} />
      <EvidenceList title="Automatic repair history" rows={value.repair_history} />
      {Object.entries(value.verification.entrypoints ?? {}).map(([path, evidence]) =>
        <details className="details" key={path}><summary><code>{path}</code> <Status value={evidence.status} /></summary><ComparisonEvidence comparison={evidence} /></details>)}
      {!!value.limitations.length && <details className="details"><summary>Verification limitations</summary><ul>{value.limitations.map((item) => <li key={item}>{item}</li>)}</ul></details>}
      <h3>Artifacts</h3>
      <div className="inline wrap">{Object.entries(value.artifacts).map(([kind, id]) => <ArtifactDownload key={kind} path={artifactPath(id)} kind={kind} />)}</div>
      {value.artifacts.patch && <Patch path={artifactPath(value.artifacts.patch)} />}
      {value.artifacts.characterization && <OriginalObservations path={artifactPath(value.artifacts.characterization)} />}
    </div>
  </section>
}

export function JobDetails({ jobId }: { jobId: string }) {
  const route = `/jobs/${idRoute(jobId)}`
  const client = useQueryClient()
  const [events, setEvents] = useState<EventRow[]>([])
  const [connected, setConnected] = useState(false)
  const [cancelError, setCancelError] = useState('')
  const job = useQuery({ queryKey: ['job', jobId], queryFn: ({ signal }) => api<Job>(route, { signal }),
    refetchInterval: (query) => {
      const missing = query.state.error instanceof ApiError && query.state.error.status === 404
      return missing || terminal(query.state.data?.status) ? false : 2500
    } })
  const report = useQuery({ queryKey: ['report', jobId], queryFn: ({ signal }) => api<RepositoryReport>(route + '/report', { signal }),
    enabled: job.data?.status === 'completed' })
  const cancel = useMutation({
    mutationFn: () => post<Job>(route + '/cancel', {}),
    onSuccess: (data) => { client.setQueryData(['job', jobId], data); void client.invalidateQueries({ queryKey: ['jobs'] }) },
    onMutate: () => setCancelError(''),
    onError: (error) => setCancelError(message(error)),
  })

  const knownJob = !!job.data
  useEffect(() => {
    if (!knownJob || typeof EventSource === 'undefined') return
    const stream = new EventSource(apiUrl(route + '/events'))
    stream.onopen = () => setConnected(true)
    stream.onerror = () => setConnected(false)
    stream.addEventListener('reset', () => {
      setEvents([])
      void client.invalidateQueries({ queryKey: ['job', jobId] })
    })
    stream.addEventListener('progress', (event: MessageEvent<string>) => {
      try {
        const data = JSON.parse(event.data) as JobEvent
        if (!data.stage) return
        setEvents((rows) => retainEvent(rows, event.lastEventId, data))
        void client.invalidateQueries({ queryKey: ['job', jobId] })
        if (terminal(data.state)) {
          stream.close()
          setConnected(false)
          void client.invalidateQueries({ queryKey: ['jobs'] })
          void client.invalidateQueries({ queryKey: ['metrics'] })
        }
      } catch { /* Polling remains available for malformed or interrupted events. */ }
    })
    return () => stream.close()
  }, [client, jobId, knownJob, route])

  const data = job.data
  const [now, setNow] = useState(() => Date.now() / 1000)
  const active = !!data && !terminal(data.status)
  useEffect(() => {
    if (!active) return
    const timer = window.setInterval(() => setNow(Date.now() / 1000), 1000)
    return () => window.clearInterval(timer)
  }, [active])

  const latest = events.at(-1)
  const latestFile = [...events].reverse().find((event) => event.path)?.path
  const latestBatch = [...events].reverse().find((event) => event.batch !== undefined)?.batch
  return <>
    <a className="back-link" href="#jobs"><ArrowLeft size={16} /> Job history</a>
    <PageTitle title="Migration job" description={jobId} actions={data && (data.status === 'queued' || data.status === 'running')
      ? <button className="button danger" disabled={cancel.isPending} onClick={() => cancel.mutate()}><Square size={15} />{cancel.isPending ? 'Requesting…' : 'Cancel job'}</button> : undefined} />
    {cancelError && <ErrorNotice>{cancelError}</ErrorNotice>}
    {job.isPending && <Loading>Loading job…</Loading>}
    {job.isError && <div className="evidence-stack"><ErrorNotice>{message(job.error)}</ErrorNotice>
      <button className="button justify-self-start" onClick={() => void job.refetch()}><RefreshCw size={16} /> Retry status</button></div>}
    {data && <>
      {data.error && <ErrorNotice>{data.error}</ErrorNotice>}
      <section className="panel">
        <div className="panel-header"><div><h2>Job status</h2><p>Provider {data.provider}</p></div>
          {active && <div className={`connection ${connected ? 'online' : ''}`} role="status"><Radio size={16} />{connected ? 'Live updates' : 'Polling'}</div>}</div>
        <div className="panel-body">
          <div className="job-status-grid">
            <div><span>Execution</span><Status value={data.status} /></div><div><span>Migration</span><Status value={data.migration_status} /></div>
            <div><span>Verification</span><Status value={data.verification_status} /></div>
            <div><span>Since submission</span><strong className="inline"><Clock3 size={16} /> {duration(Math.max(0, (data.finished_at ?? now) - data.created_at))}</strong></div>
          </div>
        </div>
      </section>
      <section className="panel">
        <div className="panel-header"><div><h2>Progress</h2><p>{label(latest?.stage ?? data.stage)}{latestBatch !== undefined ? ` · Batch ${latestBatch}` : ''}</p>{latestFile && <code className="break-word">{latestFile}</code>}</div></div>
        {events.length ? <ol className="event-list">{[...events].reverse().map((event) => <li key={event.id}><i /><div>
          <strong>{label(event.stage)}</strong>{event.attempt && <span className="muted"> · Attempt {event.attempt}</span>}{event.mismatches !== undefined && <span className="muted"> · {event.mismatches} mismatches</span>}
          {event.path && <code>{event.path}</code>}</div><time>{new Date(event.at * 1000).toLocaleTimeString()}</time></li>)}</ol>
          : <Empty title="No progress events yet">The current stage is available above.</Empty>}
      </section>
      {data.status === 'completed' && (report.isPending ? <Loading>Loading migration report…</Loading> : report.isError
        ? <ErrorNotice>{message(report.error)}</ErrorNotice> : <Report value={report.data} route={route} />)}
    </>}
  </>
}
