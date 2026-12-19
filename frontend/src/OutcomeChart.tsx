import { useId } from 'react'
import { ShieldCheck } from 'lucide-react'
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { label, type Metrics } from './api'
import { Empty } from './components'

export default function OutcomeChart({ metrics }: { metrics: Metrics }) {
  const title = useId()
  const source = metrics.repository?.verification ?? {}
  const outcomes = Object.entries(source).flatMap(([key, count]) => {
    const amount = typeof count === 'number' && Number.isFinite(count) ? count : null
    return amount === null ? [] : [{ name: label(key), count: amount }]
  })
  if (!outcomes.length) return <Empty title="No repository verification yet" icon={<ShieldCheck size={24} />}>Verification outcomes appear here after a repository run.</Empty>
  return <figure className="chart" aria-labelledby={title}>
    <figcaption id={title} className="visually-hidden">Repository verification outcomes</figcaption>
    <ResponsiveContainer width="100%" height={Math.max(190, outcomes.length * 35)}>
      <BarChart data={outcomes} layout="vertical" margin={{ left: 5, right: 18, top: 10 }} accessibilityLayer>
        <CartesianGrid horizontal={false} stroke="var(--line)" />
        <XAxis type="number" allowDecimals={false} tick={{ fill: 'var(--muted)', fontSize: 11 }} />
        <YAxis dataKey="name" type="category" width="auto" tick={{ fill: 'var(--muted)', fontSize: 11 }} tickLine={false} />
        <Tooltip cursor={{ fill: 'var(--subtle)' }} contentStyle={{ color: 'var(--ink)', background: 'var(--panel)', borderColor: 'var(--line)', borderRadius: 8 }} />
        <Bar dataKey="count" name="Runs" fill="var(--chart)" radius={[0, 4, 4, 0]} maxBarSize={21} />
      </BarChart>
    </ResponsiveContainer>
  </figure>
}
