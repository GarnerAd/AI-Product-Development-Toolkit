import { useEffect, useState } from 'react'
import { api } from '../lib/api'
import { fmtClock } from '../lib/format'
import type { AgentDashboard } from '../lib/types'

const ROLE_COLOR: Record<string, string> = {
  analyst: 'text-accent', strategy: 'text-accent', decision: 'text-accent',
  risk: 'text-pos', execution: 'text-live', monitor: 'text-dim', manager: 'text-warn',
}
const MODE_COLOR: Record<string, string> = { PAPER: 'text-live', BACKTEST: 'text-warn', LIVE: 'text-neg' }

export default function Agents() {
  const [data, setData] = useState<AgentDashboard | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const load = () =>
    api
      .dashboard()
      .then((d) => {
        setData(d)
        setError(null)
      })
      .catch((e) => setError(String(e)))

  useEffect(() => {
    load()
    const id = window.setInterval(load, 10000)
    return () => window.clearInterval(id)
  }, [])

  const toggleKill = () => {
    setBusy(true)
    const action = data?.kill_switch ? api.killSwitchReset() : api.killSwitch()
    action.then(() => load()).catch((e) => setError(String(e))).finally(() => setBusy(false))
  }

  const perf = data?.performance

  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center gap-3 border-b border-edge px-4 py-2">
        <span className="label">Mode</span>
        <span className={`font-mono text-sm font-bold ${MODE_COLOR[data?.mode ?? 'PAPER'] ?? 'text-fg'}`}>{data?.mode ?? 'PAPER'}</span>
        <span className={`font-mono text-xs ${data?.kill_switch ? 'text-neg' : 'text-pos'}`}>
          {data?.kill_switch ? '⛔ KILL SWITCH ACTIVE' : '● trading enabled'}
        </span>
        <button onClick={toggleKill} disabled={busy} className="btn ml-auto border-neg text-neg hover:border-neg hover:text-neg">
          {data?.kill_switch ? 'Reset Kill Switch' : 'Arm Kill Switch'}
        </button>
      </div>

      <div className="min-h-0 flex-1 overflow-auto p-4">
        {error && <div className="panel mb-3 p-3 font-mono text-xs text-neg">{error}</div>}

        <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-7">
          {data?.agents.map((a) => (
            <div key={a.role} className="panel flex flex-col gap-2 p-3">
              <div className="flex items-center justify-between">
                <span className={`label ${ROLE_COLOR[a.role] ?? 'text-dim'}`}>{a.role}</span>
                <span className="h-1.5 w-1.5 rounded-full bg-pos" />
              </div>
              <div className="line-clamp-2 text-sm leading-snug text-fg">{a.summary || '—'}</div>
              <div className="font-mono text-[10px] text-dim">{a.agent_name} · {a.ts ? fmtClock(a.ts) : 'idle'}</div>
            </div>
          ))}
        </div>

        <div className="panel mt-3">
          <div className="label px-3 py-2">Live Decision Log</div>
          <div className="max-h-64 overflow-auto">
            {data?.log.map((l, i) => (
              <div key={i} className="flex items-baseline gap-3 border-t border-edge px-3 py-1.5 font-mono text-xs">
                <span className="shrink-0 text-dim">{fmtClock(l.ts)}</span>
                <span className={`w-20 shrink-0 ${ROLE_COLOR[l.role] ?? 'text-dim'}`}>{l.role}</span>
                <span className="flex-1 text-fg">{l.summary}</span>
                {l.role === 'risk' && (
                  <span className={`shrink-0 font-semibold ${l.approved ? 'text-pos' : 'text-neg'}`}>{l.approved ? '→ approve' : '→ reject'}</span>
                )}
              </div>
            ))}
            {!data?.log.length && <div className="px-3 py-2 font-mono text-xs text-dim">no decisions yet</div>}
          </div>
        </div>

        <div className="mt-3 grid grid-cols-2 gap-3 md:grid-cols-4">
          <Metric label="Total Trades" value={String(perf?.total_trades ?? 0)} />
          <Metric label="Risk Approvals" value={String(perf?.risk_approvals ?? 0)} tone="text-pos" />
          <Metric label="Risk Rejections" value={String(perf?.risk_rejections ?? 0)} tone="text-neg" />
          <Metric label="By Strategy" value={Object.entries(perf?.by_strategy ?? {}).map(([k, v]) => `${k} ${v}`).join(' · ') || '—'} />
        </div>

        <div className="panel mt-3 overflow-auto">
          <div className="label px-3 py-2">Executed Trades</div>
          <table className="w-full font-mono text-xs">
            <thead>
              <tr className="border-b border-edge text-dim">
                <th className="px-3 py-2 text-left font-medium">Time</th>
                <th className="px-3 py-2 text-left font-medium">Symbol</th>
                <th className="px-3 py-2 text-left font-medium">Side</th>
                <th className="px-3 py-2 text-right font-medium">Qty</th>
                <th className="px-3 py-2 text-right font-medium">Price</th>
                <th className="px-3 py-2 text-left font-medium">Strategy</th>
              </tr>
            </thead>
            <tbody>
              {data?.trades.map((t) => (
                <tr key={t.id} className="border-b border-edge text-fg">
                  <td className="px-3 py-1.5 text-dim">{fmtClock(t.ts)}</td>
                  <td className="px-3 py-1.5">{t.symbol}</td>
                  <td className={`px-3 py-1.5 ${t.side === 'buy' ? 'text-pos' : 'text-neg'}`}>{t.side}</td>
                  <td className="px-3 py-1.5 text-right">{t.quantity}</td>
                  <td className="px-3 py-1.5 text-right">{t.price.toFixed(2)}</td>
                  <td className="px-3 py-1.5 text-dim">{t.strategy ?? '—'}</td>
                </tr>
              ))}
              {!data?.trades.length && (
                <tr><td className="px-3 py-2 text-dim" colSpan={6}>no trades yet</td></tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}

function Metric({ label, value, tone = 'text-fg' }: { label: string; value: string; tone?: string }) {
  return (
    <div className="panel flex flex-col gap-1 p-3">
      <div className="label">{label}</div>
      <div className={`font-mono text-lg ${tone}`}>{value}</div>
    </div>
  )
}