import { useMemo, useState } from 'react'
import { api } from '../lib/api'
import type { NewsItem, ResearchNews } from '../lib/types'

type SentimentKind = 'bull' | 'neutral' | 'bear'

function sentimentOf(p: number | null | undefined): SentimentKind | null {
  if (p == null) return null
  if (p >= 0.15) return 'bull'
  if (p <= -0.15) return 'bear'
  return 'neutral'
}

function SentimentBadge({ p }: { p: number | null | undefined }) {
  const kind = sentimentOf(p)
  if (!kind) return <span className="shrink-0 font-mono text-[10px] text-dim">—</span>
  const cls = kind === 'bull' ? 'text-pos' : kind === 'bear' ? 'text-neg' : 'text-dim'
  const glyph = kind === 'bull' ? '▲' : kind === 'bear' ? '▼' : '·'
  return (
    <span className={`shrink-0 font-mono text-[10px] ${cls}`} title={`sentiment ${p?.toFixed(2) ?? 'n/a'}`}>
      {glyph} {p?.toFixed(2) ?? ''}
    </span>
  )
}

function WireRow({ n }: { n: NewsItem }) {
  const open = () => {
    if (n.link) window.open(n.link, '_blank', 'noopener')
  }
  return (
    <div
      className={`panel flex items-baseline gap-3 p-3 ${n.link ? 'cursor-pointer transition-colors hover:border-live' : ''}`}
      onClick={open}
      title={n.link ? 'Open the article' : undefined}
    >
      <span className="shrink-0 font-mono text-[10px] text-live">{n.source}</span>
      <span className="flex-1 text-sm text-fg">{n.headline}</span>
      <SentimentBadge p={n.polarity} />
      <span className="shrink-0 font-mono text-[10px] text-dim">
        {new Date(n.ts * 1000).toLocaleTimeString()}
      </span>
    </div>
  )
}

function TickerNews() {
  const [input, setInput] = useState('')
  const [data, setData] = useState<ResearchNews | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)

  const go = (raw: string) => {
    const sym = raw.trim().toUpperCase()
    if (!sym) return
    setLoading(true)
    setErr(null)
    api
      .news(sym)
      .then(setData)
      .catch((e) => setErr(String(e)))
      .finally(() => setLoading(false))
  }

  return (
    <div>
      <div className="mb-3 flex gap-2">
        <input
          value={input}
          onChange={(e) => setInput(e.target.value.toUpperCase())}
          onKeyDown={(e) => {
            if (e.key === 'Enter') go(input)
          }}
          placeholder="TICKER — e.g. AAPL"
          spellCheck={false}
          className="border border-edge bg-panel2 px-2 py-1 font-mono text-xs text-fg placeholder:text-dim"
        />
        <button
          onClick={() => go(input)}
          className="border border-live px-3 py-1 text-[11px] uppercase tracking-widest text-live"
        >
          Fetch
        </button>
      </div>
      {err && <div className="panel mb-3 p-3 font-mono text-xs text-neg">{err}</div>}
      {loading && !data && <div className="font-mono text-xs text-dim">LOADING …</div>}
      {data && !data.error && (
        <div className="grid grid-cols-1 gap-2">
          {data.news.map((row, i) => (
            <a
              key={i}
              href={row.url ?? undefined}
              target="_blank"
              rel="noreferrer"
              className={`panel block p-3 ${row.url ? 'transition-colors hover:border-live' : ''}`}
            >
              <div className="flex items-baseline gap-3">
                <span className="shrink-0 font-mono text-[10px] text-live">{row.source ?? '—'}</span>
                <span className="flex-1 text-sm text-fg">{row.headline}</span>
                <SentimentBadge p={row.polarity} />
                <span className="shrink-0 font-mono text-[10px] text-dim">
                  {row.date ? new Date(row.date).toLocaleTimeString() : ''}
                </span>
              </div>
              {row.summary && (
                <div className="mt-1 line-clamp-2 font-mono text-[11px] text-dim">{row.summary}</div>
              )}
            </a>
          ))}
        </div>
      )}
      {data?.error && <div className="panel mb-3 p-3 font-mono text-xs text-neg">{data.error}</div>}
      {!loading && !err && !data && (
        <div className="font-mono text-xs text-dim">
          Enter a ticker to pull its headlines from Alpaca.
        </div>
      )}
    </div>
  )
}

