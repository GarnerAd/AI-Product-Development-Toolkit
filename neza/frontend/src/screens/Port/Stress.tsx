import type { StressScenario } from '../../lib/types'

const BASIS_LABEL: Record<string, string> = {
  direct: 'direct shock',
  beta: 'crisis β × SPY',
  mixed: 'mixed',
}

export default function Stress({
  scenarios,
  note,
  method,
}: {
  scenarios: StressScenario[]
  note?: string
  method?: string
}) {
  return (
    <div className="grid grid-cols-1 gap-3">
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        {scenarios.map((s) => (
          <div key={s.name} className="panel flex flex-col gap-2 p-3">
            <div className="flex items-baseline justify-between">
              <span className="label">
                {s.name}
                {s.basis && (
                  <span className="ml-2 font-mono text-[10px] normal-case tracking-normal text-dim">
                    {BASIS_LABEL[s.basis] ?? s.basis}
                  </span>
                )}
              </span>
              <span className={`num text-xl ${s.pnl >= 0 ? 'text-pos' : 'text-neg'}`}>
                {s.pnl >= 0 ? '+' : ''}
                {s.pnl.toLocaleString()} ({s.pnl >= 0 ? '+' : ''}
                {(s.pnl_pct * 100).toFixed(1)}%)
              </span>
            </div>
            <p className="text-[12px] leading-snug text-dim">{s.description}</p>
          </div>
        ))}
      </div>
      {note && (
        <div className="font-mono text-[11px] text-warn" title={method}>
          {note}
        </div>
      )}
    </div>
  )
}