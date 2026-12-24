import type { NodeLibraryItem, WorkflowResult } from '../../lib/types'
import { shortOutput } from './WorkflowNode'

/* eslint-disable @typescript-eslint/no-explicit-any */
const GROUP_ORDER = ['MARKET DATA', 'SIGNALS', 'AI & EXEC', 'OTHER']

export function Sidebar({
  library,
  selected,
  selectedDef,
  onAdd,
  onParamChange,
}: {
  library: NodeLibraryItem[]
  selected: { id: string; data: Record<string, any> } | null
  selectedDef: NodeLibraryItem | undefined
  onAdd: (def: NodeLibraryItem) => void
  onParamChange: (key: string, value: unknown) => void
}) {
  // Grouped by the category the API supplies; the count beside each heading is
  // the real number of types in it, not a decoration.
  const groups: [string, NodeLibraryItem[]][] = []
  for (const category of GROUP_ORDER) {
    const items = library.filter((d) => d.category === category)
    if (items.length > 0) groups.push([category, items])
  }

  return (
    <aside className="flex w-56 shrink-0 flex-col overflow-auto border-r border-edge bg-panel">
      <div className="flex items-center justify-between border-b border-edge px-3 py-2">
        <span className="label">Nodes</span>
        <span className="num text-[10px] text-dim">{library.length}</span>
      </div>

      {groups.map(([category, items]) => (
        <div key={category} className="border-b border-edge py-1.5">
          <div className="flex items-center justify-between px-3 pb-1">
            <span className="label">{category}</span>
            <span className="num text-[10px] text-dim">{items.length}</span>
          </div>
          {items.map((def) => (
            <button
              key={def.type}
              onClick={() => onAdd(def)}
              title={def.description}
              className="group flex w-full items-center gap-2 px-3 py-1 text-left hover:bg-panel2"
            >
              <span className="w-3 shrink-0 font-mono text-[11px] text-dim group-hover:text-live">
                {def.icon}
              </span>
              <span className="truncate font-mono text-[11px] text-fg">{def.label}</span>
            </button>
          ))}
        </div>
      ))}

      {selected && selectedDef && (
        <div className="mt-auto border-t border-edge p-3">
          <div className="label mb-2">{selected.data.label} · params</div>
          {Object.entries(selectedDef.default_params).map(([k, v]) => (
            <label key={k} className="mb-1 block font-mono text-[10px] text-dim">
              {k}
              <input
                value={String(selected.data.params?.[k] ?? '')}
                onChange={(e) => onParamChange(k, typeof v === 'number' ? Number(e.target.value) : e.target.value)}
                className="mt-0.5 w-full border border-edge bg-panel px-2 py-1 font-mono text-xs text-fg outline-none focus:border-live"
              />
            </label>
          ))}
        </div>
      )}
    </aside>
  )
}

export function MonitorPanel({ exec, error }: { exec: WorkflowResult | null; error: string | null }) {
  return (
    <div className="min-h-0 flex-1 overflow-auto p-4">
      {error && <div className="panel mb-3 border-neg p-3 font-mono text-xs text-neg">{error}</div>}
      {exec && (
        <div className="panel mb-3 flex items-center gap-3 p-3 font-mono text-xs">
          <span className="text-accent">RUN #{exec.run_id}</span>
          <span className="truncate text-dim">{exec.summary}</span>
        </div>
      )}
      <div className="panel overflow-auto">
        <table className="w-full font-mono text-xs">
          <thead>
            <tr className="border-b border-edge text-dim">
              <th className="px-3 py-2 text-left font-medium">Node</th>
              <th className="px-3 py-2 text-left font-medium">Type</th>
              <th className="px-3 py-2 text-left font-medium">Status</th>
              <th className="px-3 py-2 text-right font-medium">Latency</th>
              <th className="px-3 py-2 text-left font-medium">Output</th>
            </tr>
          </thead>
          <tbody>
            {exec?.results.map((r) => (
              <tr key={r.id} className="border-b border-edge text-fg">
                <td className="px-3 py-1.5">{r.id}</td>
                <td className="px-3 py-1.5">{r.type}</td>
                <td className={`px-3 py-1.5 ${r.status === 'ok' ? 'text-pos' : 'text-neg'}`}>{r.status}</td>
                <td className="px-3 py-1.5 text-right">{r.latency_ms}ms</td>
                <td className="max-w-[320px] truncate px-3 py-1.5 text-dim">{shortOutput(r)}</td>
              </tr>
            ))}
            {!exec && (
              <tr>
                <td className="px-3 py-2 text-dim" colSpan={5}>
                  execute the workflow first
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  )
}

export function TicketPanel({ exec }: { exec: WorkflowResult | null }) {
  return (
    <div className="min-h-0 flex-1 overflow-auto p-4">
      {exec?.ticket ? (
        <div className="panel max-w-md p-4">
          <div className="label">Broker Ticket</div>
          <div className="mt-3 grid grid-cols-2 gap-3 font-mono text-sm">
            <span className="text-dim">Symbol</span>
            <span className="text-fg">{exec.ticket.symbol}</span>
            <span className="text-dim">Side</span>
            <span className={exec.ticket.side === 'buy' ? 'text-pos' : 'text-neg'}>{exec.ticket.side}</span>
            <span className="text-dim">Quantity</span>
            <span className="text-fg">{exec.ticket.quantity}</span>
            <span className="text-dim">Price</span>
            <span className="text-fg">${exec.ticket.price}</span>
            <span className="text-dim">Size</span>
            <span className="text-fg">{(exec.ticket.size_pct * 100).toFixed(1)}% NAV</span>
          </div>
          <p className="mt-3 font-mono text-[10px] leading-snug text-dim">
            Staged only. The scheduled path routes this through RiskAgent before any order is placed.
          </p>
        </div>
      ) : (
        <div className="font-mono text-xs text-dim">No order staged — execute the workflow first.</div>
      )}
    </div>
  )
}
