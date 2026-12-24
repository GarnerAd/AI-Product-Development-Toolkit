import type { ReactNode } from 'react'
import LiveValue from '../../components/LiveValue'
import { fmtAge, fmtNum, fmtPct, signOf, STALE_SECONDS, type Sign } from '../../lib/format'
import type { BrokerPositionView, TickerChip } from '../../lib/types'
import TradeTicket from './TradeTicket'

const COLOR: Record<Sign, string> = { pos: 'text-pos', neg: 'text-neg', flat: 'text-dim' }

function Stat({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div>
      <div className="text-[9px] tracking-[0.15em] text-dim">{label}</div>
      <div className="num mt-0.5 font-mono text-xs text-fg">{children}</div>
    </div>
  )
}

/**
 * Drill-in for a single tape symbol: the quote, how old it is, where it comes
 * from, and your position in it if you hold one.
 *
 * Order entry lands here in the next phase; nothing in this panel sends orders.
 */
export default function SymbolFocus({
  chip,
  position,
  onClose,
}: {
  chip: TickerChip
  position: BrokerPositionView | null
  onClose: () => void
}) {
  const sign = signOf(chip.change_pct)
  const age = chip.as_of != null ? Date.now() / 1000 - chip.as_of : null
  const stale = age != null && age > STALE_SECONDS
  const isCrypto = chip.symbol.includes('/')
  const venue = isCrypto ? 'CRYPTO · REST POLL' : 'EQUITY · IEX'

  return (
    <div className="border-t border-edge bg-panel2/60">
      <div className="flex items-center justify-between border-b border-edge px-3 py-1.5">
        <div className="flex items-baseline gap-3">
          <span className="font-mono text-sm font-bold tracking-wider text-fg">{chip.symbol}</span>
          <span className="font-mono text-[11px] text-dim">{chip.name}</span>
          <span className="font-mono text-[9px] tracking-[0.15em] text-accent">{venue}</span>
        </div>
        <button onClick={onClose} className="btn text-[10px]" aria-label="Close symbol detail">
          CLOSE ×
        </button>
      </div>

      <div className="grid grid-cols-2 gap-3 px-3 py-2 lg:grid-cols-4">
        <div>
          <div className="text-[9px] tracking-[0.15em] text-dim">LAST</div>
          <LiveValue
            value={chip.price}
            format={(n) => fmtNum(n, chip.price < 10 ? 4 : 2)}
            className="block text-left text-xl text-fg"
          />
          <div className={`num text-[11px] ${COLOR[sign]}`}>{fmtPct(chip.change_pct)}</div>
        </div>

        <Stat label="QUOTE">
          {age == null ? (
            <span className="text-dim">daily close only</span>
          ) : stale ? (
            <span className="text-warn">STALE · {fmtAge(age)}</span>
          ) : (
            <span className="text-live">LIVE · {fmtAge(age)}</span>
          )}
        </Stat>

        <Stat label="POSITION">
          {position ? (
            <>
              {fmtNum(position.quantity, 6)} @ {fmtNum(position.avg_entry_price, 2)}
            </>
          ) : (
            <span className="text-dim">flat</span>
          )}
        </Stat>

        <Stat label="OPEN P/L">
          {position ? (
            <span className={COLOR[signOf(position.unrealized_pl)]}>
              {fmtNum(position.unrealized_pl, 2)} ({fmtPct(position.unrealized_pl_pct)})
            </span>
          ) : (
            <span className="text-dim">—</span>
          )}
        </Stat>
      </div>

      <TradeTicket chip={chip} position={position} />
    </div>
  )
}
