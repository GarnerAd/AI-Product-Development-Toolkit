/** Equity curve (strategy vs benchmark) with a drawdown strip underneath.

Pure SVG — no charting dependency. Both equity series share one linear scale
(both start at the same initial capital). The drawdown strip fills red from the
zero line down to the running drawdown.
*/
import { cv } from '../lib/theme'

function scaled(data: number[], w: number, h: number, lo: number, hi: number): number[][] {
  const range = hi - lo || 1
  const step = data.length > 1 ? w / (data.length - 1) : 0
  return data.map((v, i) => [
    Number((i * step).toFixed(1)),
    Number((h - ((v - lo) / range) * h).toFixed(1)),
  ])
}

function linePath(pts: number[][]): string {
  return pts.map((p, i) => `${i === 0 ? 'M' : 'L'}${p[0]} ${p[1]}`).join(' ')
}

export default function EquityChart({
  dates,
  equity,
  benchmark,
  drawdown,
}: {
  dates: string[]
  equity: number[]
  benchmark: number[]
  drawdown: number[]
}) {
  const W = 1000
  const eqH = 200
  const ddH = 56

  const lo = Math.min(...equity, ...benchmark)
  const hi = Math.max(...equity, ...benchmark)
  const ddLo = Math.min(...drawdown, 0)

  const equityPts = scaled(equity, W, eqH, lo, hi)
  const benchPts = scaled(benchmark, W, eqH, lo, hi)
  const ddPts = scaled(drawdown, W, ddH, ddLo, 0)

  const ddArea = ddPts.length
    ? `M0 0 ${ddPts.map((p) => `L${p[0]} ${p[1]}`).join(' ')} L${W} 0 Z`
    : ''

  return (
    <div className="panel flex flex-col gap-2 p-3">
      <div className="flex items-center gap-4 font-mono text-[10px]">
        <span className="flex items-center gap-1.5 text-fg">
          <span className="inline-block h-1.5 w-1.5 rounded-full bg-live" /> Strategy
        </span>
        <span className="flex items-center gap-1.5 text-dim">
          <span className="inline-block h-1.5 w-1.5 rounded-full bg-dim" /> Benchmark
        </span>
        <span className="ml-auto text-dim">
          {dates[0] ?? '—'} → {dates[dates.length - 1] ?? '—'}
        </span>
      </div>

      <svg viewBox={`0 0 ${W} ${eqH}`} className="h-40 w-full" preserveAspectRatio="none">
        <path d={linePath(benchPts)} fill="none" stroke={cv('dim')} strokeWidth={1.5} />
        <path d={linePath(equityPts)} fill="none" stroke={cv('live')} strokeWidth={1.5} />
      </svg>

      <div className="label mt-1">Drawdown</div>
      <svg viewBox={`0 0 ${W} ${ddH}`} className="h-10 w-full" preserveAspectRatio="none">
        <path d={ddArea} fill={cv('neg', '0.25')} />
        <line x1="0" y1="0" x2={W} y2="0" stroke={cv('edge')} strokeWidth={1} />
        <path d={linePath(ddPts)} fill="none" stroke={cv('neg')} strokeWidth={1} />
      </svg>
    </div>
  )
}