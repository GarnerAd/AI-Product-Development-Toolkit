import { useState } from 'react'
import { api } from '../../lib/api'
import { fmtNum } from '../../lib/format'
import type { BrokerPositionView, PlaceOrderOutcome, TickerChip } from '../../lib/types'

const STATUS_COLOR: Record<string, string> = {
  filled: 'text-pos',
  partial: 'text-accent',
  accepted: 'text-accent',
  rejected: 'text-neg',
}

const FIELD = 'w-20 border border-edge bg-void px-1 py-0.5 text-right text-fg outline-none focus:border-live'

/**
 * Manual order ticket.
 *
 * Two-step by design: the first send returns either an outright block or a list
 * of warnings that must be explicitly overridden. In LIVE mode the server turns
 * those warnings into blocks, so the override button never appears.
 */
export default function TradeTicket({
  chip,
  position,
  onPlaced,
}: {
  chip: TickerChip
  position: BrokerPositionView | null
  onPlaced?: () => void
}) {
  const isCrypto = chip.symbol.includes('/')
  const [side, setSide] = useState<'buy' | 'sell'>('buy')
  const [qty, setQty] = useState('1')
  const [orderType, setOrderType] = useState<'market' | 'limit'>('market')
  const [limitPrice, setLimitPrice] = useState('')
  const [stopLoss, setStopLoss] = useState('')
  const [pending, setPending] = useState(false)
  const [outcome, setOutcome] = useState<PlaceOrderOutcome | null>(null)
  const [error, setError] = useState<string | null>(null)

  const quantity = Number(qty) || 0
  const reference = orderType === 'limit' ? Number(limitPrice) || 0 : chip.price
  const estimated = quantity * reference

  async function submit(override: boolean) {
    setPending(true)
    setError(null)
    try {
      const result = await api.placeOrder({
        symbol: chip.symbol,
        side,
        quantity,
        order_type: orderType,
        limit_price: orderType === 'limit' ? Number(limitPrice) || null : null,
        // Crypto venues only accept gtc; the server enforces this too.
        time_in_force: isCrypto ? 'gtc' : 'day',
        stop_loss: stopLoss ? Number(stopLoss) : null,
        override,
      })
      setOutcome(result)
      if (result.status === 'submitted') onPlaced?.()
    } catch (e) {
      setError(String(e))
    } finally {
      setPending(false)
    }
  }

  const sideButton = (value: 'buy' | 'sell', label: string) => (
    <button
      key={value}
      type="button"
      onClick={() => {
        setSide(value)
        setOutcome(null)
      }}
      className={`btn text-[10px] ${
        side === value
          ? value === 'buy'
            ? 'border-pos text-pos'
            : 'border-neg text-neg'
          : 'text-dim'
      }`}
    >
      {label}
    </button>
  )

  return (
    <div className="border-t border-edge px-3 py-2">
      <div className="mb-2 flex items-center justify-between">
        <span className="text-[9px] tracking-[0.2em] text-dim">ORDER TICKET</span>
        <span className="font-mono text-[9px] text-dim">
          {isCrypto ? 'crypto · gtc' : 'equity · day'} · manual orders are not risk-managed by the bot
        </span>
      </div>

      <div className="flex flex-wrap items-end gap-2 font-mono text-[11px]">
        <div className="flex gap-1">
          {sideButton('buy', 'BUY')}
          {sideButton('sell', 'SELL')}
        </div>

        <label className="flex items-center gap-1">
          <span className="text-dim">QTY</span>
          <input
            className={FIELD}
            value={qty}
            onChange={(e) => setQty(e.target.value)}
            inputMode="decimal"
            spellCheck={false}
          />
        </label>

        {side === 'sell' && position && (
          <button
            type="button"
            className="btn text-[10px]"
            onClick={() => setQty(String(position.quantity))}
            title="Sell the whole position"
          >
            MAX
          </button>
        )}

        <div className="flex gap-1">
          {(['market', 'limit'] as const).map((t) => (
            <button
              key={t}
              type="button"
              onClick={() => setOrderType(t)}
              className={`btn text-[10px] ${orderType === t ? 'border-accent text-accent' : 'text-dim'}`}
            >
              {t.toUpperCase()}
            </button>
          ))}
        </div>

        {orderType === 'limit' && (
          <label className="flex items-center gap-1">
            <span className="text-dim">PX</span>
            <input
              className={FIELD}
              value={limitPrice}
              onChange={(e) => setLimitPrice(e.target.value)}
              inputMode="decimal"
              placeholder={String(chip.price)}
              spellCheck={false}
            />
          </label>
        )}

        {!isCrypto && (
          <label className="flex items-center gap-1">
            <span className="text-dim">STOP</span>
            <input
              className={FIELD}
              value={stopLoss}
              onChange={(e) => setStopLoss(e.target.value)}
              inputMode="decimal"
              placeholder="optional"
              spellCheck={false}
            />
          </label>
        )}

        <div className="ml-auto flex items-center gap-3">
          <span className="text-dim">
            EST <span className="text-fg">{fmtNum(estimated, 2)}</span>
          </span>
          <button
            type="button"
            disabled={pending || quantity <= 0}
            onClick={() => submit(false)}
            className={`btn text-[10px] ${
              side === 'buy' ? 'border-pos text-pos' : 'border-neg text-neg'
            } disabled:opacity-40`}
          >
            {pending ? 'SENDING …' : `${side.toUpperCase()} ${chip.symbol}`}
          </button>
        </div>
      </div>

      {error && <div className="mt-2 font-mono text-[10px] text-neg">{error}</div>}

      {outcome && outcome.blockers.length > 0 && (
        <ul className="mt-2 space-y-1">
          {outcome.blockers.map((b) => (
            <li key={b} className="font-mono text-[10px] text-neg">
              ✗ {b}
            </li>
          ))}
        </ul>
      )}

      {outcome && outcome.status === 'needs_confirmation' && (
        <div className="mt-2 border border-warn/40 bg-warn/5 p-2">
          <div className="mb-1 text-[9px] tracking-[0.15em] text-warn">
            WARNINGS · NOT SENT YET
          </div>
          <ul className="space-y-1">
            {outcome.warnings.map((w) => (
              <li key={w} className="font-mono text-[10px] text-warn">
                ! {w}
              </li>
            ))}
          </ul>
          <button
            type="button"
            disabled={pending}
            onClick={() => submit(true)}
            className="btn mt-2 border-warn text-[10px] text-warn disabled:opacity-40"
          >
            OVERRIDE &amp; SEND
          </button>
        </div>
      )}

      {outcome?.fill && (
        <div className="mt-2 font-mono text-[10px]">
          <span className={STATUS_COLOR[outcome.fill.status] ?? 'text-fg'}>
            {outcome.fill.status.toUpperCase()}
          </span>{' '}
          <span className="text-dim">
            {outcome.fill.symbol} {outcome.fill.side} {fmtNum(outcome.fill.quantity, 6)} @{' '}
            {fmtNum(outcome.fill.fill_price, 2)}
          </span>{' '}
          {outcome.fill.reason && <span className="text-warn">— {outcome.fill.reason}</span>}
          {outcome.overridden && <span className="text-dim"> · sent with override</span>}
        </div>
      )}
    </div>
  )
}
