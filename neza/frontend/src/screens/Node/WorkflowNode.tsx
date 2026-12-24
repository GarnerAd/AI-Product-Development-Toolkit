import { Handle, Position } from 'reactflow'
import type { WorkflowNodeResult } from '../../lib/types'

export interface WorkflowNodeData {
  nodeType: string
  label: string
  category: string
  icon: string
  params: Record<string, unknown>
  latency_ms: number | null
  modeled_ms: number | null
  status: 'running' | 'ok' | 'error' | null
  summary: string | null
}

/** Mirrors NODE_LIBRARY in the backend; used for nodes built before /library loads. */
const META: Record<string, { category: string; icon: string; modeled_ms: number }> = {
  market_data: { category: 'MARKET DATA', icon: '$', modeled_ms: 150 },
  indicator: { category: 'SIGNALS', icon: '∿', modeled_ms: 6 },
  python_code: { category: 'SIGNALS', icon: '⌗', modeled_ms: 4 },
  regime: { category: 'SIGNALS', icon: '∧', modeled_ms: 90 },
  ai_brief: { category: 'AI & EXEC', icon: '✛', modeled_ms: 120 },
  stage_order: { category: 'AI & EXEC', icon: '→', modeled_ms: 25 },
}

const ACCENT: Record<string, string> = {
  'MARKET DATA': 'bg-live',
  SIGNALS: 'bg-accent',
  'AI & EXEC': 'bg-warn',
}

export function nodeMeta(nodeType: string) {
  return META[nodeType] ?? { category: 'OTHER', icon: '·', modeled_ms: 0 }
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
export function makeNode(id: string, nodeType: string, label: string, x: number, y: number, params: Record<string, unknown>): any {
  const meta = nodeMeta(nodeType)
  return {
    id,
    type: 'workflow',
    position: { x, y },
    data: {
      nodeType,
      label,
      category: meta.category,
      icon: meta.icon,
      modeled_ms: meta.modeled_ms,
      params,
      latency_ms: null,
      status: null,
      summary: null,
    } as WorkflowNodeData,
  }
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
export function defaultGraph(symbol: string): { nodes: any[]; edges: any[] } {
  return {
    nodes: [
      makeNode('n1', 'market_data', 'Market Data', 0, 200, { symbol }),
      makeNode('n5', 'regime', 'Regime (HMM)', 250, 200, {}),
      makeNode('n2', 'indicator', 'Indicator', 250, 40, { kind: 'momentum', window: 63 }),
      makeNode('n3', 'python_code', 'Python Code', 500, 40, { expression: 'value > 0' }),
      makeNode('n6', 'ai_brief', 'AI Brief', 500, 200, {}),
      makeNode('n4', 'stage_order', 'Stage Order', 750, 40, { size_pct: 0.05 }),
    ],
    edges: [
      { id: 'e1', source: 'n1', target: 'n2', animated: true },
      { id: 'e2', source: 'n1', target: 'n5', animated: true },
      { id: 'e3', source: 'n2', target: 'n3', animated: true },
      { id: 'e4', source: 'n3', target: 'n4', animated: true },
      { id: 'e5', source: 'n5', target: 'n6', animated: true },
      { id: 'e6', source: 'n3', target: 'n6', animated: true },
    ],
  }
}

export function shortOutput(r: WorkflowNodeResult): string {
  const o = r.output
  if (o.error) return String(o.error)
  if (o.ticket) return `${(o.ticket as { side?: string }).side} ${(o.ticket as { symbol?: string }).symbol}`
  if (o.price != null) return `price ${Number(o.price).toFixed(2)}`
  if (o.value != null) return `value ${Number(o.value).toFixed(4)}`
  if (o.regime != null) return String(o.regime)
  if (o.summary != null) return String(o.summary)
  if (o.risk_on != null) return `risk-on ${Number(o.risk_on).toFixed(2)}`
  return '—'
}

export default function WorkflowNode({ data, selected }: { data: WorkflowNodeData; selected?: boolean }) {
  const accent = ACCENT[data.category] ?? 'bg-edge'
  const latency = data.latency_ms ?? data.modeled_ms
  const ring =
    data.status === 'running'
      ? 'border-live ring-1 ring-live/60'
      : data.status === 'error'
        ? 'border-neg'
        : data.status === 'ok'
          ? 'border-pos/60'
          : 'border-edge'
  const latencyTone =
    data.status === 'error' ? 'text-neg' : data.status === 'running' ? 'text-live' : 'text-dim'

  return (
    <div
      className={`relative w-[208px] rounded-[2px] border bg-panel px-2.5 py-1.5 shadow-lg ${ring} ${
        selected ? 'ring-1 ring-live' : ''
      }`}
    >
      <Handle type="target" position={Position.Left} className="!h-1.5 !w-1.5 !border-0 !bg-live" />
      {/* category accent bar */}
      <span className={`absolute left-0 top-0 h-full w-[2px] ${accent}`} />

      <div className="flex items-center gap-1.5">
        <span className="text-[11px] text-fg">{data.icon}</span>
        <span className="truncate font-mono text-[11px] text-fg">{data.label}</span>
        <span className={`ml-auto shrink-0 font-mono text-[10px] ${latencyTone}`}>
          {latency != null ? `${Math.round(latency)}ms` : '—'}
        </span>
      </div>

      <div className="mt-1 grid grid-cols-[38px_1fr] gap-x-2 gap-y-0.5 border-t border-edge pt-1 font-mono text-[10px]">
        <span className="text-dim">Out</span>
        <span className="truncate text-right text-fg" title={data.summary ?? undefined}>
          {data.summary ?? '—'}
        </span>
        <span className="text-dim">In</span>
        <span className="truncate text-right text-dim">
          {String((data.params?.symbol as string) ?? data.category.toLowerCase())}
        </span>
      </div>

      <Handle type="source" position={Position.Right} className="!h-1.5 !w-1.5 !border-0 !bg-live" />
    </div>
  )
}
