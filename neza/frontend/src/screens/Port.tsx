import { useCallback, useEffect, useMemo, useState } from 'react'
import { api } from '../lib/api'
import { fmtNum, fmtPct, signOf, type Sign } from '../lib/format'
import { cv } from '../lib/theme'
import type { AllocationSlice, BacktestResponse, BrokerPositionView, ExitPlanView, OperatorBlock, PortfolioListItem, PortfolioManagerOverview, PortfolioTransactionView, SessionCountdown, TaxLotView, LiveAttribution, LiveRisk, TickerChip, TradePnlResult } from '../lib/types'
import EquityChart from '../components/EquityChart'
import PositionChart from './Port/PositionChart'
import RealAttribution from './Port/RealAttribution'
import RiskVaR from './Port/RiskVaR'
import Stress from './Port/Stress'
import TradePnl, { TradePnlDigest } from './Port/TradePnl'

const TABS = [
  'Overview', 'Positions', 'Trade P&L', 'Lots & Income', 'Performance', 'Attribution', 'Risk',
  'Scenarios', 'Rebalance', 'Limits', 'Transactions', 'Reports',
] as const
type Tab = (typeof TABS)[number]

const COLOR: Record<Sign, string> = { pos: 'text-pos', neg: 'text-neg', flat: 'text-dim' }

// The @broker book is materialised on demand, so polling is what makes the
// screen live: each tick re-reads the account and re-prices every position
// against the streamed quotes. Manual portfolios are static between operator
// edits and are only fetched on demand.
const LIVE_POLL_MS = 10_000

function Kpi({ label, value, sub, sign }: { label: string; value: string; sub?: string; sign?: Sign }) {
  return (
    <div className="panel flex flex-col gap-1 p-3">
      <div className="label">{label}</div>
      <div className={`num text-2xl ${sign ? COLOR[sign] : 'text-fg'}`}>{value}</div>
      {sub && <div className="font-mono text-[10px] text-dim">{sub}</div>}
    </div>
  )
}

/** Donut: allocation slices around a center label. Colors come from tokens. */
function Donut({ slices, center }: { slices: AllocationSlice[]; center: string }) {
  const palette = ['live', 'accent', 'allocation', 'warn', 'pos', 'neg']
  const total = slices.reduce((s, x) => s + x.weight, 0) || 1
  let acc = 0
  const segs = slices.map((s, i) => {
    const start = (acc / total) * 100
    acc += s.weight
    const end = (acc / total) * 100
    return { ...s, start, end, color: palette[i % palette.length] }
  })
  return (
    <svg viewBox="0 0 42 42" className="h-40 w-40 -rotate-90">
      <circle cx="21" cy="21" r="15.9" fill="none" stroke={cv('edge')} strokeWidth="5" />
      {segs.map((s) => {
        const dash = `${s.end - s.start} ${100 - (s.end - s.start)}`
        return (
          <circle
            key={s.name}
            cx="21" cy="21" r="15.9" fill="none"
            stroke={cv(s.color)} strokeWidth="5"
            strokeDasharray={dash} strokeDashoffset={-s.start}
          />
        )
      })}
      <circle cx="21" cy="21" r="15.9" fill="none" stroke={cv('edge')} strokeWidth="0.5" />
    </svg>
  )
}

