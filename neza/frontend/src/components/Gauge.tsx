/** Semicircular 0-100 pulse gauge.
 *
 * The arc is split into the same regime bands `regime_for` uses (<=40
 * risk-off, 40-60 neutral, >=60 risk-on) so the value reads against real
 * thresholds instead of an unlabelled arc. The value arc, end dot and score sit
 * on top of those bands.
 */
import { cv } from '../lib/theme'

const CX = 60
const CY = 56
const R = 44
const STROKE = 8

/** Point on the semicircle for a 0-100 value (0 = left end, 100 = right end). */
function point(v: number, radius = R): [number, number] {
  const theta = Math.PI * (1 - Math.max(0, Math.min(100, v)) / 100)
  return [CX + radius * Math.cos(theta), CY - radius * Math.sin(theta)]
}

/** SVG arc between two scores, always drawn left-to-right along the top. */
function arc(from: number, to: number): string {
  const [x1, y1] = point(from)
  const [x2, y2] = point(to)
  return `M ${x1.toFixed(2)} ${y1.toFixed(2)} A ${R} ${R} 0 0 1 ${x2.toFixed(2)} ${y2.toFixed(2)}`
}

const BANDS: { from: number; to: number; color: string }[] = [
  { from: 0, to: 40, color: cv('neg', '0.3') },
  { from: 40, to: 60, color: cv('warn', '0.3') },
  { from: 60, to: 100, color: cv('pos', '0.3') },
]

export default function Gauge({ value }: { value: number }) {
  const clamped = Math.max(0, Math.min(100, value))
  const color = clamped >= 60 ? cv('pos') : clamped <= 40 ? cv('neg') : cv('warn')
  const [dotX, dotY] = point(clamped)
  const ticks = [40, 60].map((v) => {
    const [x, y] = point(v, R + 11)
    return { v, x, y }
  })
  return (
    <svg
      width={120}
      height={72}
      viewBox="0 0 120 72"
      role="img"
      aria-label={`Pulse score ${Math.round(value)} out of 100`}
      className="shrink-0"
    >
      {BANDS.map((b) => (
        <path key={b.from} d={arc(b.from, b.to)} fill="none" stroke={b.color} strokeWidth={STROKE} />
      ))}
      {clamped > 0 && (
        <path d={arc(0, clamped)} fill="none" stroke={color} strokeWidth={STROKE} strokeLinecap="round" />
      )}
      <circle cx={dotX} cy={dotY} r={3} fill={color} stroke={cv('panel')} strokeWidth={1.5} />
      <text x={CX} y={49} textAnchor="middle" fontSize={26} className="num" fill={color}>
        {Math.round(value)}
      </text>
      {ticks.map(({ v, x, y }) => (
        <text key={v} x={x} y={y + 3} textAnchor="middle" fontSize={7} className="num" fill={cv('dim')}>
          {v}
        </text>
      ))}
      <text x={16} y={70} textAnchor="middle" fontSize={8} className="num" fill={cv('dim')}>
        0
      </text>
      <text x={104} y={70} textAnchor="middle" fontSize={8} className="num" fill={cv('dim')}>
        100
      </text>
    </svg>
  )
}