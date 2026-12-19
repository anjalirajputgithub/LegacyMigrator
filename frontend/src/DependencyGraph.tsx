import { useMemo } from 'react'
import { Background, Controls, MarkerType, ReactFlow } from '@xyflow/react'
import type { Edge, Node } from '@xyflow/react'
import '@xyflow/react/dist/style.css'
import type { Plan } from './api'
import { Empty } from './components'

export function DependencyGraph({ plan, selected, onSelect }: { plan: Plan; selected: string | null; onSelect: (path: string) => void }) {
  const graph = useMemo(() => {
    const levelByBatch = new Map<number, number>()
    const rowByLevel = new Map<number, number>()
    const cycleByFile = new Map<string, number>()
    plan.cycles.forEach((cycle, index) => cycle.forEach((file) => cycleByFile.set(file, index)))
    const nodes: Node[] = []
    for (const batch of plan.batches) {
      const level = Math.max(0, ...batch.depends_on.map((id) => (levelByBatch.get(id) ?? 0) + 1))
      levelByBatch.set(batch.id, level)
      for (const file of batch.files) {
        const row = rowByLevel.get(level) ?? 0
        nodes.push({ id: file, data: { label: file }, position: { x: level * 250, y: row * 72 },
          className: cycleByFile.has(file) ? 'cycle-node' : '', selected: file === selected,
          draggable: false })
        rowByLevel.set(level, row + 1)
      }
    }
    const known = new Set(nodes.map((node) => node.id))
    const edges: Edge[] = plan.dependencies.flatMap((dependency, index) => {
      const { source, target } = dependency
      if (!target || !known.has(source) || !known.has(target)) return []
      const cycle = cycleByFile.has(source) && cycleByFile.get(source) === cycleByFile.get(target)
      const color = cycle ? '#cf7941' : '#748579'
      // Arrows point from prerequisites to the files that depend on them.
      return [{ id: `${target}-${source}-${index}`, source: target, target: source,
        markerEnd: { type: MarkerType.ArrowClosed, color }, style: { stroke: color, strokeWidth: cycle ? 2 : 1.5 } }]
    })
    return { nodes, edges }
  }, [plan, selected])
  if (!graph.nodes.length) return <Empty title="No dependency graph">The plan has no repository file nodes.</Empty>
  return <div className="graph-wrap">
    <div className="graph-canvas" aria-label="Repository dependency graph">
      <ReactFlow nodes={graph.nodes} edges={graph.edges} fitView fitViewOptions={{ padding: 0.25, maxZoom: 1.1 }}
        onNodeClick={(_, node) => onSelect(node.id)} nodesConnectable={false} nodesDraggable={false}
        onNodeDoubleClick={(_, node) => onSelect(node.id)}
        onKeyDown={(event) => {
          if (event.key !== 'Enter' && event.key !== ' ') return
          const id = (event.target as HTMLElement).closest<HTMLElement>('[data-id]')?.dataset.id
          if (id && graph.nodes.some((node) => node.id === id)) { event.preventDefault(); onSelect(id) }
        }} proOptions={{ hideAttribution: true }}>
        <Background gap={20} color="var(--graph-grid)" />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
    <div className="graph-legend"><span><i /> Prerequisite → dependent</span><span><i className="cycle-dot" /> Circular dependency</span></div>
  </div>
}
