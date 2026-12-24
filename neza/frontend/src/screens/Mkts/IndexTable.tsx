import type { IndexQuote } from '../../lib/types'
import Delta from '../../components/Delta'
import { fmtNum } from '../../lib/format'
import { QUOTE_GRID } from './columns'

export default function IndexTable({ indices }: { indices: IndexQuote[] }) {
  return (
    <div className="panel">
      <div className="max-h-72 overflow-y-auto">
        <div className={`${QUOTE_GRID} sticky top-0 z-10 bg-panel py-2 font-mono text-xs`}>
          <div className="label">Index</div>
          <div className="label text-right">Level</div>
          <div className="label text-right">Chg</div>
        </div>
        {indices.map((r) => (
          <div
            key={r.symbol}
            className={`${QUOTE_GRID} border-t border-edge py-2 font-mono text-sm`}
          >
            <span className="truncate text-fg">{r.name}</span>
            <span className="num text-right text-fg">{fmtNum(r.value, 2)}</span>
            <span className="text-right">
              <Delta value={r.change} unit={r.unit === 'bps' ? 'bps' : 'pct'} />
            </span>
          </div>
        ))}
      </div>
    </div>
  )
}