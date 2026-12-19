import { lazy, Suspense, useRef, useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { ArrowRight, Braces, Clipboard, FlaskConical, FolderOpen, GitCompareArrows, ListChecks, ScanLine, Sparkles } from 'lucide-react'
import { type Analysis, type Characterization, type Comparison, type Finding, type Language, type Migration, message, post } from './api'
import { Download, Empty, ErrorNotice, EvidenceList, FindingList, Loading, PageTitle, Stat, Status, downloadText } from './components'
import { validateSource } from './uploads'

const Editor = lazy(() => import('./Editor').then((module) => ({ default: module.Editor })))
const CodeDiff = lazy(() => import('./Editor').then((module) => ({ default: module.CodeDiff })))
type Action = 'analyze' | 'migrate' | 'characterize' | 'compare'
type Tab = 'findings' | 'migration' | 'behavior'

const samples = {
  python: '# Python 2 example\n\ndef print_receipts(customers):\n    for name, total in customers.iteritems():\n        print "%s: $%.2f" % (name, total)\n\norders = {"Ada": 34.50, "Grace": 21.00}\nprint_receipts(orders)\n',
  javascript: '// Legacy JavaScript example\n\nvar prices = [12, 18, 24];\n\nfunction total(values) {\n  var sum = 0;\n  for (var i = 0; i < values.length; i++) {\n    sum = sum + values[i];\n  }\n  return sum;\n}\n',
}

const actions: Record<Action, { name: string; running: string }> = {
  analyze: { name: 'Analyze', running: 'Analyzing source…' },
  migrate: { name: 'Run migration', running: 'Migrating source…' },
  characterize: { name: 'Capture observations', running: 'Capturing behavior…' },
  compare: { name: 'Compare behavior', running: 'Comparing behavior…' },
}

export function ComparisonEvidence({ comparison }: { comparison: Comparison }) {
  return <div className="evidence-stack">
    <div className="inline wrap"><strong>Differential verification</strong><Status value={comparison.status} /></div>
    <div className="stat-grid three"><Stat title="Matched" value={comparison.matched_cases} /><Stat title="Mismatched" value={comparison.mismatched_cases} /><Stat title="Skipped" value={comparison.skipped_cases} /></div>
    {comparison.holdout && <div className="inline wrap"><span>Held-out cases</span><Status value={comparison.holdout.status} /><span className="muted">{comparison.holdout.matched} of {comparison.holdout.planned} matched</span></div>}
    {Boolean(comparison.unsupported_cases) && <p>{comparison.unsupported_cases} unsupported cases</p>}
    <EvidenceList rows={comparison.counterexamples ?? []} title="Counterexamples" />
    <EvidenceList rows={comparison.cases ?? []} title="Expected vs. actual observations" />
    {!!comparison.limitations?.length && <details className="details"><summary>Verification limitations</summary><ul>{comparison.limitations.map((item) => <li key={item}>{item}</li>)}</ul></details>}
  </div>
}

function FindingsSection({ title, findings }: { title: string; findings: Finding[] }) {
  return <details className="details"><summary>{title} <span>{findings.length}</span></summary><FindingList findings={findings} /></details>
}

export function Workbench({ initialLanguage = 'python' }: { initialLanguage?: Language }) {
  const [language, setLanguage] = useState(initialLanguage)
  const [source, setSource] = useState(samples[initialLanguage])
  const [filename, setFilename] = useState(initialLanguage === 'python' ? 'receipts.py' : 'prices.js')
  const [tests, setTests] = useState('')
  const [candidate, setCandidate] = useState('')
  const [requireBehavior, setRequireBehavior] = useState(false)
  const [repair, setRepair] = useState(true)
  const [caseLimit, setCaseLimit] = useState(12)
  const [sandboxSeconds, setSandboxSeconds] = useState(90)
  const [repoId, setRepoId] = useState('')
  const [tab, setTab] = useState<Tab>('findings')
  const [findings, setFindings] = useState<Analysis>()
  const [migration, setMigration] = useState<Migration>()
  const [observations, setObservations] = useState<Characterization>()
  const [comparison, setComparison] = useState<Comparison>()
  const [error, setError] = useState('')
  const [copied, setCopied] = useState(false)
  const sourceFile = useRef<HTMLInputElement>(null)

  const operation = useMutation({
    mutationFn: async (action: Action) => {
      if (!source.trim() || [...source].length > 50_000) throw new Error('Enter 1–50,000 source characters.')
      const input = { code: source, language }
      const dataset = observations?.dataset_id ? { characterization_id: observations.dataset_id } : {}
      const behavior = { ...dataset, max_cases: caseLimit, max_sandbox_s: sandboxSeconds }
      switch (action) {
        case 'analyze':
          setFindings(await post<Analysis>('/analyze', input))
          setTab('findings')
          break
        case 'migrate': {
          const result = await post<Migration>('/migrate', { ...input,
            ...(tests.trim() ? { tests } : {}), ...(repoId.trim() ? { repo_id: repoId.trim() } : {}),
            ...(requireBehavior ? { differential_verification: { ...behavior, auto_repair: repair } } : {}),
          })
          setMigration(result)
          setCandidate(result.final_code)
          if (result.characterization) setObservations(result.characterization)
          setComparison(result.differential ?? undefined)
          setTab('migration')
          break
        }
        case 'characterize':
          setObservations(await post<Characterization>('/characterize', { ...input, max_total_cases: caseLimit, max_duration_s: Math.min(sandboxSeconds, 120) }))
          setTab('behavior')
          break
        case 'compare':
          if (!candidate.trim()) throw new Error('Paste or generate a candidate before comparing behavior.')
          if ([...candidate].length > 50_000) throw new Error('Candidate code is limited to 50,000 characters.')
          setComparison(await post<Comparison>('/verify/differential', { language, original_code: source,
            migrated_code: candidate, ...behavior, auto_repair: false }))
          setTab('behavior')
      }
    },
    onMutate: () => { setError(''); setCopied(false) },
    onError: (failure) => setError(message(failure)),
  })

  function changeSource(value: string) {
    setSource(value)
    setFindings(undefined)
    setMigration(undefined)
    setObservations(undefined)
    setComparison(undefined)
    setCandidate('')
    setCopied(false)
    setError('')
  }

  function changeLanguage(next: Language) {
    if (next === language) return
    changeSource(source === samples[language] ? samples[next] : source)
    setFilename(next === 'python' ? 'source.py' : 'source.js')
    setLanguage(next)
  }

  async function upload(file?: File) {
    if (!file) return
    try {
      const loaded = await validateSource(file)
      changeSource(loaded.source)
      setLanguage(loaded.language)
      setFilename(file.name)
    } catch (failure) { setError(message(failure)) }
  }

  async function copy() {
    if (!migration) return
    try {
      await navigator.clipboard.writeText(migration.final_code)
      setCopied(true)
    } catch { setError('Clipboard access is unavailable. Use Download instead.') }
  }

  const busy = operation.isPending
  const outputName = `migrated.${language === 'python' ? 'py' : 'js'}`
  return <>
    <PageTitle title="Migration workbench" description="Analyze, modernize, and verify a single legacy source file." />
    {error && <ErrorNotice>{error}</ErrorNotice>}
    <div className="workbench-grid">
      <section className="panel editor-panel">
        <div className="panel-header"><div><h2>Source code</h2><p>Paste code or upload a source file.</p></div>
          <button className="button small" disabled={busy} onClick={() => sourceFile.current?.click()}><FolderOpen size={16} /> Upload</button>
          <input type="file" accept=".py,.js,.mjs,.cjs" ref={sourceFile} id="source-file" className="visually-hidden" tabIndex={-1} aria-label="Upload source file"
            onChange={(event) => { void upload(event.currentTarget.files?.[0]); event.currentTarget.value = '' }} />
        </div>
        <div className="editor-toolbar"><span className="file-label"><Braces size={15} /> {filename}</span>
          <select aria-label="Language" value={language} disabled={busy} onChange={(event) => changeLanguage(event.target.value as Language)}>
            <option value="python">Python</option><option value="javascript">JavaScript</option>
          </select>
        </div>
        <Suspense fallback={<Loading>Loading editor…</Loading>}><Editor value={source} onChange={changeSource} language={language} name="Legacy source code" readOnly={busy} /></Suspense>
        <div className="editor-footer"><button className="text-button" disabled={busy} onClick={() => changeSource(samples[language])}>Load example</button><span className="mono muted">{source.split('\n').length} lines</span></div>
        <div className="workbench-options">
          <details className="details"><summary>Tests and verification</summary>
            <div className="option-body">
              <label className="field">Optional unit tests<textarea value={tests} maxLength={100_000} onChange={(event) => setTests(event.target.value)} disabled={busy} rows={4} placeholder={language === 'python' ? 'from solution import …' : "const solution = require('./solution')"} /></label>
              <label className="check"><input type="checkbox" checked={requireBehavior} disabled={busy} onChange={(event) => setRequireBehavior(event.target.checked)} /> Require behavioral verification</label>
              {requireBehavior && <label className="check"><input type="checkbox" checked={repair} disabled={busy} onChange={(event) => setRepair(event.target.checked)} /> Allow automatic repair</label>}
              <div className="option-grid">
                <label className="field">Maximum behavioral cases<select value={caseLimit} disabled={busy} onChange={(event) => setCaseLimit(Number(event.target.value))}>
                  {[12, 24, 48].map((amount) => <option key={amount}>{amount}</option>)}
                </select></label>
                <label className="field">Verification budget<select value={sandboxSeconds} disabled={busy} onChange={(event) => setSandboxSeconds(Number(event.target.value))}>
                  {[90, 120, 180].map((amount) => <option key={amount} value={amount}>{amount} seconds</option>)}
                </select></label>
              </div>
              <label className="field">Repository context ID<input value={repoId} maxLength={128} placeholder="Optional indexed repository ID" disabled={busy} onChange={(event) => setRepoId(event.target.value)} /></label>
            </div>
          </details>
        </div>
        <div className="panel-actions"><button className="button" disabled={busy} onClick={() => operation.mutate('analyze')}><ScanLine size={16} /> Analyze</button>
          <button className="button primary" disabled={busy} onClick={() => operation.mutate('migrate')}><Sparkles size={16} /> Run migration <ArrowRight size={16} /></button></div>
      </section>

      <section className="panel results-panel">
        <div className="panel-header"><div><h2>Results</h2><p>Findings, candidate code, and verification evidence.</p></div></div>
        <div className="tabs" aria-label="Result sections">
          <button aria-pressed={tab === 'findings'} onClick={() => setTab('findings')}><ListChecks size={16} /> Findings{findings && <span className="tab-count">{findings.finding_count}</span>}</button>
          <button aria-pressed={tab === 'migration'} onClick={() => setTab('migration')}><GitCompareArrows size={16} /> Migration</button>
          <button aria-pressed={tab === 'behavior'} onClick={() => setTab('behavior')}><FlaskConical size={16} /> Behavior</button>
        </div>
        <div className="result-body">
          {busy && <Loading>{operation.variables && actions[operation.variables].running}</Loading>}
          {tab === 'findings' && (findings ? <FindingList findings={findings.findings} />
            : <Empty title="Ready for analysis" icon={<ScanLine size={24} />}>Analyze the source to see legacy patterns, severity, and line numbers.</Empty>)}
          {tab === 'migration' && (migration ? <div className="evidence-stack">
            <div className="inline wrap"><strong>Migration</strong><Status value={migration.migration_status} /><strong>Unit tests</strong><Status value={migration.verification.status} />
              {migration.differential && <><strong>Differential</strong><Status value={migration.differential.status} /></>}</div>
            <p>{migration.failure_reason || migration.explanation}</p>
            <div className="stat-grid three"><Stat title="Findings resolved" value={migration.findings_fixed} /><Stat title="Findings remaining" value={migration.findings_after ?? '—'} /><Stat title="Syntax" value={migration.syntax_valid === null ? 'Unknown' : migration.syntax_valid ? 'Valid' : 'Invalid'} /></div>
            {migration.reviewer_verdict && <div className="inline">Reviewer <Status value={migration.reviewer_verdict} /></div>}
            {migration.verification.tests_run !== null && <p>Tests run {migration.verification.tests_run} · failed {migration.verification.tests_failed ?? '—'}</p>}
            {migration.verification.output && <details className="details"><summary>Unit test output</summary><pre>{migration.verification.output}</pre></details>}
            {!!migration.syntax_errors?.length && <ErrorNotice>{migration.syntax_errors.join(' · ')}</ErrorNotice>}
            <FindingsSection title="Resolved findings" findings={migration.resolved_findings ?? migration.evidence?.resolved_findings ?? []} />
            <FindingsSection title="Remaining findings" findings={migration.remaining_findings} />
            <FindingsSection title="Introduced findings" findings={migration.introduced_findings} />
            <EvidenceList title="Repair history" rows={migration.repair_history} />
            <div className="inline wrap"><button className="button small" onClick={() => void copy()}><Clipboard size={15} />{copied ? 'Copied' : 'Copy code'}</button><Download filename={outputName} text={migration.final_code} /></div>
          </div> : <Empty title="No migration yet">Run a migration to review the candidate and its verification results.</Empty>)}
          {tab === 'behavior' && <div className="evidence-stack">
            <div className="inline wrap"><button className="button small" disabled={busy} onClick={() => operation.mutate('characterize')}><FlaskConical size={16} /> Capture observations</button>
              <button className="button small" disabled={busy || !candidate.trim()} onClick={() => operation.mutate('compare')}><GitCompareArrows size={16} /> Compare behavior</button></div>
            <label className="field">Candidate source<textarea rows={4} value={candidate} disabled={busy} placeholder="Paste a candidate or run a migration" onChange={(event) => { setCandidate(event.target.value); setComparison(undefined) }} /></label>
            {observations && <><div className="inline wrap">Original observations <Status value={observations.status} /> <span>{observations.captured_cases} / {observations.generated_cases} captured</span>
              <button className="button small" onClick={() => downloadText('characterization.json', JSON.stringify(observations, null, 2))}>Download dataset</button></div>
              {observations.issues?.map((issue) => <p key={issue}>{issue}</p>)}
              <EvidenceList title="Discovered functions" rows={observations.functions ?? []} />
              <EvidenceList title="Captured observations" rows={observations.cases ?? []} />
            </>}
            {comparison && <ComparisonEvidence comparison={comparison} />}
          </div>}
        </div>
      </section>
    </div>
    {migration && <section className="panel diff-panel"><div className="panel-header"><div><h2>Code comparison</h2><p>Original source and migrated candidate.</p></div><Download filename={outputName} text={migration.final_code} /></div>
      <Suspense fallback={<Loading>Loading comparison…</Loading>}><CodeDiff original={source} modified={migration.final_code} language={language} /></Suspense>
    </section>}
  </>
}
