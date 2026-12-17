import { fmtNum, fmtPct, parseTs, signOf, type Sign } from '../../lib/format'
import type { TradePnlResult, TradePnlRow } from '../../lib/types'

const TONE: Record<Sign, string> = { pos: 'text-pos', neg: 'text-neg', flat: 'text-dim' }

/** Signed dollars: "+$12.50" / "-$3.40" / "$0.00". */
function usd(n: number): string {
  const sign = n > 0 ? '+' : n < 0 ? '-' : ''
  return `${sign}$${fmtNum(Math.abs(n), 2)}`
}

/** Crypto quotes carry sub-cent precision; equities only need cents. */
function px(n: number): string {
  return fmtNum(n, n >= 100 ? 2 : n >= 1 ? 3 : 5)
}

function qty(n: number): string {
  return fmtNum(n, n >= 1 ? 4 : 6)
}

/** Compact local stamp (MM-DD HH:MM) for the closed-at column. */
function stamp(value: string | null): string {
  if (!value) return '—'
  const d = parseTs(value)
  if (Number.isNaN(d.getTime())) return '—'
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

/** Days are the usual holding period; intraday trades read better in hours. */
function heldFor(days: number): string {
  return days >= 1 ? `${fmtNum(days, 1)}d` : `${fmtNum(days * 24, 1)}h`
}

function Tile({
  label,
  value,
  sub,
  tone = 'text-fg',
}: {
  label: string
  value: string
  sub?: string
  tone?: string
}) {
  return (
    <div className="panel flex flex-col gap-1 p-3">
      <div className="label">{label}</div>
      <div className={`num text-2xl ${tone}`}>{value}</div>
      {sub && <div className="font-mono text-[10px] text-dim">{sub}</div>}
    </div>
  )
}

/**
 * The cells of one closed trade, shared by the full table and the Overview
 * digest so the two can never disagree about what a trade made or lost.
 */
function ClosedCells({ t, held = false }: { t: TradePnlRow; held?: boolean }) {
  const tone = TONE[signOf(t.pnl ?? 0)]
  const partial = !t.basis_missing && t.matched_quantity < t.quantity - 1e-9
  return (
    <>
      <td className="px-3 py-1.5 text-dim">{stamp(t.closed_at)}</td>
      <td className="px-3 py-1.5">{t.symbol}</td>
      <td className="px-3 py-1.5 text-right">{qty(t.quantity)}</td>
      <td className="px-3 py-1.5 text-right">
        {t.entry_price != null ? px(t.entry_price) : '—'}
      </td>
      <td className="px-3 py-1.5 text-right">{px(t.exit_price)}</td>
      <td className={`px-3 py-1.5 text-right ${t.basis_missing ? 'text-warn' : tone}`}>
        {t.pnl != null ? (
          <span
            title={
              partial
                ? `matched ${qty(t.matched_quantity)} of ${qty(t.quantity)} — the rest has no cost basis`
                : undefined
            }
          >
            {partial ? '~' : ''}
            {usd(t.pnl)}
          </span>
        ) : (
          <span title="no matching buy in the replayed history — cost basis unknown">
            unknown
          </span>
        )}
      </td>
      <td className={`px-3 py-1.5 text-right ${t.basis_missing ? 'text-warn' : tone}`}>
        {t.pnl_pct != null ? fmtPct(t.pnl_pct) : '—'}
      </td>
      {held && (
        <td className="px-3 py-1.5 text-right text-dim">
          {t.holding_days != null ? heldFor(t.holding_days) : '—'}
        </td>
      )}
    </>
  )
}

/**
 * Compact digest for the Overview tab: totals plus the latest closed trades,
 * so what each trade made is visible without leaving the default view.
 */
export function TradePnlDigest({
  data,
  onOpen,
}: {
  data: TradePnlResult | null
  onOpen: () => void
}) {
  if (!data || data.empty) return null
  const s = data.summary
  const recent = data.closed.slice(0, 6)
  return (
    <div className="panel p-3 xl:col-span-3">
      <div className="mb-2 flex flex-wrap items-baseline gap-3">
        <span className="label">Per-trade P&amp;L · realised</span>
        <span className="font-mono text-[11px] text-pos">profit {usd(s.realized_profit)}</span>
        <span className="font-mono text-[11px] text-neg">loss {usd(s.realized_loss)}</span>
        <span className={`font-mono text-[11px] ${TONE[signOf(s.realized_total)]}`}>
          net {usd(s.realized_total)}
        </span>
        <span className="font-mono text-[11px] text-dim">
          {s.winners}W · {s.losers}L
        </span>
        <button
          onClick={onOpen}
          className="ml-auto border border-edge px-2 text-[10px] text-dim hover:text-fg"
        >
          All trades →
        </button>
      </div>
      <table className="w-full font-mono text-xs">
        <thead>
          <tr className="border-b border-edge text-dim">
            <th className="px-3 py-1 text-left font-medium">Closed</th>
            <th className="px-3 py-1 text-left font-medium">Symbol</th>
            <th className="px-3 py-1 text-right font-medium">Qty</th>
            <th className="px-3 py-1 text-right font-medium">Entry</th>
            <th className="px-3 py-1 text-right font-medium">Exit</th>
            <th className="px-3 py-1 text-right font-medium">P&amp;L</th>
            <th className="px-3 py-1 text-right font-medium">P&amp;L %</th>
          </tr>
        </thead>
        <tbody>
          {recent.map((t, i) => (
            <tr key={t.order_id ?? i} className="border-b border-edge text-fg">
              <ClosedCells t={t} />
            </tr>
          ))}
          {!recent.length && (
            <tr>
              <td colSpan={7} className="px-3 py-2 text-dim">
                no closed trades yet
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  )
}

/**
 * Trade P&L: what each trade made and what each trade lost.
 *
 * Every closed trade is a sell fill matched FIFO against the cost lots it
 * closed; open positions are listed separately as unrealised so they are never
 * mistaken for banked profit.
 */
export default function TradePnl({ data }: { data: TradePnlResult | null }) {
  if (!data) return <div className="font-mono text-xs text-dim">LOADING …</div>
  if (data.empty) {
    return (
      <div className="panel p-4 font-mono text-xs text-dim">
        {data.note ?? data.error ?? 'No trade history to replay yet.'}
      </div>
    )
  }

  const s = data.summary
  const avgWinLoss =
    s.avg_win != null || s.avg_loss != null
      ? `${s.avg_win != null ? usd(s.avg_win) : '—'} / ${s.avg_loss != null ? usd(s.avg_loss) : '—'}`
      : '—'

  return (
    <div className="flex flex-col gap-3">
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
        <Tile
          label="Profit realised"
          value={usd(s.realized_profit)}
          sub={`${s.winners} winning trade${s.winners === 1 ? '' : 's'}`}
          tone="text-pos"
        />
        <Tile
          label="Loss realised"
          value={usd(s.realized_loss)}
          sub={`${s.losers} losing trade${s.losers === 1 ? '' : 's'}`}
          tone="text-neg"
        />
        <Tile
          label="Net realised"
          value={usd(s.realized_total)}
          sub={`${s.closed_count} closed trade${s.closed_count === 1 ? '' : 's'}`}
          tone={TONE[signOf(s.realized_total)]}
        />
        <Tile
          label="Win rate"
          value={s.win_rate != null ? `${(s.win_rate * 100).toFixed(0)}%` : '—'}
          sub={`${s.winners}W · ${s.losers}L`}
        />
        <Tile
          label="Avg win / loss"
          value={avgWinLoss}
          sub={s.profit_factor != null ? `profit factor ${fmtNum(s.profit_factor, 2)}` : 'no losing trades yet'}
        />
        <Tile
          label="Open · unrealised"
          value={usd(s.unrealized_total)}
          sub={`${data.open.length} open position${data.open.length === 1 ? '' : 's'}`}
          tone={TONE[signOf(s.unrealized_total)]}
        />
      </div>

      <div className="panel overflow-auto">
        <div className="flex flex-wrap items-center gap-2 px-3 py-2">
          <span className="label">Closed trades · profit or loss each trade made</span>
          <span className="ml-auto font-mono text-[10px] text-dim">{data.note}</span>
        </div>
        <table className="w-full font-mono text-xs">
          <thead>
            <tr className="border-b border-edge text-dim">
              <th className="px-3 py-2 text-left font-medium">Closed</th>
              <th className="px-3 py-2 text-left font-medium">Symbol</th>
              <th className="px-3 py-2 text-right font-medium">Qty</th>
              <th className="px-3 py-2 text-right font-medium">Entry</th>
              <th className="px-3 py-2 text-right font-medium">Exit</th>
              <th className="px-3 py-2 text-right font-medium">P&amp;L</th>
              <th className="px-3 py-2 text-right font-medium">P&amp;L %</th>
              <th className="px-3 py-2 text-right font-medium">Held</th>
            </tr>
          </thead>
          <tbody>
            {data.closed.map((t, i) => (
              <tr key={t.order_id ?? i} className="border-b border-edge text-fg">
                <ClosedCells t={t} held />
              </tr>
            ))}
            {!data.closed.length && (
              <tr>
                <td colSpan={8} className="px-3 py-2 text-dim">
                  no closed trades yet — a trade appears here once its sell fills
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      <div className="panel overflow-auto">
        <div className="flex items-center px-3 py-2">
          <span className="label">Still open · unrealised, not yet a profit or a loss</span>
          <span className="ml-auto font-mono text-[10px] text-dim">
            {data.open.length} position{data.open.length === 1 ? '' : 's'}
          </span>
        </div>
        <table className="w-full font-mono text-xs">
          <thead>
            <tr className="border-b border-edge text-dim">
              <th className="px-3 py-2 text-left font-medium">Symbol</th>
              <th className="px-3 py-2 text-right font-medium">Qty</th>
              <th className="px-3 py-2 text-right font-medium">Avg cost</th>
              <th className="px-3 py-2 text-right font-medium">Last</th>
              <th className="px-3 py-2 text-right font-medium">Unrealised</th>
              <th className="px-3 py-2 text-right font-medium">Unrealised %</th>
              <th className="px-3 py-2 text-left font-medium">Opened</th>
            </tr>
          </thead>
          <tbody>
            {data.open.map((p) => (
              <tr key={p.symbol} className="border-b border-edge text-fg">
                <td className="px-3 py-1.5">{p.symbol}</td>
                <td className="px-3 py-1.5 text-right">{qty(p.quantity)}</td>
                <td className="px-3 py-1.5 text-right">{px(p.entry_price)}</td>
                <td className="px-3 py-1.5 text-right">{px(p.last_price)}</td>
                <td className={`px-3 py-1.5 text-right ${TONE[signOf(p.unrealized)]}`}>
                  {usd(p.unrealized)}
                </td>
                <td className={`px-3 py-1.5 text-right ${TONE[signOf(p.unrealized)]}`}>
                  {fmtPct(p.unrealized_pct)}
                </td>
                <td className="px-3 py-1.5 text-dim">{stamp(p.opened_at)}</td>
              </tr>
            ))}
            {!data.open.length && (
              <tr>
                <td colSpan={7} className="px-3 py-2 text-dim">
                  flat — no positions held
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      <p className="font-mono text-[10px] text-dim">
        Each sell is matched against the oldest open cost lot (FIFO) — the same rule the manual ledger
        realises with. Fills worth under a cent are ignored. Open positions are marked to the latest
        price and are not counted as realised until sold.
      </p>
    </div>
  )
}


