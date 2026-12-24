import type { ResearchRelationships } from '../../lib/types'
import { Note } from './parts'

export default function Relationships({ rel }: { rel: ResearchRelationships }) {
  return (
    <div className="panel p-3">
      <div className="label mb-1">Return correlation · last {rel.window ?? 60} sessions</div>
      {rel.peers.length === 0 && (
        <div className="font-mono text-xs text-dim">No comparable series returned for {rel.symbol}.</div>
      )}
      {rel.peers.map((p) => {
        const w = Math.abs(p.corr) * 50
        const style = p.corr >= 0 ? { left: '50%', width: `${w}%` } : { left: `${50 - w}%`, width: `${w}%` }
        return (
          <div
            key={p.symbol}
            className="flex items-center gap-2 border-b border-edge py-1 font-mono text-xs last:border-0"
          >
            <span className="w-16 text-fg">{p.symbol}</span>
            <span className="w-24 truncate text-dim">{p.sector ?? '—'}</span>
            <span className={`w-20 ${p.kind === 'sector_etf' ? 'text-accent' : 'text-dim'}`}>
              {p.kind === 'sector_etf' ? 'sector ETF' : 'peer'}
            </span>
            <span className="relative h-1.5 flex-1 bg-panel2">
              <span className={`absolute top-0 h-1.5 ${p.corr >= 0 ? 'bg-pos' : 'bg-neg'}`} style={style} />
            </span>
            <span className="w-12 text-right text-fg">{p.corr.toFixed(2)}</span>
          </div>
        )
      })}
      <Note>
        Co-movement of daily returns against the app universe (16 names) and five sector ETFs — price
        correlation, not supply-chain or ownership links. Ranked by absolute correlation.
      </Note>
    </div>
  )
}
