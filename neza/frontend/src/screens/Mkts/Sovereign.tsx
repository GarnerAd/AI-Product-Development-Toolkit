import type { YieldPoint } from '../../lib/types'
import Delta from '../../components/Delta'

export default function Sovereign({
  curve,
  fredAvailable,
  asOf,
  mixedSources,
}: {
  curve: YieldPoint[]
  fredAvailable: boolean
  asOf?: string | null
  mixedSources?: boolean
}) {
  const max = Math.max(...curve.map((p) => p.yield_pct), 1)
  return (
    <div className="panel p-4">
      <div className="flex items-baseline justify-between">
        <div className="label">US Treasury Yield Curve</div>
        <div className="flex items-center gap-2 font-mono text-[10px] text-dim">
          {asOf && <span>as of {asOf}</span>}
          {mixedSources && (
            <span
              className="text-warn"
              title="Some tenors fell back to a different provider, so the points are not all from the same observation date."
            >
              MIXED SOURCES
            </span>
          )}
        </div>
      </div>
      <div className="mt-4 flex items-end gap-4" style={{ height: 160 }}>
        {curve.map((p) => (
          <div key={p.tenor} className="flex flex-1 flex-col items-center gap-1">
            <div className="num text-[10px] text-dim">{p.yield_pct.toFixed(2)}%</div>
            <div
              className={`w-full ${p.source === 'cached' ? 'bg-warn/40' : 'bg-accent/60'}`}
              style={{ height: `${(p.yield_pct / max) * 100}px` }}
            />
            <div className="font-mono text-xs text-fg">{p.tenor}</div>
            {p.change_bps != null ? (
              <Delta value={p.change_bps} unit="bps" />
            ) : (
              <span
                className="num text-[10px] text-dim"
                title="No new print — the provider carried the previous value forward."
              >
                — bp
              </span>
            )}
            <div
              className={`num text-[9px] ${p.source === 'cached' ? 'text-warn' : 'text-dim'}`}
              title={p.as_of ? `observation date ${p.as_of}` : undefined}
            >
              {(p.source ?? '').toUpperCase()}
            </div>
          </div>
        ))}
      </div>
      {!fredAvailable && (
        <p className="mt-4 font-mono text-[11px] text-dim">
          Set FRED_API_KEY to source constant-maturity yields for every tenor.
        </p>
      )}
    </div>
  )
}