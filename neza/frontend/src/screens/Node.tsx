/* eslint-disable @typescript-eslint/no-explicit-any */
import { useCallback, useEffect, useRef, useState } from 'react'
import ReactFlow, {
  Background,
  BackgroundVariant,
  Controls,
  addEdge,
  useEdgesState,
  useNodesState,
  type Connection,
} from 'reactflow'
import 'reactflow/dist/style.css'
import { api } from '../lib/api'
import type { NodeLibraryItem, NodeStreamEvent, WorkflowResult } from '../lib/types'
import type { WorkflowStatus } from '../components/StatusBar'
import { MonitorPanel, Sidebar, TicketPanel } from './Node/Panels'
import WorkflowNode, { defaultGraph, makeNode } from './Node/WorkflowNode'

const nodeTypes = { workflow: WorkflowNode }
type Tab = 'graph' | 'monitor' | 'ticket'
const TAB_LABELS: Record<Tab, string> = { graph: 'Node Graph', monitor: 'Algo Monitor', ticket: 'Broker Ticket' }

interface Active {
  id: string
  label: string
  modeled_ms: number
  index: number
  total: number
}

type NodeScreenProps = {
  onRunEvent: (w: WorkflowStatus | null) => void
  /** Whether this screen's tab is the visible one (App keeps every tab mounted). */
  visible?: boolean
}

