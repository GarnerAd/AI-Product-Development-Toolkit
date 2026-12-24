import type { ReactNode } from 'react'
import { fmtNum } from '../../lib/format'

/** Money in T/B/M with two decimals, or an em dash when the field is missing. */
export function fmtBig(n: number | null | undefined): string {
  if (n == null) return '—'
  const sign = n < 0 ? '-' : ''
  const abs = Math.abs(n)
  if (abs >= 1e12) return `${sign}$${(abs / 1e12).toFixed(2)}T`
  if (abs >= 1e9) return `${sign}$${(abs / 1e9).toFixed(2)}B`
  if (abs >= 1e6) return `${sign}$${(abs / 1e6).toFixed(1)}M`
  return fmtNum(n, 0)
}

/** Fraction → percent with one decimal, or an em dash. */
export function fmtFrac(v: number | null | undefined, dp = 1): string {
  return v == null ? '—' : `${(v * 100).toFixed(dp)}%`
}

/** One label/value line — the unit the Overview panels are built from. */
export function Row({ l, v }: { l: string; v: ReactNode }) {
  return (
    <div className="flex justify-between border-b border-edge py-1 font-mono text-xs last:border-0">
      <span className="text-dim">{l}</span>
      <span className="text-fg">{v == null || v === '' ? '—' : v}</span>
    </div>
  )
}

/** Footnote under a panel whose data is narrower than the heading suggests. */
export function Note({ children }: { children: ReactNode }) {
  return <div className="mt-2 font-mono text-[10px] text-dim">{children}</div>
}

/** Panel shown while a lazily fetched tab payload is in flight. */
export function Loading({ label }: { label: string }) {
  return <div className="panel p-3 font-mono text-xs text-dim">LOADING {label} …</div>
}

/** Panel shown when a lazily fetched tab payload fails or has no data. */
export function Notice({ children }: { children: ReactNode }) {
  return <div className="panel border-warn p-3 font-mono text-xs text-warn">{children}</div>
}
