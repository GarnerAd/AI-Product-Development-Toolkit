import LiveValue from './LiveValue'
import { fmtNum, fmtPct, signOf, type Sign } from '../lib/format'
import type { BrokerAccountView } from '../lib/types'

const COLOR: Record<Sign, string> = {
  pos: 'text-pos',
  neg: 'text-neg',
  flat: 'text-dim',
}

/**
 * Live broker account readout: equity, day P/L, cash, buying power.
 *
 * Equity is the one number that genuinely moves tick to tick, so it flashes via
 * LiveValue. The STALE badge appears when the server could not mark every
 * position to a streamed price and fell back to the broker's own valuation —
 * better to say so than to imply the figure is live when it is not.
 */
export default function AccountStrip({ account }: { account: BrokerAccountView | null }) {
  if (!account) return null

  const day = account.day_pl
  return (
    <div className="num flex shrink-0 items-center gap-3 border-l border-edge px-3 text-[11px]">
      <span className="text-dim">EQUITY</span>
      <LiveValue
        value={account.equity}
        format={(n) => `$${fmtNum(n, 2)}`}
        className="font-semibold text-fg"
      />
      {day != null && (
        <span className={`flex items-center gap-1 ${COLOR[signOf(day)]}`}>
          <span>{fmtNum(day, 2)}</span>
          {account.day_pl_pct != null && <span>({fmtPct(account.day_pl_pct)})</span>}
        </span>
      )}
      <span className="text-dim">CASH</span>
      <span className="text-fg">{fmtNum(account.cash, 2)}</span>
      <span className="text-dim">BP</span>
      <span className="text-fg">{fmtNum(account.buying_power, 2)}</span>
      {account.source === 'broker' && (
        <span
          className="border border-edge px-1 text-[9px] tracking-wider text-dim"
          title="Broker valuation — not every position has a live print yet"
        >
          STALE
        </span>
      )}
    </div>
  )
}
