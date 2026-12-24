import { fmtNum } from '../../lib/format'
import type { LiveAttribution } from '../../lib/types'
import { cv } from '../../lib/theme'

const SLEEVE_COLORS: Record<string, string> = {
  Equities: cv('live'),
  Crypto: cv('warn'),
  Rates: cv('allocation'),
  Commodities: cv('accent'),
  Hedges: cv('neg'),
}

const NOTE: Record<LiveAttribution['source'], string> = {
  broker: "Each holding's contribution to open P&L, in basis points of NAV.",
  demo: 'Broker unreachable — showing the demo book’s Brinson–Fachler active return vs policy.',
}

/**
 * Attribution for whatever book is actually loaded.
 *
 * The demo book decomposes active return against policy weights. The live
 * account has no policy, so this reports contribution to P&L instead of
 * inventing a benchmark to be "active" against.
 */
export default function RealAttribution({ data }: { data: LiveAttribution | null }) {
  if (!data) return <div className="font-mono text-xs text-dim">LOADING …</div>

  const max = Math.max(...data.holdings.map((h) => Math.abs(h.pl_bps)), 1)
  const totalWeight = data.sleeves.reduce((sum, s) => sum + Math.abs(s.weight), 0) || 1
  const totalBps = data.holdings.reduce((sum, h) => sum + h.pl_bps, 0)

  return (
    <div className="grid grid-cols-1 gap-3 lg:grid-cols-[2fr_1fr]">
      <div className="panel p-4">
        <div className="flex items-baseline justify-between">
          <div className="label">
            {data.source === 'broker' ? 'Contribution to P&L' : 'Brinson–Fachler active return'} · bps of NAV
          </div>
          <span className={`num text-xs ${totalBps >= 0 ? 'text-pos' : 'text-neg'}`}>
            {totalBps >= 0 ? '+' : ''}
            {fmtNum(totalBps, 0)} bp
          </span>
        </div>

        <div className="mt-3 flex flex-col gap-2">
          {data.holdings.map((h) => {
            const positive = h.pl_bps >= 0
            const width = (Math.abs(h.pl_bps) / max) * 50
            return (
              <div
                key={h.symbol}
                className="grid grid-cols-[70px_1fr_78px] items-center gap-2 font-mono text-xs"
              >
                <span className="text-fg">{h.symbol}</span>
                <div
                  className="relative flex h-3 items-center"
                  title={`weight ${(h.weight * 100).toFixed(1)}% · value $${fmtNum(h.market_value, 2)}`}
                >
                  <div className="absolute left-1/2 top-0 h-full w-px bg-edge" />
                  <div
                    className={`h-2 ${positive ? 'bg-pos' : 'bg-neg'}`}
                    style={{
                      width: `${width}%`,
                      marginLeft: positive ? '50%' : `calc(50% - ${width}%)`,
                    }}
                  />
                </div>
                <span className={`text-right ${positive ? 'text-pos' : 'text-neg'}`}>
                  {positive ? '+' : ''}
                  {fmtNum(h.pl_bps, 0)} bp
                </span>
              </div>
            )
          })}
          {!data.holdings.length && (
            <div className="font-mono text-xs text-dim">NO OPEN POSITIONS</div>
          )}
        </div>

        <p className="mt-3 font-mono text-[11px] text-dim">{NOTE[data.source]}</p>
      </div>

      <div className="panel p-4">
        <div className="label">Sleeve Allocation · NAV ${fmtNum(data.nav, 2)}</div>
        <div className="mt-2 flex h-4 w-full overflow-hidden rounded-sm border border-edge">
          {data.sleeves.map((s) => (
            <div
              key={s.sleeve}
              className="h-full"
              style={{
                width: `${(Math.abs(s.weight) / totalWeight) * 100}%`,
                background: SLEEVE_COLORS[s.sleeve] ?? cv('dim'),
              }}
              title={`${s.sleeve} ${(s.weight * 100).toFixed(1)}%`}
            />
          ))}
        </div>
        <div className="mt-2 flex flex-wrap gap-4 font-mono text-[11px]">
          {data.sleeves.map((s) => (
            <span key={s.sleeve} className="flex items-center gap-1.5 text-dim">
              <span
                className="inline-block h-2 w-2 rounded-sm"
                style={{ background: SLEEVE_COLORS[s.sleeve] ?? cv('dim') }}
              />
              {s.sleeve} {(s.weight * 100).toFixed(1)}%
            </span>
          ))}
          {!data.sleeves.length && <span className="text-dim">ALL CASH</span>}
        </div>
        {data.cash != null && (
          <div className="mt-3 flex items-baseline justify-between border-t border-edge pt-2 font-mono text-[11px]">
            <span className="text-dim">CASH</span>
            <span className="num text-fg">${fmtNum(data.cash, 2)}</span>
          </div>
        )}
      </div>
    </div>
  )
}
