import { lazy, Suspense, useRef, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Archive, ArrowRight, ChevronRight, FileCode2, Folder, Network, UploadCloud } from 'lucide-react'
import { api, type Job, message, type Plan, post, type Repository } from './api'
import { Empty, ErrorNotice, FindingList, Loading, PageTitle, Stat, Status } from './components'
import { readZip } from './uploads'

const DependencyGraph = lazy(() => import('./DependencyGraph').then((module) => ({ default: module.DependencyGraph })))

type TreeEntry = { folders: Map<string, TreeEntry>; files: { name: string; path: string }[] }

function FileTree({ repository, selected, onSelect }: { repository: Repository; selected: string | null; onSelect: (path: string) => void }) {
  const root: TreeEntry = { folders: new Map(), files: [] }
  for (const file of repository.files) {
    const parts = file.path.split('/')
    const name = parts.pop() ?? file.path
    let node = root
    for (const part of parts) {
      if (!node.folders.has(part)) node.folders.set(part, { folders: new Map(), files: [] })
      node = node.folders.get(part)!
    }
    node.files.push({ name, path: file.path })
  }
  function render(node: TreeEntry) {
    return <ul className="file-tree">{Array.from(node.folders, ([name, folder]) =>
      <li key={name}><details open><summary><ChevronRight size={14} /><Folder size={15} /><span>{name}</span></summary>{render(folder)}</details></li>)}
      {node.files.map(({ name, path }) => <li key={path}><button type="button" aria-pressed={selected === path} onClick={() => onSelect(path)}><FileCode2 size={15} /> <span>{name}</span></button></li>)}</ul>
  }
  return render(root)
}

const defaultOptions = { auto_repair: true, use_rag: false, max_execution_s: 120, max_files: 12, max_repository_repairs: 1, max_llm_requests: 24 }