export default function Port({ livePositions, chips }: { livePositions?: BrokerPositionView[]; chips?: TickerChip[] }) {
  const [list, setList] = useState<PortfolioListItem[]>([])
  const [key, setKey] = useState('@broker')
  const [data, setData] = useState<PortfolioManagerOverview | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [tab, setTab] = useState<Tab>('Overview')
  const [group, setGroup] = useState<'by' | 'by_class' | 'by_currency'>('by')
  const [range, setRange] = useState<number | null>(null)
  const [bt, setBt] = useState<BacktestResponse | null>(null)
  const [pnl, setPnl] = useState<TradePnlResult | null>(null)
  // AI insights panel: text + where it came from (model, rule-based, empty).
  const [insight, setInsight] = useState<{ text: string; source: string } | null>(null)
  const [insightBusy, setInsightBusy] = useState(false)
  // Exit plans (stop/target per position) for the level overlay on the chart.
  const [plans, setPlans] = useState<ExitPlanView[]>([])
  const [picked, setPicked] = useState<string | null>(null)
  // Names the operator closed by hand: the bot stands down from each until
  // `until`, which is the only record that the missing position was on purpose.
  const [blocks, setBlocks] = useState<OperatorBlock[]>([])
  const [closing, setClosing] = useState<string | null>(null)
  const [closeNote, setCloseNote] = useState<string | null>(null)
  const [closeError, setCloseError] = useState<string | null>(null)
  // "3 markets closed" is a count with no way in: the per-market clock that
  // produced it lives on another endpoint and the note about what the numbers
  // leave out was only a hover title, which never opens on a tap. The Details
  // toggle fetches the clocks once and shows both in a readable strip.
  const [detailsOpen, setDetailsOpen] = useState(false)
  const [clocks, setClocks] = useState<SessionCountdown[] | null>(null)
  const [clocksBusy, setClocksBusy] = useState(false)

  const toggleDetails = () => {
    const next = !detailsOpen
    setDetailsOpen(next)
    if (!next || clocksBusy) return
    setClocksBusy(true)
    api.sessionCountdowns()
      .then((r) => setClocks(r.countdowns))
      .catch(() => setClocks(null))
      .finally(() => setClocksBusy(false))
  }

  const backtestBook = () => {
    setBt(null)
    const positions = data?.positions ?? []
    let sym = 'SPY'
    let best = -Infinity
    for (const p of positions) {
      if (p.market_value > best) { best = p.market_value; sym = p.symbol }
    }
    api.runBacktest({ strategy: 'momentum_n', symbol: sym, days: 756 })
      .then(setBt)
      .catch((e) => setError(String(e)))
  }

  const loadInsights = () => {
    setInsightBusy(true)
    api.portfolioInsights(key)
      .then((r) => setInsight({ text: r.text, source: r.source }))
      .catch((e) => setInsight({ text: String(e), source: 'error' }))
      .finally(() => setInsightBusy(false))
  }

  const loadList = () => api.portfolioList().then((r) => setList(r.portfolios)).catch(() => {})
  const load = useCallback((k: string) => {
    api.portfolioManagerOverview(k).then(setData).catch((e) => setError(String(e)))
    // Per-trade P&L is its own replay; a failure here must not blank the rest of the screen.
    api.portfolioTradePnl(k).then(setPnl).catch(() => setPnl(null))
    // Exit plans move with the PositionManager (stops ratchet), so they poll
    // alongside the book; a failure must not blank the positions table.
    api.exitPlans().then((r) => setPlans(r.plans)).catch(() => {})
    // Stand-downs expire on their own, so the strip has to re-read as well.
    api.operatorBlocks().then((r) => setBlocks(r.blocks)).catch(() => {})
  }, [])

  /**
   * Close a whole position at the market. Two-step because it is a real order
   * against the live book and there is no undo: the confirm names the symbol,
   * the quantity and what it is worth first.
   */
  const closePosition = (p: { symbol: string; quantity: number; market_value: number }) => {
    const ok = window.confirm(
      `Close ${p.symbol}?\n\nMarket sell ${fmtNum(p.quantity, 6)} (~$${fmtNum(p.market_value, 2)}).\n\n` +
        `The bot will stand down from ${p.symbol} afterwards so it does not buy it straight back.`,
    )
    if (!ok) return
    setClosing(p.symbol)
    setCloseError(null)
    setCloseNote(null)
    api
      .closePosition(p.symbol)
      .then((r) => {
        const f = r.fill
        const done = f
          ? `${f.symbol}: ${f.side} ${fmtNum(f.quantity, 6)} @ ${fmtNum(f.fill_price, 2)} — ${f.status}`
          : 'close sent'
        setCloseNote(r.warnings.length ? `${done} · ${r.warnings.join('; ')}` : done)
        // The chart was pinned to the position that no longer exists.
        if (picked === p.symbol) setPicked(null)
        load(key)
      })
      .catch((e) => setCloseError(String(e)))
      .finally(() => setClosing(null))
  }

  const releaseBlock = (symbol: string) => {
    api
      .releaseBlock(symbol)
      .then(() => load(key))
      .catch((e) => setCloseError(String(e)))
  }

  useEffect(() => { loadList() }, [])
  useEffect(() => { setError(null); setData(null); setPnl(null); load(key) }, [key, load])

  // Live refresh: the broker book moves on its own, so re-read it every tick.
  // Manual portfolios never change without the operator, and the effect above
  // already fetched them once per selection.
  useEffect(() => {
    if (key !== '@broker') return
    const timer = window.setInterval(() => load(key), LIVE_POLL_MS)
    return () => window.clearInterval(timer)
  }, [key, load])

  const slices = useMemo<AllocationSlice[]>(() => {
    if (!data) return []
    return (data.allocation[group] || data.allocation.by).map((s) => ({ name: s.name, weight: s.weight }))
  }, [data, group])

  const series = useMemo(() => {
    if (!data) return null
    const n = range ? Math.min(range, data.series.dates.length) : data.series.dates.length
    const cut = (a: number[]) => a.slice(-n)
    return {
      dates: data.series.dates.slice(-n),
      equity: cut(data.series.equity),
      benchmark: cut(data.series.benchmark),
      drawdown: cut(data.series.drawdown),
      relative: data.series.relative[data.series.relative.length - 1] ?? null,
    }
  }, [data, range])

  const newPortfolio = () => {
    const name = window.prompt('New portfolio name')
    if (!name) return
    api.portfolioCreate(name).then(() => { loadList(); setKey(name) }).catch((e) => setError(String(e)))
  }

  const k = data?.kpis
  const feeds = data?.status
  const breaches = data?.limits ?? []
  const manual = key !== '@broker'
  // What the dropdown calls the broker book right now — "Alpaca Paper" or
  // "Alpaca Live" — so an empty Positions tab can say which account is empty.
  const bookName = list.find((p) => p.key === '@broker')?.name ?? 'the broker'
  const positions = data?.positions ?? []
  // Why the Positions tab is empty, in the account's own words: an unfunded
  // live account and a dead broker are not the same thing.
  const emptyNote = manual
    ? `${key} holds no positions.`
    : data?.error
      ? `Broker unavailable — ${data.error}`
      : data?.empty && data.note
        ? `${data.note.replace(/\.$/, '')} — there is nothing to close.`
        : `No open positions at ${bookName} — there is nothing to close.`
  const unpriced = positions.filter((p) => !(p.last_price > 0)).length
  // Broker positions drop the slash for crypto ("DOGEUSD") while the plan
  // keeps the pair; compare on the bare form.
  const bare = (s: string) => s.replace('/', '').toUpperCase()
  const pickedPos = picked ? positions.find((p) => p.symbol === picked) ?? null : null
  const pickedPlan = picked ? plans.find((pl) => bare(pl.symbol) === bare(picked)) ?? null : null
  // Live price for the chart: the streamed quote (chips, ~1s) first, then the
  // broker book from the WebSocket (~5s), then the 10s overview poll.
  const livePrice = useMemo(() => {
    if (!picked) return null
    const b = bare(picked)
    const chip = chips?.find((c) => bare(c.symbol) === b)
    if (chip && chip.price > 0) return chip.price
    const live = livePositions?.find((p) => bare(p.symbol) === b)
    if (live && live.last_price > 0) return live.last_price
    return pickedPos?.last_price ?? null
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [picked, chips, livePositions, pickedPos])

  const [lots, setLots] = useState<TaxLotView[]>([])
  const [txs, setTxs] = useState<PortfolioTransactionView[]>([])
  const [attrib, setAttrib] = useState<LiveAttribution | null>(null)
  const [risk, setRisk] = useState<LiveRisk | null>(null)
  const [menuOpen, setMenuOpen] = useState(false)
  const [importing, setImporting] = useState(false)
  const [csvText, setCsvText] = useState('')
  const [txForm, setTxForm] = useState({ side: 'buy', symbol: '', quantity: '', price: '' })

  useEffect(() => {
    api.portfolioAttribution().then(setAttrib).catch(() => {})
    api.portfolioRisk().then(setRisk).catch(() => {})
  }, [])

  const loadLedger = () => {
    if (key === '@broker') { setLots([]); setTxs([]); return }
    api.portfolioLots(key).then((r) => setLots(r.lots)).catch(() => {})
    api.portfolioTransactions(key).then((r) => setTxs(r.transactions)).catch(() => {})
  }
  useEffect(() => { loadLedger() }, [key, tab])

  const importCsv = () => {
    api.portfolioImport(key, csvText).then(() => { setImporting(false); loadList(); load(key); loadLedger() }).catch((e) => setError(String(e)))
  }
  const deletePortfolio = () => {
    if (window.confirm(`Delete "${key}" and all its data?`)) api.portfolioDelete(key).then(() => { loadList(); setKey('@broker') }).catch((e) => setError(String(e)))
  }
  const submitTx = () => {
    api.portfolioRecordTransaction(key, { side: txForm.side, symbol: txForm.symbol, quantity: Number(txForm.quantity), price: Number(txForm.price) })
      .then(() => { setTxForm({ side: 'buy', symbol: '', quantity: '', price: '' }); load(key); loadLedger() })
      .catch((e) => setError(String(e)))
  }

  return (
    <div className="flex h-full flex-col">
      {/* Header row */}
      <div className="flex flex-wrap items-center gap-2 border-b border-edge px-3 py-2 font-mono text-[11px]">
        <select value={key} onChange={(e) => setKey(e.target.value)} className="border border-edge bg-panel2 px-2 py-1 text-xs text-fg">
          {list.map((p) => (
            <option key={p.key} value={p.key}>
              {p.name}
              {p.positions != null ? ` (${p.positions})` : ''}
            </option>
          ))}
        </select>
        <button onClick={newPortfolio} className="border border-edge px-2 text-dim hover:text-fg" title="Create a portfolio">+ New</button>
        <div className="relative">
          <button onClick={() => setMenuOpen((o) => !o)} className="border border-edge px-2 text-dim hover:text-fg">…</button>
          {menuOpen && (
            <div className="absolute left-0 top-full z-10 mt-1 w-44 border border-edge bg-panel shadow-lg">
              <button onClick={() => { setMenuOpen(false); setImporting(true) }} disabled={!manual} className="block w-full px-3 py-1.5 text-left text-fg hover:bg-panel2 disabled:text-dim">Import CSV</button>
              <button onClick={() => { setMenuOpen(false); deletePortfolio() }} disabled={!manual} className="block w-full px-3 py-1.5 text-left text-neg hover:bg-panel2 disabled:text-dim">Delete</button>
            </div>
          )}
        </div>
        <span className="border border-edge px-1.5 text-dim">vs SPY</span>
        <span className="border border-edge px-1.5 text-dim">{data?.currency ?? 'USD'} · FIFO · Holdings</span>
        {positions.length > 0 &&
          (unpriced > 0 ? (
            <span className="border border-edge px-1.5 text-warn" title="symbols with no price are not marked to market">
              {unpriced} unpriced
            </span>
          ) : (
            <span className="border border-edge px-1.5 text-pos" title="every held symbol has a price">
              All priced
            </span>
          ))}
        <span className="text-dim">As of {data ? data.as_of.slice(11, 19) : '—'}</span>
        <div className="ml-auto flex items-center gap-2">
          <button className="border border-edge px-2 text-dim hover:text-fg" title="Backtest the largest holding via the StrategyAgent gate" onClick={backtestBook}>Backtest this book</button>
          <button
            onClick={loadInsights}
            disabled={insightBusy}
            className="border border-live px-2 text-live disabled:opacity-50"
            title="AI read of the book: exposure, P&L and the nearest exit level"
          >
            {insightBusy ? 'thinking…' : 'AI insights'}
          </button>
          <button onClick={() => { setError(null); load(key); loadLedger() }} className="border border-edge px-2 text-dim hover:text-fg" title="Refetch the book, P&L, levels and ledger">refresh</button>
        </div>
      </div>

      {/* Closed by hand: the bot is standing down from these until the time shown.
          Without this strip a name the bot stops buying looks like a broken loop. */}
      {blocks.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 border-b border-edge px-3 py-1 font-mono text-[10px] text-warn">
          <span>CLOSED BY YOU · bot stands down from</span>
          {blocks.map((b) => (
            <span key={b.symbol} className="flex items-center gap-1 border border-edge px-1.5">
              <span className="text-fg">{b.symbol}</span>
              <span>until {new Date(b.until * 1000).toTimeString().slice(0, 5)}</span>
              <button
                onClick={() => releaseBlock(b.symbol)}
                className="text-dim hover:text-fg"
                title={`Let the bot trade ${b.symbol} again now`}
              >
                RELEASE
              </button>
            </span>
          ))}
        </div>
      )}
      {closeError && (
        <div className="border-b border-neg bg-neg/10 px-3 py-1 font-mono text-[10px] text-neg">
          Close failed: {closeError}
        </div>
      )}
      {closeNote && (
        <div className="flex items-center gap-2 border-b border-edge px-3 py-1 font-mono text-[10px] text-pos">
          <span>{closeNote}</span>
          <button onClick={() => setCloseNote(null)} className="ml-auto text-dim hover:text-fg" title="Dismiss">×</button>
        </div>
      )}

      {/* Status + limits */}
      {feeds && (
        <div className="flex items-center gap-3 border-b border-edge px-3 py-1 font-mono text-[10px] text-dim">
          <span className="text-pos">{feeds.feeds_open} market feed{feeds.feeds_open === 1 ? '' : 's'}</span>
          <span>{feeds.markets_closed} market{feeds.markets_closed === 1 ? '' : 's'} closed</span>
          <button
            onClick={toggleDetails}
            className="underline decoration-dotted hover:text-fg"
            title="Which markets are open, when the rest reopen, and what the risk numbers leave out"
          >
            Details {detailsOpen ? '▾' : '▸'}
          </button>
        </div>
      )}
      {detailsOpen && (
        <div className="border-b border-edge px-3 py-1 font-mono text-[10px] text-dim">
          {data?.note && <div className="pb-1 text-warn">{data.note}</div>}
          {clocksBusy && <div>reading market clocks…</div>}
          {!clocksBusy && clocks === null && <div>market clocks unavailable right now.</div>}
          {clocks?.map((c) => (
            <div key={c.market} className="flex gap-2">
              <span className="w-24 text-fg">{c.label}</span>
              <span className={c.is_open ? 'text-pos' : ''}>{c.is_open ? 'open' : 'closed'}</span>
              <span>{c.text}</span>
            </div>
          ))}
        </div>
      )}
      {breaches.length > 0 && (
        <div className="border-b border-neg bg-neg/10 px-3 py-1 font-mono text-[10px] text-neg">
          {breaches.length} breach{breaches.length > 1 ? 'es' : ''}: {breaches.map((b) => (b.limit === 'single-name' ? b.symbol : b.sector)).join(', ')}
        </div>
      )}

      {/* Backtest panel: the button runs momentum_n on the largest holding. */}
      {bt && (
        <div className="border-b border-edge px-3 py-2 font-mono text-[11px]">
          <div className="mb-1 flex flex-wrap items-center gap-2">
            <span className="label">Backtest · {bt.strategy} · {bt.symbol}</span>
            <span className="text-[10px] text-dim">
              {bt.source} data · {Object.entries(bt.params).map(([k, v]) => `${k}=${Array.isArray(v) ? v.join('/') : v}`).join(' ')}
            </span>
            <button onClick={() => setBt(null)} className="ml-auto text-dim hover:text-fg" title="Dismiss">×</button>
          </div>
          <div className="flex flex-wrap gap-x-4 gap-y-1 text-dim">
            <span>Sharpe <span className="text-fg">{bt.metrics.sharpe.toFixed(2)}</span></span>
            <span>Deflated <span className="text-fg">{bt.metrics.deflated_sharpe.toFixed(2)}</span></span>
            <span>CAGR <span className="text-fg">{fmtPct(bt.metrics.cagr * 100)}</span></span>
            <span>Trades <span className="text-fg">{bt.metrics.trades}</span></span>
            <span>Win days <span className="text-fg">{Math.round(bt.metrics.win_rate * 100)}%</span></span>
            <span>Max DD <span className="text-neg">{fmtPct(bt.metrics.max_drawdown * 100)}</span></span>
          </div>
        </div>
      )}

      {/* AI insights panel */}
      {insight && (
        <div className="border-b border-edge px-3 py-2 font-mono text-[11px]">
          <div className="mb-1 flex items-center gap-2">
            <span className="label">AI insights</span>
            <span className="text-[10px] text-dim">
              {insight.source === 'llm' ? 'model read' : insight.source === 'fallback' ? 'rule-based summary' : insight.source}
            </span>
            <button onClick={() => setInsight(null)} className="ml-auto text-dim hover:text-fg" title="Dismiss">×</button>
          </div>
          <div className="text-fg">{insight.text}</div>
        </div>
      )}

      {/* KPI ribbon */}
      {k && !data?.empty && (
        <div className="grid grid-cols-2 gap-2 border-b border-edge p-3 md:grid-cols-4 xl:grid-cols-6">
          <Kpi label="Net Asset Value" value={`$${fmtNum(k.nav.value, 2)}`} sub={`${fmtNum(k.nav.holdings, 0)} holdings · ${fmtNum(k.nav.cash, 0)} cash`} />
          <Kpi label="Today" value={k.today.abs != null ? fmtNum(k.today.abs, 2) : '—'} sub={k.today.pct != null ? fmtPct(k.today.pct) : undefined} sign={signOf(k.today.abs ?? 0)} />
          <Kpi label="Unrealised P&L" value={fmtNum(k.unrealized.abs, 2)} sub={fmtPct(k.unrealized.pct)} sign={signOf(k.unrealized.abs)} />
          <Kpi label="Realised YTD" value={fmtNum(k.realized_ytd.abs, 2)} sub={`+${fmtNum(k.realized_ytd.dividends, 2)} div`} sign="flat" />
          <Kpi label="YTD Return (TWR)" value={k.ytd_return.value != null ? fmtPct(k.ytd_return.value) : '—'} sub={k.ytd_return.benchmark != null ? `vs SPY ${fmtPct(k.ytd_return.benchmark)}` : undefined} sign={signOf(k.ytd_return.value ?? 0)} />
          <Kpi label="Volatility (EWMA)" value={k.volatility.ewma != null ? fmtPct(k.volatility.ewma) : '—'} sub={k.volatility.std != null ? `std ${fmtPct(k.volatility.std)}` : undefined} />
          <Kpi label="VaR 95%" value={k.var_95['parametric'] ? `$${fmtNum(k.var_95['parametric'].value_usd, 0)}` : '—'} sub={k.var_95['historical'] ? `hist ${fmtPct(k.var_95['historical'].value_pct)}` : undefined} sign="neg" />
          <Kpi label="Beta" value={k.beta != null ? k.beta.toFixed(2) : '—'} />
          <Kpi label="Tracking Error" value={k.tracking_error != null ? fmtPct(k.tracking_error) : '—'} />
          <Kpi label="Exposure" value={k.exposure ? fmtPct(k.exposure.gross) : '—'} sub={k.exposure ? `net ${fmtPct(k.exposure.net)} · long ${fmtPct(k.exposure.long)} · short ${fmtPct(k.exposure.short)}` : undefined} />
          <Kpi label="Positions" value={String(k.positions.count)} sub={k.positions.asset_classes.join(', ') || '—'} />
        </div>
      )}

      {/* Tabs */}
      <div className="flex gap-1 overflow-x-auto border-b border-edge px-3 py-1.5">
        {TABS.map((t) => (
          <button key={t} onClick={() => setTab(t)} className={`btn shrink-0 text-[10px] ${t === tab ? 'border-live text-live' : ''}`}>{t}</button>
        ))}
      </div>

      <div className="min-h-0 flex-1 overflow-auto p-3">
        {error && <div className="panel mb-3 border-neg p-3 font-mono text-xs text-neg">{error}</div>}

        {data?.empty && (
          <div className="panel p-4 font-mono text-sm text-dim">{data.note ?? data.error ?? 'Nothing to measure yet.'}</div>
        )}

        {tab === 'Overview' && data && !data.empty && series && (
          <div className="grid grid-cols-1 gap-3 xl:grid-cols-3">
            <div className="panel p-3 xl:col-span-2">
              <div className="mb-1 flex items-center gap-2">
                <span className="label">Performance</span>
                <span className="ml-auto font-mono text-[10px] text-dim">
                  {series.relative != null ? `relative ${fmtPct(series.relative - 100)}` : ''}
                </span>
                <span className="flex gap-1">
                  {([21, 63, 126, 252, null] as const).map((r) => (
                    <button key={String(r)} onClick={() => setRange(r)} className={`border border-edge px-1 text-[10px] text-dim hover:text-fg ${range === r ? 'text-live' : ''}`}>
                      {r === null ? 'ALL' : r === 21 ? '1M' : r === 63 ? '3M' : r === 126 ? '6M' : '1Y'}
                    </button>
                  ))}
                </span>
              </div>
              <EquityChart dates={series.dates} equity={series.equity} benchmark={series.benchmark} drawdown={series.drawdown} />
            </div>

            <div className="panel flex flex-col items-center gap-2 p-3">
              <div className="label w-full">Allocation · {group === 'by' ? 'sector' : group === 'by_class' ? 'asset class' : 'currency'}</div>
              <Donut slices={slices} center={`$${fmtNum(k!.nav.value, 0)}`} />
              <div className="grid w-full grid-cols-2 gap-1 font-mono text-[10px]">
                {slices.map((s) => (
                  <span key={s.name} className="flex justify-between text-dim">
                    <span>{s.name}</span><span className="text-fg">{fmtPct(s.weight)}</span>
                  </span>
                ))}
              </div>
              <div className="mt-2 flex w-full items-center gap-1">
                {(['by', 'by_class', 'by_currency'] as const).map((g) => (
                  <button key={g} onClick={() => setGroup(g)} className={`border border-edge px-2 text-[10px] ${group === g ? 'text-live' : 'text-dim hover:text-fg'}`}>
                    {g === 'by' ? 'Sector' : g === 'by_class' ? 'Asset class' : 'Currency'}
                  </button>
                ))}
              </div>
              <div className="mt-1 w-full border-t border-edge pt-1 font-mono text-[10px] text-dim">Benchmark · SPY 100%</div>
            </div>

            <div className="panel p-3 xl:col-span-3">
              <div className="label mb-2">Top Contributors</div>
              <table className="w-full font-mono text-xs">
                <tbody>
                  {data.positions.slice().sort((a, b) => Math.abs(b.unrealized) - Math.abs(a.unrealized)).map((p) => (
                    <tr key={p.symbol} className="border-b border-edge">
                      <td className="py-1 text-fg">{p.symbol}</td>
                      <td className="py-1 text-right text-dim">{p.sector}</td>
                      <td className={`py-1 text-right ${COLOR[signOf(p.unrealized)]}`}>{fmtNum(p.unrealized, 2)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <div className="mt-2 grid grid-cols-2 gap-3 font-mono text-[11px] text-dim">
                <span>Observations: {data.observations ?? '—'}</span>
                <span>Data quality: {data.note ?? 'aligned daily closes'}</span>
              </div>
            </div>

            <TradePnlDigest data={pnl} onOpen={() => setTab('Trade P&L')} />
          </div>
        )}

        {tab === 'Positions' && data && (
          <div className="flex flex-col gap-3">
            <div className="panel overflow-auto">
              <table className="w-full font-mono text-xs">
                <thead><tr className="border-b border-edge text-dim">
                  <th className="px-3 py-2 text-left">Symbol</th><th className="px-3 py-2 text-right">Qty</th>
                  <th className="px-3 py-2 text-right">Avg</th><th className="px-3 py-2 text-right">Last</th>
                  <th className="px-3 py-2 text-right">Value</th><th className="px-3 py-2 text-right">Weight</th>
                  <th className="px-3 py-2 text-right">P&L</th><th className="px-3 py-2 text-left">Sector</th>
                  <th className="px-3 py-2 text-right">Close</th>
                </tr></thead>
                <tbody>
                  {positions.map((p) => {
                    // A stand-down on a symbol still held means the close is
                    // working at the venue but has not filled: it was sent while
                    // the market was shut, so it rests until the open. Pressing
                    // again would be refused — the working order holds the shares.
                    const working = blocks.some((b) => b.symbol === p.symbol)
                    return (
                    <tr
                      key={p.symbol}
                      onClick={() => setPicked(p.symbol === picked ? null : p.symbol)}
                      title="Click to see the stop-loss and take-profit levels on the chart"
                      className={`cursor-pointer border-b border-edge hover:bg-panel2 ${picked === p.symbol ? 'bg-panel2 text-live' : 'text-fg'}`}
                    >
                      <td className="px-3 py-1.5 text-fg">{p.symbol}</td>
                      <td className="px-3 py-1.5 text-right">{p.quantity}</td>
                      <td className="px-3 py-1.5 text-right">{fmtNum(p.avg_price, 2)}</td>
                      <td className="px-3 py-1.5 text-right">{fmtNum(p.last_price, 2)}</td>
                      <td className="px-3 py-1.5 text-right">{fmtNum(p.market_value, 2)}</td>
                      <td className="px-3 py-1.5 text-right">{fmtPct(p.weight)}</td>
                      <td className={`px-3 py-1.5 text-right ${COLOR[signOf(p.unrealized)]}`}>{fmtNum(p.unrealized, 2)}</td>
                      <td className="px-3 py-1.5 text-dim">{p.sector} · {p.asset_class}</td>
                      <td className="px-3 py-1.5 text-right">
                        <button
                          type="button"
                          // A ledger is bookkeeping, not exposure: there is no
                          // order to send, so the button stays visible but dead
                          // rather than vanishing and looking like a feature
                          // that only exists for some accounts.
                          disabled={manual || closing !== null || working}
                          // The row click opens the chart; closing must not do both.
                          onClick={(e) => { e.stopPropagation(); closePosition(p) }}
                          title={
                            manual
                              ? `${key} is a manual ledger — there is no position at the broker to close. Switch to ${bookName} to close a real one.`
                              : working
                                ? `Your close for ${p.symbol} is working at the broker — it fills when the market opens, and the bot is already standing down from it`
                                : `Market sell the whole ${p.symbol} position; the bot then stands down from it`
                          }
                          className="border border-neg px-2 py-0 text-[10px] text-neg hover:bg-neg/10 disabled:opacity-40"
                        >
                          {working ? 'PENDING' : closing === p.symbol ? 'CLOSING …' : 'CLOSE'}
                        </button>
                      </td>
                    </tr>
                    )
                  })}
                  {positions.length === 0 && (
                    <tr>
                      <td colSpan={9} className="px-3 py-2 text-dim">{emptyNote}</td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
            {positions.length > 0 && (
              picked ? (
                <PositionChart symbol={picked} plan={pickedPlan} lastPrice={livePrice} />
              ) : (
                <div className="font-mono text-[11px] text-dim">
                  Click a position to see its stop-loss and take-profit levels on the chart.
                </div>
              )
            )}
          </div>
        )}

        {tab === 'Trade P&L' && <TradePnl data={pnl} />}

        {tab !== 'Overview' && tab !== 'Positions' && tab !== 'Trade P&L' && tab !== 'Transactions' && tab !== 'Lots & Income' && tab !== 'Limits' && tab !== 'Attribution' && tab !== 'Risk' && tab !== 'Scenarios' && data && !data.empty && (
          <div className="panel p-6 font-mono text-sm text-dim">
            {tab} is still in progress — Overview, Positions, Trade P&L, Transactions, Lots & Income, Limits, Attribution, Risk and Scenarios are live.
          </div>
        )}

        {importing && (
          <div className="panel mb-3 max-w-xl p-3">
            <div className="label mb-2">Import CSV into {key} · <span className="normal-case text-dim">symbol,quantity[,avg_price] / line</span></div>
            <textarea value={csvText} onChange={(e) => setCsvText(e.target.value)} rows={6} spellCheck={false}
              className="w-full border border-edge bg-panel2 p-2 font-mono text-xs text-fg outline-none focus:border-live"
              placeholder={'NVDA,10,100\nAMD,5,400'} />
            <div className="mt-2 flex gap-2">
              <button onClick={importCsv} className="border border-live px-3 text-live">Save</button>
              <button onClick={() => setImporting(false)} className="border border-edge px-3 text-dim hover:text-fg">Cancel</button>
            </div>
          </div>
        )}

        {tab === 'Transactions' && (
          <div className="flex max-w-3xl flex-col gap-3">
            {manual && (
              <form className="panel flex flex-wrap items-end gap-2 p-3" onSubmit={(e) => { e.preventDefault(); submitTx() }}>
                <label className="flex flex-col text-[10px] uppercase tracking-widest text-dim">side
                  <select value={txForm.side} onChange={(e) => setTxForm({ ...txForm, side: e.target.value })} className="mt-1 border border-edge bg-panel2 px-2 py-1 text-xs text-fg">{['buy', 'sell'].map((s) => <option key={s}>{s}</option>)}</select>
                </label>
                <label className="flex flex-col text-[10px] uppercase tracking-widest text-dim">symbol
                  <input value={txForm.symbol} onChange={(e) => setTxForm({ ...txForm, symbol: e.target.value.toUpperCase() })} className="mt-1 w-20 border border-edge bg-panel2 px-2 py-1 text-xs text-fg" />
                </label>
                <label className="flex flex-col text-[10px] uppercase tracking-widest text-dim">quantity
                  <input value={txForm.quantity} onChange={(e) => setTxForm({ ...txForm, quantity: e.target.value })} className="mt-1 w-20 border border-edge bg-panel2 px-2 py-1 text-xs text-fg" />
                </label>
                <label className="flex flex-col text-[10px] uppercase tracking-widest text-dim">price
                  <input value={txForm.price} onChange={(e) => setTxForm({ ...txForm, price: e.target.value })} className="mt-1 w-20 border border-edge bg-panel2 px-2 py-1 text-xs text-fg" />
                </label>
                <button type="submit" className="border border-live px-3 py-1 text-live">Add</button>
              </form>
            )}
            <div className="panel overflow-auto">
              <table className="w-full font-mono text-xs">
                <thead><tr className="border-b border-edge text-dim"><th className="px-3 py-2 text-left">Time</th><th className="px-3 py-2 text-left">Symbol</th><th className="px-3 py-2 text-left">Side</th><th className="px-3 py-2 text-right">Qty</th><th className="px-3 py-2 text-right">Price</th></tr></thead>
                <tbody>
                  {txs.map((t, i) => (
                    <tr key={i} className="border-b border-edge text-fg">
                      <td className="px-3 py-1.5 text-dim">{t.ts ? t.ts.slice(0, 19).replace('T', ' ') : '—'}</td>
                      <td className="px-3 py-1.5">{t.symbol}</td>
                      <td className={`px-3 py-1.5 ${t.side === 'buy' ? 'text-pos' : 'text-neg'}`}>{t.side}</td>
                      <td className="px-3 py-1.5 text-right">{t.quantity}</td>
                      <td className="px-3 py-1.5 text-right">{fmtNum(t.price, 2)}</td>
                    </tr>
                  ))}
                  {txs.length === 0 && <tr><td colSpan={5} className="px-3 py-2 text-dim">{manual ? 'no transactions yet' : 'the broker book lists its fills on the Alpaca side'}</td></tr>}
                </tbody>
              </table>
            </div>
          </div>
        )}

        {tab === 'Lots & Income' && (
          <div className="panel max-w-2xl overflow-auto">
            <table className="w-full font-mono text-xs">
              <thead><tr className="border-b border-edge text-dim"><th className="px-3 py-2 text-left">Symbol</th><th className="px-3 py-2 text-right">Qty</th><th className="px-3 py-2 text-right">Cost</th><th className="px-3 py-2 text-left">Acquired</th></tr></thead>
              <tbody>
                {lots.map((l, i) => (
                  <tr key={i} className="border-b border-edge text-fg">
                    <td className="px-3 py-1.5">{l.symbol}</td><td className="px-3 py-1.5 text-right">{l.quantity}</td>
                    <td className="px-3 py-1.5 text-right">{fmtNum(l.cost_price, 2)}</td>
                    <td className="px-3 py-1.5 text-dim">{l.acquired_at ? l.acquired_at.slice(0, 10) : '—'}</td>
                  </tr>
                ))}
                {lots.length === 0 && <tr><td colSpan={4} className="px-3 py-2 text-dim">{manual ? 'no open lots — buy or import positions' : 'the broker book does not expose lots here'}</td></tr>}
              </tbody>
            </table>
            <div className="border-t border-edge p-2 font-mono text-[10px] text-dim">Dividends: no feed yet — recorded columns stay at 0.</div>
          </div>
        )}

        {tab === 'Limits' && (
          <div className="max-w-2xl">
            <div className="panel mb-3 p-3">
              <div className="label mb-2">Configured limits</div>
              <div className="grid grid-cols-2 gap-2 font-mono text-xs text-dim">
                <span>Single-name cap</span><span className="text-fg">25% of NAV</span>
                <span>Sector cap</span><span className="text-fg">40% of NAV</span>
              </div>
            </div>
            {breaches.length ? (
              <div className="panel border-neg p-3">
                {breaches.map((b, i) => (
                  <div key={i} className="flex justify-between border-b border-edge py-1 font-mono text-xs text-neg last:border-0">
                    <span>{b.limit === 'single-name' ? b.symbol : b.sector}</span>
                    <span>{fmtPct(b.weight)} vs cap {fmtPct(b.cap)}</span>
                  </div>
                ))}
              </div>
            ) : (
              <div className="panel p-3 font-mono text-xs text-pos">No breaches.</div>
            )}
          </div>
        )}

        {tab === 'Attribution' && <RealAttribution data={attrib} />}

        {tab === 'Risk' && risk && (
          risk.source === 'broker'
            ? <RiskVaR greeks={risk.greeks} varPanel={risk.var} note={risk.note} method={risk.method} contributions={risk.risk_contribution} />
            : <div className="panel p-4 font-mono text-xs text-dim">{risk.note ?? 'no live risk'}</div>
        )}

        {tab === 'Scenarios' && risk && (
          risk.source === 'broker'
            ? <Stress scenarios={risk.stress} note={risk.note} method={risk.method} />
            : <div className="panel p-4 font-mono text-xs text-dim">{risk.note ?? 'no live scenarios'}</div>
        )}
      </div>
    </div>
  )
}