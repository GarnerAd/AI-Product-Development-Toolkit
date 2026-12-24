import { useEffect, useState } from 'react'
import { api } from '../../lib/api'
import { fmtNum, fmtPct, signOf, type Sign } from '../../lib/format'
import type { BrokerOrderView, BrokerPositionView } from '../../lib/types'

const COLOR: Record<Sign, string> = { pos: 'text-pos', neg: 'text-neg', flat: 'text-dim' }

const HEAD = 'px-2 py-1 text-left text-[9px] tracking-[0.15em] text-dim'
const CELL = 'num whitespace-nowrap px-2 py-1'

/** Orders that never reached the market should read as a warning, not a fill. */
function statusClass(status: string): string {
  if (status === 'filled') return 'text-pos'
  if (status === 'canceled' || status === 'rejected' || status === 'expired') return 'text-warn'
  if (status === 'accepted' || status === 'new' || status === 'partially_filled') return 'text-accent'
  return 'text-dim'
}

/** Orders the broker will still act on; anything else is final. */
const OPEN_STATUSES = new Set(['accepted', 'new', 'partially_filled', 'pending_new', 'held'])

function stamp(iso: string | null): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso.slice(0, 19)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

/**
 * The real Alpaca book: open positions marked to live prices, plus the order
 * history Alpaca actually recorded (including canceled and rejected attempts,
 * which is where the interesting failures live).
 */
export default function Book() {
  const [positions, setPositions] = useState<BrokerPositionView[]>([])
  const [orders, setOrders] = useState<BrokerOrderView[]>([])
  const [error, setError] = useState<string | null>(null)
  const [loaded, setLoaded] = useState(false)
  // Bumped after a cancel so the table refreshes immediately instead of
  // waiting for the next 5s poll.
  const [nonce, setNonce] = useState(0)
  const [cancelError, setCancelError] = useState<string | null>(null)

  async function cancel(orderId: string) {
    setCancelError(null)
    try {
      await api.cancelOrder(orderId)
      setNonce((n) => n + 1)
    } catch (e) {
      setCancelError(String(e))
    }
  }

  useEffect(() => {
    let alive = true
    const load = () => {
      api
        .brokerPositions()
        .then((p) => {
          if (!alive) return
          setPositions(p)
          setError(null)
          setLoaded(true)
        })
        .catch((e) => {
          if (!alive) return
          setError(String(e))
          setLoaded(true)
        })
      api
        .brokerOrders('all', 25)
        .then((o) => alive && setOrders(o))
        .catch(() => {})
    }
    load()
    const id = window.setInterval(load, 5000)
    return () => {
      alive = false
      window.clearInterval(id)
    }
  }, [nonce])

  const totalPl = positions.reduce((sum, p) => sum + p.unrealized_pl, 0)

  return (
    <div className="grid gap-3">
      {error && <div className="panel p-3 font-mono text-xs text-neg">{error}</div>}
      {cancelError && (
        <div className="panel p-3 font-mono text-xs text-neg">Cancel failed: {cancelError}</div>
      )}

      <section className="panel overflow-hidden">
        <div className="flex items-center justify-between border-b border-edge px-2 py-1">
          <span className="text-[10px] tracking-[0.2em] text-dim">POSITIONS</span>
          <span className={`num text-[10px] ${COLOR[signOf(totalPl)]}`}>
            OPEN P/L {fmtNum(totalPl, 2)}
          </span>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full border-collapse font-mono text-[11px]">
            <thead>
              <tr className="border-b border-edge">
                {['SYMBOL', 'QTY', 'AVG', 'LAST', 'MKT VAL', 'P/L', 'P/L %', 'SRC'].map((h) => (
                  <th key={h} className={HEAD}>
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {positions.length === 0 && (
                <tr>
                  <td colSpan={8} className="px-2 py-3 text-[10px] text-dim">
                    {loaded ? 'NO OPEN POSITIONS' : 'LOADING …'}
                  </td>
                </tr>
              )}
              {positions.map((p) => (
                <tr key={p.symbol} className="border-b border-edge/40 hover:bg-panel2">
                  <td className={`${CELL} text-fg`}>{p.symbol}</td>
                  <td className={CELL}>{fmtNum(p.quantity, 6)}</td>
                  <td className={CELL}>{fmtNum(p.avg_entry_price, 2)}</td>
                  <td className={CELL}>{fmtNum(p.last_price, 2)}</td>
                  <td className={CELL}>{fmtNum(p.market_value, 2)}</td>
                  <td className={`${CELL} ${COLOR[signOf(p.unrealized_pl)]}`}>
                    {fmtNum(p.unrealized_pl, 2)}
                  </td>
                  <td className={`${CELL} ${COLOR[signOf(p.unrealized_pl_pct)]}`}>
                    {fmtPct(p.unrealized_pl_pct)}
                  </td>
                  <td
                    className={`${CELL} text-[9px] ${
                      p.price_source === 'live' ? 'text-live' : 'text-dim'
                    }`}
                  >
                    {p.price_source === 'live' ? 'LIVE' : 'BROKER'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <section className="panel overflow-hidden">
        <div className="border-b border-edge px-2 py-1">
          <span className="text-[10px] tracking-[0.2em] text-dim">ORDER HISTORY</span>
        </div>
        <div className="max-h-[45vh] overflow-auto">
          <table className="w-full border-collapse font-mono text-[11px]">
            <thead>
              <tr className="sticky top-0 border-b border-edge bg-panel">
                {['TIME', 'SYMBOL', 'SIDE', 'QTY', 'FILLED', 'TYPE', 'STATUS', 'AVG PX', ''].map((h) => (
                  <th key={h} className={HEAD}>
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {orders.length === 0 && (
                <tr>
                  <td colSpan={9} className="px-2 py-3 text-[10px] text-dim">
                    NO ORDERS RECORDED
                  </td>
                </tr>
              )}
              {orders.map((o) => (
                <tr key={o.id} className="border-b border-edge/40 hover:bg-panel2">
                  <td className={`${CELL} text-dim`}>{stamp(o.submitted_at)}</td>
                  <td className={`${CELL} text-fg`}>{o.symbol}</td>
                  <td className={`${CELL} ${o.side === 'buy' ? 'text-pos' : 'text-neg'}`}>
                    {o.side.toUpperCase()}
                  </td>
                  <td className={CELL}>{fmtNum(o.quantity, 6)}</td>
                  <td className={CELL}>{fmtNum(o.filled_quantity, 6)}</td>
                  <td className={`${CELL} text-dim`}>{o.type.toUpperCase()}</td>
                  <td className={`${CELL} ${statusClass(o.status)}`}>{o.status.toUpperCase()}</td>
                  <td className={CELL}>
                    {o.filled_avg_price != null ? fmtNum(o.filled_avg_price, 2) : '—'}
                  </td>
                  <td className="px-2 py-1">
                    {OPEN_STATUSES.has(o.status) && (
                      <button
                        type="button"
                        onClick={() => cancel(o.id)}
                        className="btn border-neg px-1 py-0 text-[9px] text-neg"
                        title="Cancel this order at the broker"
                      >
                        CANCEL
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
    </div>
  )
}
