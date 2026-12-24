import type { ResearchFilings } from '../../lib/types'
import { Note } from './parts'

export default function Filings({ fil }: { fil: ResearchFilings }) {
  return (
    <div className="panel p-3">
      <div className="label mb-1">SEC filings</div>
      {fil.filings.length === 0 ? (
        <div className="font-mono text-xs text-dim">
          No SEC filings returned for {fil.symbol}. Non-US listings and ETFs usually have none.
        </div>
      ) : (
        fil.filings.map((f, i) => (
          <div
            key={`${f.date ?? 'n/a'}-${i}`}
            className="flex items-baseline gap-3 border-b border-edge py-1 font-mono text-xs last:border-0"
          >
            <span className="w-20 shrink-0 text-dim">{f.date ?? '—'}</span>
            <span className="w-12 shrink-0 text-accent">{f.form ?? '—'}</span>
            {f.url ? (
              <a href={f.url} target="_blank" rel="noreferrer" className="min-w-0 flex-1 truncate text-fg hover:text-live">
                {f.title ?? f.url}
              </a>
            ) : (
              <span className="min-w-0 flex-1 truncate text-fg">{f.title ?? '—'}</span>
            )}
          </div>
        ))
      )}
      <Note>
        Latest {fil.filings.length} filings from yfinance's SEC feed; links open on EDGAR.
      </Note>
    </div>
  )
}
