import { useQuery } from '@tanstack/react-query'
import { lazy, Suspense } from 'react'
import { ArrowDownRight, ArrowRight, Blocks, ChartNoAxesCombined, CodeXml, GitCommitHorizontal, ShieldCheck } from 'lucide-react'
import { api, type Job, type Metrics, message } from './api'
import { Empty, ErrorNotice, Loading, PageTitle, Stat } from './components'
import { JobsTable } from './Jobs'
import { BenchmarkResults } from './BenchmarkResults'

const number = (value: unknown) => typeof value === 'number' && Number.isFinite(value) ? value : null
const value = (item: unknown) => number(item)?.toLocaleString() ?? '—'
const percent = (item: unknown) => typeof item === 'number' && Number.isFinite(item) ? `${(item * 100).toFixed(1)}%` : '—'
const seconds = (item: unknown) => typeof item === 'number' && Number.isFinite(item) ? `${item.toFixed(2)} s` : '—'
const record = (item: unknown) => typeof item === 'object' && item !== null ? item as Record<string, unknown> : {}

export function useMetrics() {
  return useQuery({ queryKey: ['metrics'], queryFn: ({ signal }) => api<Metrics>('/metrics', { signal }), refetchInterval: 15_000 })
}

const OutcomeChart = lazy(() => import('./OutcomeChart'))

export function Dashboard() {
  const metrics = useMetrics()
  const jobs = useQuery({ queryKey: ['jobs', 'recent'], queryFn: ({ signal }) => api<Job[]>('/jobs?limit=5', { signal }), refetchInterval: 10_000 })
  const data = metrics.data
  return <>
    <PageTitle title="Migration dashboard" description="Track legacy code migrations and the evidence behind their results." />
    <section className="dashboard-hero">
      <div className="hero-content">
        <div className="hero-label"><span className="signal" /><span>LOCAL WORKSPACE</span></div>
        <h2>Analyze and migrate legacy code.</h2>
        <p>Analyze a source file or migrate a repository, then review what changed and how it was verified.</p>
        <div className="inline wrap">
          <a className="button primary" href="#workbench"><CodeXml size={17} /> Open workbench <ArrowRight size={16} /></a>
          <a className="button hero-button" href="#repositories"><Blocks size={16} /> Migrate repository</a>
        </div>
      </div>
      <div className="hero-diagram" aria-hidden="true">
        <div className="diagram-window"><div className="window-chrome"><i /><i /><i /></div>
          <div className="diagram-code"><span className="diagram-dot" /><span className="diagram-line wide" /><span className="diagram-dot" /><span className="diagram-line mid" /><span className="diagram-dot" /><span className="diagram-line short" /></div>
        </div>
        <div className="diagram-connector"><ArrowDownRight size={26} strokeWidth={1.6} /></div>
        <div className="diagram-check"><ShieldCheck size={33} strokeWidth={1.45} /></div>
      </div>
    </section>
    {metrics.isError && <ErrorNotice>{message(metrics.error)}</ErrorNotice>}
    <div className="stat-grid four dashboard-stats"><Stat title="Single-file migrations" value={value(data?.total_migrations)} />
      <Stat title="Repository runs" value={value(data?.repository?.attempts)} />
      <Stat title="Single-file findings resolved" value={value(data?.findings_fixed)} />
      <Stat title="Unit test pass rate" value={percent(data?.verification_pass_rate)} /></div>
    <div className="dashboard-grid">
      <section className="panel"><div className="panel-header"><div><h2>Recent migrations</h2><p>Latest repository jobs.</p></div><a href="#jobs" className="text-button inline">View history <ArrowRight size={15} /></a></div>
        {jobs.isPending ? <Loading>Loading recent jobs…</Loading> : jobs.isError ? <ErrorNotice>{message(jobs.error)}</ErrorNotice> : <JobsTable jobs={jobs.data} />}
      </section>
      <section className="panel"><div className="panel-header"><div><h2>Supported languages</h2><p>Single files and repositories.</p></div></div>
        <div className="language-list"><a href="#workbench/python"><span className="language-icon python-icon"><CodeXml size={20} /></span><span><strong>Python</strong><small>Python 2 to Python 3</small></span><ArrowRight size={16} /></a>
          <a href="#workbench/javascript"><span className="language-icon js-icon"><GitCommitHorizontal size={20} /></span><span><strong>JavaScript</strong><small>Legacy JavaScript patterns</small></span><ArrowRight size={16} /></a></div>
      </section>
    </div>
    {data && <section className="panel"><div className="panel-header"><div><h2>Repository verification</h2><p>Outcomes recorded by the backend.</p></div><a className="text-button inline" href="#metrics">View metrics <ArrowRight size={15} /></a></div><Suspense fallback={<Loading>Loading chart…</Loading>}><OutcomeChart metrics={data} /></Suspense></section>}
  </>
}