export default function NodeScreen({ onRunEvent, visible = true }: NodeScreenProps) {
  const initial = defaultGraph('KO')
  const [library, setLibrary] = useState<NodeLibraryItem[]>([])
  const [symbol, setSymbol] = useState('KO')
  const [tab, setTab] = useState<Tab>('graph')
  const [nodes, setNodes, onNodesChange] = useNodesState(initial.nodes)
  const [edges, setEdges, onEdgesChange] = useEdgesState(initial.edges)
  const [exec, setExec] = useState<WorkflowResult | null>(null)
  const [running, setRunning] = useState(false)
  const [progress, setProgress] = useState(0)
  const [active, setActive] = useState<Active | null>(null)
  const [runId, setRunId] = useState<number | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [deployed, setDeployed] = useState(false)
  const activeRef = useRef<Active | null>(null)
  // React Flow measures its container on mount. The screen is rendered hidden
  // at boot (App keeps every window alive), so mounting the canvas into a
  // display:none div gives it a zero-size viewport and a wrong fitView. Wait
  // until the tab has actually been shown once.
  const [shown, setShown] = useState(false)
  useEffect(() => {
    if (visible) setShown(true)
  }, [visible])

  useEffect(() => {
    api.nodeLibrary().then((r) => setLibrary(r.library)).catch(() => {})
    api
      .activeWorkflow()
      .then((r) => setDeployed(Boolean(r.workflow)))
      .catch(() => {})
  }, [])

  const onConnect = useCallback(
    (c: Connection) => setEdges((eds) => addEdge({ ...c, animated: true }, eds)),
    [setEdges],
  )

  const addNode = (def: NodeLibraryItem) => {
    const id = `n${Date.now().toString(36)}`
    const params: Record<string, unknown> = { ...def.default_params }
    if (def.type === 'market_data') params.symbol = symbol
    setNodes((nds) => [
      ...nds,
      makeNode(id, def.type, def.label, 120 + Math.random() * 240, 60 + Math.random() * 200, params),
    ])
  }

  const payload = () => ({
    symbol,
    nodes: nodes.map((n) => ({ id: n.id, type: n.data.nodeType, params: n.data.params, position: n.position })),
    edges: edges.map((e) => ({ source: e.source, target: e.target })),
  })

  const patchNode = (id: string, data: Record<string, unknown>) =>
    setNodes((nds) => nds.map((n) => (n.id === id ? { ...n, data: { ...n.data, ...data } } : n)))

  const handleEvent = (e: NodeStreamEvent) => {
    if (e.type === 'run_started') {
      setRunId(e.run_id ?? null)
      setProgress(0)
      onRunEvent({ runId: e.run_id ?? null, text: 'STARTING' })
    } else if (e.type === 'node_started') {
      const next: Active = {
        id: e.id ?? '',
        label: e.label ?? '',
        modeled_ms: e.modeled_ms ?? 0,
        index: e.index ?? 0,
        total: e.total ?? 1,
      }
      activeRef.current = next
      setActive(next)
      patchNode(next.id, { status: 'running' })
      setProgress(Math.round((next.index / Math.max(next.total, 1)) * 100))
      onRunEvent({ runId: e.run_id ?? null, text: `COMPUTING ${next.label.toUpperCase()}` })
    } else if (e.type === 'node_finished') {
      patchNode(e.id ?? '', {
        status: e.status === 'ok' ? 'ok' : 'error',
        latency_ms: e.latency_ms ?? null,
        summary: e.summary ?? null,
      })
      const current = activeRef.current
      if (current) setProgress(Math.round(((current.index + 1) / Math.max(current.total, 1)) * 100))
    } else if (e.type === 'run_finished') {
      setRunId(e.run_id ?? null)
      setProgress(100)
      onRunEvent({ runId: e.run_id ?? null, text: 'COMPLETE' })
    } else if (e.type === 'error') {
      setError(e.message ?? 'workflow failed')
    }
  }

  const execute = async () => {
    setRunning(true)
    setError(null)
    setProgress(0)
    setActive(null)
    activeRef.current = null
    setNodes((nds) => nds.map((n) => ({ ...n, data: { ...n.data, status: null } })))
    try {
      await api.streamWorkflow(payload(), handleEvent)
      // The streamed run was persisted server-side; read it back rather than re-running.
      const last = await api.nodeMonitor().catch(() => null)
      if (last) setExec(last)
    } catch {
      // Streaming unavailable (proxy buffering, no support): fall back to the
      // single-shot endpoint so the screen still works.
      try {
        const res = await api.executeWorkflow(payload())
        setExec(res)
        setRunId(res.run_id ?? null)
        const byId: Record<string, any> = Object.fromEntries(res.results.map((r) => [r.id, r]))
        setNodes((nds) =>
          nds.map((n) => {
            const r = byId[n.id]
            return r
              ? { ...n, data: { ...n.data, latency_ms: r.latency_ms, status: r.status, summary: r.summary ?? null } }
              : n
          }),
        )
        setProgress(100)
      } catch (err) {
        setError(String(err))
      }
    } finally {
      setRunning(false)
      setActive(null)
      activeRef.current = null
    }
  }

  const deploy = () => {
    setError(null)
    api.deployWorkflow(payload()).then(() => setDeployed(true)).catch((e) => setError(String(e)))
  }

  const selected: any = nodes.find((n) => n.id === selectedId) ?? null
  const selectedDef = selected ? library.find((d) => d.type === selected.data.nodeType) : undefined

  return (
    <div className="flex h-full flex-col">
      {/* toolbar */}
      <div className="flex flex-wrap items-center gap-2 border-b border-edge px-3 py-2">
        <span className="label">Symbol</span>
        <input
          value={symbol}
          onChange={(e) => setSymbol(e.target.value.toUpperCase())}
          spellCheck={false}
          className="w-20 border border-edge bg-panel2 px-2 py-1 font-mono text-xs text-fg outline-none focus:border-live"
        />
        <button
          onClick={execute}
          disabled={running}
          className={`btn ${running ? 'text-dim' : 'border-live text-live'}`}
        >
          {running ? 'Running…' : 'Execute'}
        </button>
        <button onClick={deploy} className="btn border-accent text-accent">
          Deploy
        </button>
        {deployed && (
          <span className="font-mono text-[10px] text-pos">DEPLOYED · RISK-GATED</span>
        )}
        <span className="ml-auto flex items-center gap-2 font-mono text-[10px] text-dim">
          {runId != null && <span className="text-accent">RUN #{runId}</span>}
        </span>
      </div>

      {/* live progress (only while the SSE stream is running) */}
      {running && (
        <div className="border-b border-edge px-3 py-1.5">
          <div className="font-mono text-[11px] text-live">
            {active
              ? `COMPUTING ${active.label.toUpperCase()} (${Math.round(active.modeled_ms)}ms)`
              : 'COMPUTING …'}{' '}
            · {progress}%
          </div>
          <div className="mt-1 h-1 w-full bg-panel2">
            <div className="h-1 bg-live transition-all" style={{ width: `${progress}%` }} />
          </div>
        </div>
      )}

      {/* tabs */}
      <div className="flex gap-1 border-b border-edge px-3 py-1.5">
        {(['graph', 'monitor', 'ticket'] as Tab[]).map((t) => (
          <button
            key={t}
            onClick={() => setTab(t)}
            className={`btn text-[10px] ${t === tab ? 'border-live text-live' : ''}`}
          >
            {TAB_LABELS[t]}
            {t === 'graph' ? ` (${nodes.length})` : ''}
          </button>
        ))}
      </div>

      <div className="min-h-0 flex-1">
        {error && (
          <div className="m-3 rounded-[2px] border border-neg bg-panel p-2 font-mono text-xs text-neg">
            {error}
          </div>
        )}

        {tab === 'graph' && shown && (
          <div className="flex h-full min-h-0">
            <Sidebar
              library={library}
              selected={selected}
              selectedDef={selectedDef}
              onAdd={addNode}
              onParamChange={(key, value) =>
                setNodes((nds) =>
                  nds.map((n) =>
                    n.id === selectedId
                      ? { ...n, data: { ...n.data, params: { ...n.data.params, [key]: value } } }
                      : n,
                  ),
                )
              }
            />
            <div className="min-w-0 flex-1">
              <ReactFlow
                nodes={nodes}
                edges={edges}
                nodeTypes={nodeTypes}
                onNodesChange={onNodesChange}
                onEdgesChange={onEdgesChange}
                onConnect={onConnect}
                onNodeClick={(_, n) => setSelectedId(n.id)}
                onPaneClick={() => setSelectedId(null)}
                fitView
              >
                <Background variant={BackgroundVariant.Dots} color="rgb(var(--c-edge))" gap={18} size={1.5} />
                <Controls />
              </ReactFlow>
            </div>
          </div>
        )}

        {tab === 'monitor' && <MonitorPanel exec={exec} error={error} />}
        {tab === 'ticket' && <TicketPanel exec={exec} />}
      </div>
    </div>
  )
}
