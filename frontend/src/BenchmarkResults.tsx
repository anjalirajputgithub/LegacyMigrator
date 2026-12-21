import { useQuery } from '@tanstack/react-query'
import { api, message } from './api'
import { Empty, ErrorNotice, Loading } from './components'

type Metrics = {
  runs: number
  target_syntax_validity: number | null
  behavioural_correctness_rate: number | null
  independent_verification_coverage: number | null
  infrastructure_failures: number
  p95_migration_s: number | null
  llm_requests: number
}

type Summary = {
  status?: 'unavailable'
  configuration?: { mode: string; model: string | null; benchmark_version: string }
  recorded_rows?: number
  planned_rows?: number
  summary?: Record<string, Metrics>
}

const labels: Record<string, string> = {
  smoke: 'Static analysis smoke', A: 'A · Direct prompt', B: 'B · Static analysis',
  C: 'C · Static analysis, RAG and critique', D: 'D · Complete pipeline',
  'D-no-static': 'D · Static context disabled', 'D-no-rag': 'D · RAG disabled',
  'D-no-critique': 'D · Critique disabled', 'D-no-repair': 'D · Counterexample repair disabled',
}

function percentage(rate: number | null | undefined) {
  return rate == null ? 'Unavailable' : (100 * rate).toFixed(1) + '%'
}

export function BenchmarkResults() {
  const query = useQuery({
    queryKey: ['benchmark-summary'],
    queryFn: ({ signal }) => api<Summary>('/benchmarks/summary', { signal }),
  })
  const data = query.data
  const rows = Object.entries(data?.summary ?? {})
  const hasBehaviour = rows.some(([, row]) => row.behavioural_correctness_rate != null)
  const smoke = ['smoke', 'public-static'].includes(data?.configuration?.mode ?? '')
  return <section className="panel" aria-labelledby="benchmark-results">
    <div className="panel-header"><div><h2 id="benchmark-results">Benchmark results</h2>
      <p>{data?.configuration
        ? `Version ${data.configuration.benchmark_version} · ${data.recorded_rows ?? 0}/${data.planned_rows ?? 0} recorded · ${data.configuration.model ?? 'Offline'}`
        : 'Independent evaluation of migration strategies.'}</p></div>
      <button className="button" onClick={() => void query.refetch()} disabled={query.isFetching}>Refresh benchmarks</button>
    </div>
    {query.isPending ? <Loading>Loading benchmark results…</Loading>
      : query.isError ? <ErrorNotice>{message(query.error)}</ErrorNotice>
      : !rows.length ? <Empty title="No benchmark results">Run the benchmark to publish a local summary.</Empty>
      : <>
        {!hasBehaviour && <div className="panel-body">Behavioural measurements are unavailable for this run.</div>}
        <div className="table-wrap"><table className="data-table">
          <thead><tr><th>Strategy</th><th>Rows</th><th>{smoke ? 'Original source target syntax' : 'Target syntax validity'}</th>
            <th>Behavioural correctness</th><th>Verification coverage</th><th>Infrastructure errors</th><th>P95 migration</th><th>LLM requests</th></tr></thead>
          <tbody>{rows.map(([key, row]) => <tr key={key}>
            <td>{labels[key] ?? key}</td><td>{row.runs}</td><td>{percentage(row.target_syntax_validity)}</td>
            <td>{row.behavioural_correctness_rate != null && <meter aria-label={`${labels[key] ?? key} behavioural correctness`} min={0} max={1} value={row.behavioural_correctness_rate} />} {percentage(row.behavioural_correctness_rate)}</td>
            <td>{percentage(row.independent_verification_coverage)}</td><td>{row.infrastructure_failures}</td>
            <td>{row.p95_migration_s == null ? 'Unavailable' : `${row.p95_migration_s.toFixed(2)} s`}</td><td>{row.llm_requests}</td>
          </tr>)}</tbody>
        </table></div>
      </>}
  </section>
}
