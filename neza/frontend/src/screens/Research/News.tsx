import type { ResearchNews } from '../../lib/types'
import { Note } from './parts'

/**
 * Alpaca news stamps are UTC ISO strings ("2026-12-16T16:01:38Z"). The tab
 * shows the local date and HH:MM so a headline's age is readable at a glance.
 */
function when(iso: string | null): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso.slice(0, 16).replace('T', ' ')
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

export default function News({ feed }: { feed: ResearchNews }) {
  return (
    <div className="panel p-3">
      <div className="label mb-1">Latest headlines · {feed.symbol}</div>
      {feed.news.length === 0 ? (
        <div className="font-mono text-xs text-dim">
          No recent news returned for {feed.symbol}. Thinly covered or non-US listings often have none.
        </div>
      ) : (
        feed.news.map((n, i) => (
          <div
            key={`${n.date ?? 'n/a'}-${i}`}
            className="border-b border-edge py-1 last:border-0"
          >
            <div className="flex items-baseline gap-3 font-mono text-xs">
              <span className="w-24 shrink-0 text-dim">{when(n.date)}</span>
              <span className="w-24 shrink-0 truncate text-accent">{n.source ?? '—'}</span>
              {n.url ? (
                <a
                  href={n.url}
                  target="_blank"
                  rel="noreferrer"
                  className="min-w-0 flex-1 text-fg hover:text-live"
                >
                  {n.headline ?? n.url}
                </a>
              ) : (
                <span className="min-w-0 flex-1 text-fg">{n.headline ?? '—'}</span>
              )}
            </div>
            {n.summary && (
              <div className="mt-0.5 truncate pl-[7.5rem] font-mono text-[10px] text-dim" title={n.summary}>
                {n.summary}
              </div>
            )}
          </div>
        ))
      )}
      <Note>
        Per-symbol headlines from Alpaca's news feed (cached broker keys). Times shown in local time;
        links open on the publisher's site.
      </Note>
    </div>
  )
}