export function MetricsPage() {
  const query = useMetrics()
  const data = query.data
  const differential = record(data?.differential?.migration)
  const standalone = record(data?.differential?.standalone)
  const byLanguage = Object.entries(record(data?.by_language))
  return <>
    <PageTitle title="Migration metrics" description="Review measured outcomes, verification results, and model usage."
      actions={<button className="button" disabled={query.isFetching} onClick={() => void query.refetch()}><ChartNoAxesCombined size={17} /> Refresh metrics</button>} />
    {query.isPending && <Loading>Loading metrics…</Loading>}
    {query.isError && <ErrorNotice>{message(query.error)}</ErrorNotice>}
    {data && <>
      <section className="panel"><div className="panel-header"><h2>Single-file migrations</h2></div>
        <div className="panel-body stat-grid four"><Stat title="Migrations" value={value(data.total_migrations)} /><Stat title="Findings resolved" value={value(data.findings_fixed)} /><Stat title="Unit test pass rate" value={percent(data.verification_pass_rate)} /><Stat title="Issue resolution rate" value={percent(data.issue_resolution_rate)} />
          <Stat title="Behavioral match rate" value={percent(differential.match_rate)} /><Stat title="Differential repair success" value={percent(differential.repair_success_rate)} /><Stat title="Average duration" value={seconds(data.average_migration_duration_s)} /><Stat title="Model requests" value={value(data.llm_request_count)} /></div>
      </section>
      <div className="dashboard-grid equal">
        <section className="panel"><div className="panel-header"><h2>Repository outcomes</h2></div><Suspense fallback={<Loading>Loading chart…</Loading>}><OutcomeChart metrics={data} /></Suspense></section>
        <section className="panel"><div className="panel-header"><h2>Repository activity</h2></div><div className="panel-body stat-grid two"><Stat title="Runs" value={value(data.repository?.attempts)} />
          <Stat title="Files migrated" value={value(data.repository?.changed_files)} /><Stat title="Repair success rate" value={percent(data.repository?.repair_success_rate)} /><Stat title="Model requests" value={value(data.repository?.llm_requests)} />
          <Stat title="Total migration duration" value={seconds(data.repository?.duration_s)} /><Stat title="Standalone behavioral match" value={percent(standalone.match_rate)} /></div></section>
      </div>
      <section className="panel"><div className="panel-header"><div><h2>Performance by language</h2><p>Single-file migration statistics.</p></div></div>
        {byLanguage.length ? <div className="table-wrap"><table className="data-table"><thead><tr><th>Language</th><th>Migrations</th><th>Resolved</th><th>Unit test pass rate</th><th>Avg. duration</th><th>Model requests</th></tr></thead>
          <tbody>{byLanguage.map(([language, raw]) => { const row = record(raw); return <tr key={language}><td>{language === 'python' ? 'Python' : language === 'javascript' ? 'JavaScript' : language}</td><td>{value(row.total_migrations)}</td><td>{value(row.findings_fixed)}</td><td>{percent(row.verification_pass_rate)}</td><td>{seconds(row.average_migration_duration_s)}</td><td>{value(row.llm_request_count)}</td></tr> })}</tbody></table></div>
          : <Empty title="No per-language data yet">Run a single-file migration to populate these metrics.</Empty>}</section>
    </>}
    <BenchmarkResults />
  </>
}
