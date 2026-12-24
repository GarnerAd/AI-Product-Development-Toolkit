import { fmtPct, fmtSigned, signOf, type Sign } from '../lib/format'

const COLOR: Record<Sign, string> = {
  pos: 'text-pos',
  neg: 'text-neg',
  flat: 'text-dim',
}

/** Colored, signed change value — % by default, or basis points. */
export default function Delta({ value, unit = 'pct' }: { value: number; unit?: 'pct' | 'bps' }) {
  const text = unit === 'bps' ? `${fmtSigned(value, 1)} bp` : fmtPct(value)
  return <span className={`num ${COLOR[signOf(value)]}`}>{text}</span>
}