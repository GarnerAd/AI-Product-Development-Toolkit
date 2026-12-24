import type { MacroSeries } from '../../lib/types'
import Delta from '../../components/Delta'

export default function Macro({
  series,
  fredAvailable,
}: {
  series: MacroSeries[]
  fredAvailable: boolean
}) {
  return (
    <div>
      {!fredAvailable && (
        <div className="panel mb-3 flex items-center gap-2 p-3 font-mono text-xs text-warn">
          <span>⚠</span>
          <span>FRED_API_KEY is not set — macro series populate here once configured in .env.</span>
        </div>
      )}
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3">
        {series.map((m) => (
          <div key={m.series_id} className="panel flex flex-col gap-1 p-3">
            <div className="label">{m.name}</div>
            {m.available && m.value != null ? (
              <>
                <div className="num text-2xl text-fg">
                  {m.value.toLocaleString()}
                  <span className="ml-1 text-xs text-dim">{m.unit}</span>
                </div>
                {m.change_abs != null && (
                  <div
                    className={`num text-[11px] ${m.change_abs > 0 ? 'text-pos' : 'text-neg'}`}
                    title="Change from the prior observation, in this series' own units."
                  >
                    {m.change_abs > 0 ? '+' : ''}
                    {m.change_abs.toLocaleString()} {m.unit}
                  </div>
                )}
                {m.change_pct != null && <Delta value={m.change_pct} />}
                <div className="num text-[10px] text-dim">as of {m.as_of ?? '—'}</div>
              </>
            ) : (
              <div className="num text-lg text-dim">—</div>
            )}
            <div className="num text-[10px] text-dim">{m.series_id}</div>
          </div>
        ))}
      </div>
    </div>
  )
}