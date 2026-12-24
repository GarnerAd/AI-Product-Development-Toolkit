/** Trailing pulse history on the same fixed 0-100 scale as the gauge.
 *
 * A plain sparkline scales to the window's own min/max, so a drift from 42 to
 * 38 looks like a crash. Here the axis is fixed, the 40/60 regime bands are
 * shaded, and the 5-day mean is overlaid on the noisier daily score.
 */
import { cv } from '../../lib/theme'

const W = 300
const H = 84
const TOP = 6
const BOTTOM = 6
// Inset so the end-dot (r=3) is not half-clipped by the viewBox edge.
const SIDE = 4

/** Rolling mean of the last `window` points (early points average what exists). */
function rollingMean(values: number[], window = 5): number[] {
  return values.map((_, i) => {
    const slice = values.slice(Math.max(0, i - window + 1), i + 1)
    return slice.reduce((sum, v) => sum + v, 0) / slice.length
  })
}

export default function PulseHistory({ points }: { points: number[] }) {
  const n = points.length
  if (n < 2) return <div className="label">No pulse history yet</div>

  // Score -> SVG y over the full 0-100 domain the gauge uses, never the
  // window's own range, so a flat stretch reads as flat inside its band.
  const y = (v: number) => TOP + (1 - Math.max(0, Math.min(100, v)) / 100) * (H - TOP - BOTTOM)
  const x = (i: number) => SIDE + (i / (n - 1)) * (W - SIDE * 2)
  const path = (values: number[]) =>
    values.map((v, i) => `${i === 0 ? 'M' : 'L'}${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join(' ')

  const smoothed = rollingMean(points, 5)
  const last = points[n - 1]
  const lastColor = last >= 60 ? cv('pos') : last <= 40 ? cv('neg') : cv('warn')

  return (
    <div
      className="w-[300px] max-w-full"
      title="Daily pulse score over the trailing window. Red band ≤40 risk-off, amber 40–60 neutral, green ≥60 risk-on. The purple line is the 5-day mean."
    >
      <div className="flex items-center justify-between gap-2">
        <span className="label">Last {n} sessions</span>
        <span className="flex items-center gap-2 font-mono text-[9px] text-dim">
          <span className="flex items-center gap-1">
            <span className="inline-block h-[2px] w-2.5" style={{ background: cv('live') }} />
            daily
          </span>
          <span className="flex items-center gap-1">
            <span className="inline-block h-[2px] w-2.5" style={{ background: cv('accent') }} />
            5-day avg
          </span>
        </span>
      </div>
      <svg
        viewBox={`0 0 ${W} ${H}`}
        width={W}
        height={H}
        role="img"
        aria-label={`Pulse score history over the last ${n} sessions, now ${last.toFixed(0)} out of 100`}
        className="mt-1 block"
      >
        {/* Regime bands behind the series, matching the gauge thresholds. */}
        <rect x={0} y={0} width={W} height={y(60)} fill={cv('pos', '0.07')} />
        <rect x={0} y={y(60)} width={W} height={y(40) - y(60)} fill={cv('warn', '0.07')} />
        <rect x={0} y={y(40)} width={W} height={H - y(40)} fill={cv('neg', '0.07')} />
        {[60, 40].map((v) => (
          <line key={v} x1={0} x2={W} y1={y(v)} y2={y(v)} stroke={cv('edge')} strokeDasharray="3 3" />
        ))}
        <path d={path(smoothed)} fill="none" stroke={cv('accent')} strokeWidth={1.5} />
        <path d={path(points)} fill="none" stroke={cv('live')} strokeWidth={1.25} />
        <circle cx={x(n - 1)} cy={y(last)} r={3} fill={lastColor} stroke={cv('panel')} strokeWidth={1.5} />
      </svg>
      <div className="flex justify-between font-mono text-[9px] text-dim">
        <span>{n} sessions ago</span>
        <span>today</span>
      </div>
    </div>
  )
}