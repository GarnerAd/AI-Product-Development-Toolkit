import type { OptimizationResponse } from '../../lib/types'
import { fmtPct, fmtSigned, signOf, type Sign } from '../../lib/format'

const COLOR: Record<Sign, string> = { pos: 'text-pos', neg: 'text-neg', flat: 'text-dim' }

function fmtParams(p: Record<string, number>): string {
  // buy_hold has an empty grid, so its only sweep row has no parameters.
  const parts = Object.entries(p).map(([k, v]) => `${k}=${v}`)
  return parts.length ? parts.join(' · ') : '—'
}

function Mini({ label, value, tone }: { label: string; value: string; tone?: string }) {
  return (
    <div className="panel flex flex-col gap-1 p-3">
      <div className="label">{label}</div>
      <div className={`num text-xl ${tone ?? 'text-fg'}`}>{value}</div>
    </div>
  )
}

export default function Sweep({ opt }: { opt: OptimizationResponse }) {
  const rows = [...opt.sweep].sort((a, b) => b.sharpe - a.sharpe)
  const bestKey = fmtParams(opt.best_params)
  return (
    <div className="flex flex-col gap-3">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Mini label="Best Params" value={bestKey} />
        <Mini label="Best Sharpe" value={opt.best_sharpe.toFixed(2)} />
        <Mini label="PBO" value={opt.pbo.toFixed(2)} tone={opt.pbo > 0.5 ? 'text-neg' : 'text-fg'} />
        <Mini label="CPCV OOS mean" value={fmtSigned(opt.cpcv_mean, 2)} />
      </div>

      <div className="panel overflow-auto">
        <table className="w-full font-mono text-xs">
          <thead>
            <tr className="border-b border-edge text-dim">
              <th className="px-3 py-2 text-left font-medium">Params</th>
              <th className="px-3 py-2 text-right font-medium">Sharpe</th>
              <th className="px-3 py-2 text-right font-medium">CAGR</th>
              <th className="px-3 py-2 text-right font-medium">Max DD</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => {
              const key = fmtParams(r.params)
              const isBest = key === bestKey
              return (
                <tr key={key} className={`border-b border-edge ${isBest ? 'bg-accent/10 text-live' : 'text-fg'}`}>
                  <td className="px-3 py-1.5">
                    {key}
                    {isBest && ' ★'}
                  </td>
                  <td className="px-3 py-1.5 text-right">{r.sharpe.toFixed(2)}</td>
                  <td className={`px-3 py-1.5 text-right ${COLOR[signOf(r.cagr)]}`}>{fmtPct(r.cagr * 100)}</td>
                  <td className={`px-3 py-1.5 text-right ${COLOR[signOf(r.max_drawdown)]}`}>
                    {(r.max_drawdown * 100).toFixed(1)}%
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </div>
  )
}