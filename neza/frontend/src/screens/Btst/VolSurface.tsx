import type { VolSurfaceResponse } from '../../lib/types'

import { cv } from '../../lib/theme'

/** Map a vol value to a heat color (dim → bright), driven by the live token. */
function cellColor(v: number, lo: number, hi: number): string {
  const t = Math.max(0, Math.min(1, (v - lo) / (hi - lo || 1)))
  return cv('live', (0.12 + t * 0.88).toFixed(2))
}

export default function VolSurface({ vs }: { vs: VolSurfaceResponse }) {
  const flat = vs.surface.flat()
  const lo = Math.min(...flat)
  const hi = Math.max(...flat)
  return (
    <div className="panel overflow-auto p-4">
      <div className="label">
        Implied Vol Surface · ATM {(vs.atm_vol * 100).toFixed(1)}%{' '}
        <span className={vs.source === 'real' ? 'text-live' : 'text-warn'}>
          {vs.source === 'real' ? 'REAL BARS' : 'SYNTHETIC'}
        </span>
      </div>
      <table className="mt-4 border-separate border-spacing-1 font-mono text-xs">
        <thead>
          <tr>
            <th className="label pr-2 text-left">Tenor</th>
            {vs.moneyness.map((m) => (
              <th key={m} className="label px-1 text-center">
                {m.toFixed(2)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {vs.surface.map((row, i) => (
            <tr key={vs.tenors_days[i]}>
              <td className="pr-2 text-dim">{vs.tenors_days[i]}d</td>
              {row.map((v, j) => (
                <td
                  key={j}
                  className="px-1 py-0.5 text-center text-[11px] text-fg"
                  style={{ background: cellColor(v, lo, hi) }}
                >
                  {(v * 100).toFixed(0)}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      <p className="mt-3 font-mono text-[11px] text-dim">
        Columns are moneyness (K/S). Deterministic smile model, not quoted option data.
      </p>
    </div>
  )
}