type WireFilter = 'all' | SentimentKind

/**
 * Interactive news: clickable wire headlines (open the article), source +
 * sentiment + text filters, manual refresh, and a per-ticker Alpaca news tab.
 * The wire list is fetched and polled by the shell (App) and shared with the
 * status-bar ticker; everything else is local to this screen.
 */
export default function News({
  items,
  error,
  onRefresh,
}: {
  items: NewsItem[]
  error: string | null
  onRefresh?: () => void
}) {
  const [tab, setTab] = useState<'wire' | 'ticker'>('wire')
  const [query, setQuery] = useState('')
  const [source, setSource] = useState('ALL')
  const [sent, setSent] = useState<WireFilter>('all')

  const sources = useMemo(
    () => ['ALL', ...Array.from(new Set(items.map((n) => n.source)))],
    [items],
  )

  const filtered = items.filter((n) => {
    if (source !== 'ALL' && n.source !== source) return false
    if (query && !n.headline.toLowerCase().includes(query.toLowerCase())) return false
    if (sent !== 'all' && sentimentOf(n.polarity) !== sent) return false
    return true
  })

  const tabBtn = (id: 'wire' | 'ticker', label: string) => (
    <button
      onClick={() => setTab(id)}
      className={`border px-3 py-1 text-[11px] uppercase tracking-widest ${
        tab === id ? 'border-live text-live' : 'border-edge text-dim hover:text-fg'
      }`}
    >
      {label}
    </button>
  )

  return (
    <div className="flex h-full flex-col p-4">
      <div className="mb-3 flex items-center justify-between">
        <div className="label">{tab === 'wire' ? 'News Wire' : 'Ticker News'}</div>
        <div className="flex items-center gap-2">
          {tabBtn('wire', 'Wire')}
          {tabBtn('ticker', 'Ticker')}
        </div>
      </div>

      {tab === 'wire' ? (
        <>
          <div className="mb-3 flex flex-wrap items-center gap-2">
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="FILTER HEADLINES …"
              spellCheck={false}
              className="border border-edge bg-panel2 px-2 py-1 font-mono text-xs text-fg placeholder:text-dim"
            />
            {sources.map((s) => (
              <button
                key={s}
                onClick={() => setSource(s)}
                className={`border px-2 py-1 font-mono text-[10px] ${
                  source === s ? 'border-live text-live' : 'border-edge text-dim hover:text-fg'
                }`}
              >
                {s}
              </button>
            ))}
            <span className="mx-1 font-mono text-[10px] text-dim">SENTIMENT</span>
            {(
              [
                ['all', 'ALL'],
                ['bull', '▲ BULL'],
                ['neutral', '· NEUTRAL'],
                ['bear', '▼ BEAR'],
              ] as const
            ).map(([value, label]) => (
              <button
                key={value}
                onClick={() => setSent(value)}
                className={`border px-2 py-1 font-mono text-[10px] ${
                  sent === value ? 'border-live text-live' : 'border-edge text-dim hover:text-fg'
                }`}
              >
                {label}
              </button>
            ))}
            {onRefresh && (
              <button
                onClick={onRefresh}
                className="ml-auto border border-edge px-2 py-1 font-mono text-[10px] text-dim hover:border-live hover:text-live"
                title="Refetch the wire now"
              >
                REFRESH
              </button>
            )}
          </div>
          {error && <div className="panel mb-3 p-3 font-mono text-xs text-neg">{error}</div>}
          <div className="grid flex-1 grid-cols-1 content-start gap-2 overflow-auto">
            {filtered.map((n, i) => (
              <WireRow key={i} n={n} />
            ))}
            {!filtered.length && !error && (
              <div className="font-mono text-xs text-dim">
                {items.length ? 'NO MATCHES FOR THE FILTERS' : 'LOADING …'}
              </div>
            )}
          </div>
        </>
      ) : (
        <div className="overflow-auto">
          <TickerNews />
        </div>
      )}
    </div>
  )
}