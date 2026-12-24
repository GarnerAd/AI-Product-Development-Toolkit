export type Sign = 'pos' | 'neg' | 'flat'

/** Signed percentage with a leading '+' on gains. */
export function fmtPct(n: number): string {
  const sign = n > 0 ? '+' : ''
  return `${sign}${n.toFixed(2)}%`
}

/** Signed number with a leading '+' on positive values. */
export function fmtSigned(n: number, dp = 2): string {
  const sign = n > 0 ? '+' : ''
  return `${sign}${n.toFixed(dp)}`
}

/** Locale-grouped number with a fixed number of decimals. */
export function fmtNum(n: number, dp = 2): string {
  return n.toLocaleString('en-US', {
    minimumFractionDigits: dp,
    maximumFractionDigits: dp,
  })
}

/** Classify a numeric change into a color bucket. */
export function signOf(n: number): Sign {
  if (n > 0) return 'pos'
  if (n < 0) return 'neg'
  return 'flat'
}

/** Quotes older than this are labelled stale rather than presented as live. */
export const STALE_SECONDS = 90

/** Compact quote age: 42s / 12m / 13.5h. */
export function fmtAge(seconds: number): string {
  if (seconds < STALE_SECONDS) return `${Math.round(seconds)}s`
  if (seconds < 5400) return `${Math.round(seconds / 60)}m`
  return `${(seconds / 3600).toFixed(1)}h`
}

/**
 * Parse a backend timestamp into a Date, treating a zone-less string as UTC.
 *
 * The API sends `Z`-qualified ISO, but naive values ("2026-12-14 18:30:25.9")
 * still arrive from older rows and raw DB columns; V8 would parse those as the
 * viewer's local time and shift the clock by their offset.
 */
export function parseTs(value: string): Date {
  const naive =
    /^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}/.test(value) && !/([zZ]|[+-]\d{2}:?\d{2})$/.test(value)
  return new Date(naive ? `${value.trim().replace(' ', 'T')}Z` : value)
}

/** Local wall-clock time for a backend timestamp; '—' when unparseable. */
export function fmtClock(value: string): string {
  const d = parseTs(value)
  return Number.isNaN(d.getTime()) ? '—' : d.toLocaleTimeString()
}