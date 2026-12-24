import { useEffect, useState } from 'react'
import LiveValue from '../../components/LiveValue'
import { fmtAge, fmtNum, fmtPct, signOf, STALE_SECONDS } from '../../lib/format'
import type { BrokerPositionView, TickerChip } from '../../lib/types'
import SymbolFocus from './SymbolFocus'

const COLOR = { pos: 'text-pos', neg: 'text-neg', flat: 'text-dim' } as const
const ARROW = { pos: '▲', neg: '▼', flat: '·' } as const

/** Cells shown at once, and how long each window holds before advancing. */
const VISIBLE = 5
const ROTATE_MS = 6000

/**
 * Rotating ticker tape for the instruments on the live Alpaca feeds.
 *
 * Equity chips come from the IEX trade stream (US hours only); crypto pairs are
 * polled, because Alpaca Basic allows a single market-data WebSocket and the
 * equity stream holds it. Indices, FX and commodities come from daily provider
 * data and live in their own panels rather than looking equally live.
 *
 * The window advances on a timer, but stops the moment the pointer enters the
 * tape: a cell that slides out from under the cursor is impossible to click.
 * Clicking a cell opens its detail panel, which also pins the rotation.
 */
export default function LiveTape({
  chips,
  positions = [],
}: {
  chips: TickerChip[]
  positions?: BrokerPositionView[]
}) {
  const [offset, setOffset] = useState(0)
  const [hovering, setHovering] = useState(false)
  const [selected, setSelected] = useState<string | null>(null)

  const rotating = chips.length > VISIBLE
  const paused = !rotating || hovering || selected !== null

  useEffect(() => {
    if (paused) return
    const id = window.setInterval(() => setOffset((o) => o + 1), ROTATE_MS)
    return () => window.clearInterval(id)
  }, [paused])

  if (!chips.length) {
    return (
      <div className="panel px-3 py-2 font-mono text-xs text-dim">LIVE TAPE · waiting for stream …</div>
    )
  }

  const visible = rotating
    ? Array.from({ length: VISIBLE }, (_, i) => chips[(offset + i) % chips.length])
    : chips

  // A symbol can disappear from the payload (stream restart); never render a
  // focus panel for a chip that no longer exists.
  const focused = selected ? (chips.find((c) => c.symbol === selected) ?? null) : null
  const focusedPosition = focused
    ? (positions.find((p) => p.symbol === focused.symbol) ?? null)
    : null
  const windowStart = rotating ? (offset % chips.length) + 1 : 1
  const page = rotating ? Math.floor((offset % chips.length) / VISIBLE) + 1 : 1
  const pages = rotating ? Math.ceil(chips.length / VISIBLE) : 1

  return (
    <div className="panel">
      <div className="flex items-center justify-between px-3 py-2">
        <div className="label">Live Tape · Alpaca IEX + Crypto</div>
        <div className="flex items-center gap-3 font-mono text-[10px] text-dim">
          <span>{chips.length} INSTRUMENTS</span>
          {rotating && (
            <span className={paused ? 'text-warn' : 'text-live'}>
              {paused ? 'PAUSED' : 'ROTATING'}
            </span>
          )}
          {rotating && (
            <span title={`Showing from ${windowStart} of ${chips.length}`}>
              {page}/{pages}
            </span>
          )}
        </div>
      </div>

      <div
        className="grid grid-cols-2 border-t border-edge sm:grid-cols-3 xl:grid-cols-5"
        onMouseEnter={() => setHovering(true)}
        onMouseLeave={() => setHovering(false)}
      >
        {visible.map((c) => {
          const sign = signOf(c.change_pct)
          const age = c.as_of != null ? Date.now() / 1000 - c.as_of : null
          const stale = age != null && age > STALE_SECONDS
          const isSelected = selected === c.symbol
          return (
            <button
              key={c.symbol}
              type="button"
              onClick={() => setSelected((cur) => (cur === c.symbol ? null : c.symbol))}
              aria-pressed={isSelected}
              title={`${c.name} — open detail`}
              className={`border-b border-r border-edge px-3 py-2 text-left transition-colors hover:bg-panel2 ${
                isSelected ? 'bg-panel2 ring-1 ring-inset ring-live' : ''
              }`}
            >
              <div className="flex items-baseline justify-between gap-2">
                <span className="font-mono text-xs font-semibold tracking-wide text-fg">
                  {c.symbol}
                </span>
                {stale && (
                  <span
                    className="font-mono text-[9px] tracking-wider text-warn"
                    title={`Last quote ${fmtAge(age)} old — not a live print`}
                  >
                    DLY {fmtAge(age)}
                  </span>
                )}
              </div>
              <LiveValue
                value={c.price}
                format={(n) => fmtNum(n, c.price < 10 ? 4 : 2)}
                className="block text-right text-lg text-fg"
              />
              <div className={`num text-right text-[11px] ${COLOR[sign]}`}>
                {ARROW[sign]} {fmtPct(c.change_pct)}
              </div>
            </button>
          )
        })}
      </div>

      {focused && (
        <SymbolFocus
          chip={focused}
          position={focusedPosition}
          onClose={() => setSelected(null)}
        />
      )}
    </div>
  )
}