export function RepositoryPage() {
  const input = useRef<HTMLInputElement>(null)
  const keyRef = useRef<{ fingerprint: string; key: string } | null>(null)
  const [archive, setArchive] = useState<File>()
  const [dragging, setDragging] = useState(false)
  const [analysis, setAnalysis] = useState<Repository>()
  const [plan, setPlan] = useState<Plan>()
  const [selected, setSelected] = useState<string | null>(null)
  const [error, setError] = useState('')
  const [options, setOptions] = useState(defaultOptions)
  const [view, setView] = useState<'graph' | 'plan'>('graph')
  const client = useQueryClient()

  const analyze = useMutation({
    mutationFn: async () => {
      const repo = analysis ?? await api<Repository>('/repositories/analyze/zip', {
        method: 'POST', headers: { 'Content-Type': 'application/zip' }, body: archive,
      })
      setAnalysis(repo)
      setSelected(repo.files[0]?.path ?? null)
      return post<Plan>('/repositories/plan', { repository_id: repo.repository_id })
    },
    onSuccess: setPlan,
    onError: (failure) => setError(message(failure)),
    onMutate: () => setError(''),
  })

  const queue = useMutation({
    mutationFn: async () => {
      if (!plan) throw new Error('Review a migration plan before submitting a job.')
      const body = { repository_id: plan.repository_id, plan_id: plan.plan_id, source_sha256: plan.source_sha256, options }
      const fingerprint = JSON.stringify(body)
      if (keyRef.current?.fingerprint !== fingerprint) keyRef.current = { fingerprint, key: crypto.randomUUID() }
      return post<Job>('/jobs', body, { 'Idempotency-Key': keyRef.current.key })
    },
    onSuccess: (job) => {
      void client.invalidateQueries({ queryKey: ['jobs'] })
      window.location.hash = `jobs/${job.job_id}`
    },
    onMutate: () => setError(''),
    onError: (failure) => setError(message(failure)),
  })

  async function selectZip(file?: File) {
    if (!file || analyze.isPending || queue.isPending) return
    try {
      const validated = await readZip(file)
      setArchive(validated)
      setAnalysis(undefined)
      setPlan(undefined)
      setSelected(null)
      keyRef.current = null
      setError('')
    } catch (failure) { setError(message(failure)) }
  }

  const file = analysis?.files.find((item) => item.path === selected)
  const busy = analyze.isPending || queue.isPending

  return <>
    <PageTitle title="Repository migration" description="Upload a ZIP, inspect its dependencies, and queue a migration from the generated plan." />
    {error && <ErrorNotice>{error}</ErrorNotice>}
    <section className="panel">
      <div className="panel-header"><div><h2>Repository archive</h2><p>Upload a ZIP of your legacy Python or JavaScript repository.</p></div></div>
      <div className="panel-body">
        <div className={`upload-zone ${dragging ? 'dragging' : ''}`}
          onDragOver={(event) => { event.preventDefault(); setDragging(true) }}
          onDragLeave={(event) => { if (!event.currentTarget.contains(event.relatedTarget as Node)) setDragging(false) }}
          onDrop={(event) => { event.preventDefault(); setDragging(false); void selectZip(event.dataTransfer.files[0]) }}>
          <div className="empty-icon">{archive ? <Archive size={24} /> : <UploadCloud size={24} />}</div>
          <strong>{archive?.name ?? 'Drop your repository ZIP here'}</strong>
          <p>{archive ? `${(archive.size / 1000).toFixed(1)} KB selected` : 'ZIP archives up to 1 MB'}</p>
          <button className="button small" disabled={busy} onClick={() => input.current?.click()}>{archive ? 'Change archive' : 'Choose ZIP'}</button>
          <input ref={input} className="visually-hidden" aria-label="Repository ZIP" type="file" accept=".zip,application/zip" tabIndex={-1}
            onChange={(event) => { void selectZip(event.currentTarget.files?.[0]); event.currentTarget.value = '' }} />
        </div>
        <div className="inline wrap spaced">{analyze.isPending && <Loading>Analyzing archive and planning…</Loading>}
          <button className="button primary" disabled={!archive || busy || !!plan} onClick={() => analyze.mutate()}>Analyze repository <ArrowRight size={16} /></button>
        </div>
      </div>
    </section>

    {analysis && <>
      <div className="stat-grid four"><Stat title="Files found" value={analysis.total_files} /><Stat title="Supported sources" value={analysis.supported_source_files} />
        <Stat title="Files to migrate" value={analysis.files_requiring_migration.length} /><Stat title="Excluded paths" value={analysis.excluded.length} /></div>
      {!!analysis.excluded.length && <details className="panel details"><summary>Excluded paths</summary><ul>{analysis.excluded.map((item) => <li key={item.path}><code>{item.path}</code> · {item.reason}</li>)}</ul></details>}
      <div className="repo-grid">
        <section className="panel"><div className="panel-header"><div><h2>Repository files</h2><p>Select a file to review its findings.</p></div></div><div className="tree-scroll"><FileTree repository={analysis} selected={selected} onSelect={setSelected} /></div>
          {file && <div className="panel-body inset-divider"><div className="inline wrap"><strong className="break-word">{file.path}</strong><Status value={file.kind} /></div>
            {file.semantic_review.map((item) => <p className="muted" key={item}>{item}</p>)}<FindingList findings={file.findings} /></div>}
        </section>
        <section className="panel">
          <div className="panel-header"><div><h2>Dependency analysis</h2><p>Review migration order before you start.</p></div></div>
          {plan ? <>
            <div className="tabs" aria-label="Repository plan views"><button aria-pressed={view === 'graph'} onClick={() => setView('graph')}><Network size={16} /> Dependency graph</button><button aria-pressed={view === 'plan'} onClick={() => setView('plan')}>Migration plan</button></div>
            {view === 'graph' && <Suspense fallback={<Loading>Loading dependencies…</Loading>}><DependencyGraph plan={plan} selected={selected} onSelect={setSelected} /></Suspense>}
            {view === 'plan' && <div className="panel-body evidence-stack">
              <ol className="batch-list">{plan.batches.map((batch) => <li key={batch.id}><div className="inline wrap"><strong>Batch {batch.id}</strong>{batch.cyclic && <span className="status attention"><i /> Circular</span>}</div>
                <div className="mono break-word">{batch.files.join(', ')}</div><small className="muted">{batch.depends_on.length ? `After batch ${batch.depends_on.join(', ')}` : 'No prior batch'} · {batch.migrate.length} to migrate</small></li>)}</ol>
              {!plan.batches.length && <Empty title="No migration batches" />}
              <details className="details"><summary>Affected files <span>{plan.affected_files.length}</span></summary><ul>{plan.affected_files.map((path) => <li key={path}><code>{path}</code></li>)}</ul></details>
              {!!plan.required_verification.length && <details className="details"><summary>Required verification</summary><ul>{plan.required_verification.map((item) => <li key={item}>{item}</li>)}</ul></details>}
            </div>}
            {!!plan.cycles.length && <div className="panel-body inset-divider"><strong>Circular dependencies</strong><ul className="compact-list">{plan.cycles.map((cycle) => <li key={cycle.join('|')}><code>{cycle.join(' → ')}</code></li>)}</ul></div>}
            {!!plan.warnings.length && <details className="details"><summary>Plan warnings <span>{plan.warnings.length}</span></summary><ul>{plan.warnings.map((warning) => <li key={warning}>{warning}</li>)}</ul></details>}
          </> : <Empty title="Plan unavailable">Retry repository analysis to build the migration plan.</Empty>}
        </section>
      </div>
    </>}

    {plan && <section className="panel">
      <div className="panel-header"><div><h2>Migration settings</h2><p>Repository jobs run with required verification.</p></div></div>
      <form onSubmit={(event) => { event.preventDefault(); queue.mutate() }}>
        <fieldset className="panel-body option-grid" disabled={busy}>
          <label className="check"><input type="checkbox" checked={options.auto_repair} onChange={(event) => setOptions({ ...options, auto_repair: event.target.checked })}/> Automatic repair</label>
          <label className="check"><input type="checkbox" checked={options.use_rag} onChange={(event) => setOptions({ ...options, use_rag: event.target.checked })}/> Index repository context</label>
          <label className="field">Execution budget (seconds)<input type="number" value={options.max_execution_s} min={2} max={300} required onChange={(event) => setOptions({ ...options, max_execution_s: event.target.valueAsNumber })} /></label>
          <label className="field">Maximum files<input type="number" value={options.max_files} min={1} max={40} required onChange={(event) => setOptions({ ...options, max_files: event.target.valueAsNumber })} /></label>
          <label className="field">Maximum model requests<input type="number" value={options.max_llm_requests} min={1} max={80} required onChange={(event) => setOptions({ ...options, max_llm_requests: event.target.valueAsNumber })} /></label>
          <label className="field">Repository repair attempts<input type="number" value={options.max_repository_repairs} min={0} max={3} required onChange={(event) => setOptions({ ...options, max_repository_repairs: event.target.valueAsNumber })} /></label>
        </fieldset>
        <div className="panel-actions"><span className="muted">{plan.migration_files.length} files in the migration plan</span><button className="button primary" disabled={busy} type="submit">{queue.isPending ? 'Submitting…' : 'Queue migration'} <ArrowRight size={16} /></button></div>
      </form>
    </section>}
  </>
}
