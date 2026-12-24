import { useEffect, useMemo, useRef, useState } from 'react'
import { ColorType, createChart, type IChartApi, type ISeriesApi, type UTCTimestamp } from 'lightweight-charts'
import { api } from '../lib/api'
import { fmtNum, fmtPct, signOf, type Sign } from '../lib/format'
import { chartColor, cv } from '../lib/theme'
import type {
  BacktestResponse,
  Candle,
  MacroSeries,
  OptionsChainResponse,
  PlaceOrderOutcome,
  ResearchData,
  ResearchFilings,
  ResearchNews,
  ResearchRelationships,
  ResearchTechnicals,
} from '../lib/types'
import StrategyLab from './Btst/StrategyLab'
import Macro from './Mkts/Macro'
import Filings from './Research/Filings'
import Financials from './Research/Financials'
import News from './Research/News'
import Options from './Research/Options'
import Quality from './Research/Quality'
import Relationships from './Research/Relationships'
import Risk from './Research/Risk'
import Technicals from './Research/Technicals'
import Valuation from './Research/Valuation'
import { Loading, Notice, fmtBig } from './Research/parts'

const COLOR: Record<Sign, string> = { pos: 'text-pos', neg: 'text-neg', flat: 'text-dim' }

const NAV = ['Overview', 'Financials', 'Quality', 'Valuation', 'Relationships', 'Filings', 'News', 'Technicals', 'Risk', 'Options', 'Macro', 'Quant Lab']

const PERIODS: { label: string; value: string }[] = [
  { label: '1M', value: '1mo' }, { label: '3M', value: '3mo' }, { label: '6M', value: '6mo' },
  { label: '1Y', value: '1y' }, { label: '5Y', value: '5y' },
]

function clamp01(x: number): number { return Math.max(0, Math.min(1, x)) }

/** Five proxy scores for the radar, honest about being heuristics. */
function scores(d: ResearchData): { name: string; value: number }[] {
  const pe = d.valuation.pe
  const beta = d.valuation.beta
  const pb = d.valuation.pb
  const roe = d.profitability.roe
  const rg = d.growth.revenue
  return [
    { name: 'Valuation', value: pe && pe > 0 ? clamp01(20 / pe) : 0.5 },
    { name: 'Market risk', value: beta != null ? clamp01(1 - Math.abs(beta) / 3) : 0.5 },
    { name: 'Balance sheet', value: pb && pb > 0 ? clamp01(3 / pb) : 0.5 },
    { name: 'Profitability', value: roe != null ? clamp01(Math.max(0, roe) / 0.25) : 0.5 },
    { name: 'Growth', value: rg != null ? clamp01(Math.max(0, rg) / 0.4) : 0.5 },
  ]
}

function summaryOf(s: { value: number }[]): string {
  const strong = s.filter((x) => x.value > 0.66).length
  const weak = s.filter((x) => x.value < 0.33).length
  const fair = s.length - strong - weak
  return `${strong} strong, ${fair} fair, ${weak} weak`
}

function Radar({ values }: { values: { name: string; value: number }[] }) {
  const cx = 80, cy = 80, r = 60
  const n = values.length
  const pt = (i: number, v: number) => {
    const a = (Math.PI * 2 * i) / n - Math.PI / 2
    return [cx + Math.cos(a) * r * v, cy + Math.sin(a) * r * v] as const
  }
  const ring = (v: number) => values.map((_, i) => pt(i, v).join(',')).join(' ')
  const poly = values.map((s, i) => pt(i, s.value).join(',')).join(' ')
  return (
    <svg viewBox="0 0 160 160" className="mx-auto h-40 w-40">
      {[0.33, 0.66, 1].map((v) => <polygon key={v} points={ring(v)} fill="none" stroke={cv('edge')} strokeWidth="0.5" />)}
      {values.map((_, i) => {
        const [x, y] = pt(i, 1)
        return <line key={i} x1={cx} y1={cy} x2={x} y2={y} stroke={cv('edge')} strokeWidth="0.5" />
      })}
      <polygon points={poly} fill={cv('allocation', '0.25')} stroke={cv('allocation')} strokeWidth="1.5" />
    </svg>
  )
}

export default function Research() {
  const [symbol, setSymbol] = useState('AAPL')
  const [input, setInput] = useState('AAPL')
  const [data, setData] = useState<ResearchData | null>(null)
  const [candles, setCandles] = useState<Candle[]>([])
  const [period, setPeriod] = useState('1y')
  const [section, setSection] = useState('Overview')
  const [error, setError] = useState<string | null>(null)
  const [order, setOrder] = useState({ side: 'buy', quantity: '1', stop: '' })
  const [outcome, setOutcome] = useState<PlaceOrderOutcome | null>(null)
  const [backtest, setBacktest] = useState<BacktestResponse | null>(null)
  const [tech, setTech] = useState<ResearchTechnicals | null>(null)
  const [rel, setRel] = useState<ResearchRelationships | null>(null)
  const [fil, setFil] = useState<ResearchFilings | null>(null)
  const [feed, setFeed] = useState<ResearchNews | null>(null)
  const [chain, setChain] = useState<OptionsChainResponse | null>(null)
  const [chainError, setChainError] = useState<string | null>(null)
  const [macro, setMacro] = useState<MacroSeries[]>([])
  const [macroFred, setMacroFred] = useState(false)

  const runBacktest = () => {
    setBacktest(null)
    setError(null)
    api.runBacktest({ strategy: 'momentum_n', symbol, days: 756 })
      .then((r) => {
        setBacktest(r)
        setError(null)
      })
      .catch((e) => setError(String(e)))
  }

  /** Download the candles currently on screen (the chart's own data). */
  const exportCsv = () => {
    if (!candles.length) return
    const header = 'date,open,high,low,close,volume'
    const rows = candles.map((c) =>
      [
        new Date(c.time * 1000).toISOString().slice(0, 10),
        c.open,
        c.high,
        c.low,
        c.close,
        c.volume,
      ].join(','),
    )
    const blob = new Blob([[header, ...rows].join('\n')], { type: 'text/csv' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = `${symbol.replace('/', '-')}-${period}.csv`
    a.click()
    URL.revokeObjectURL(url)
  }

  const el = useRef<HTMLDivElement>(null)
  const chart = useRef<IChartApi | null>(null)
  const series = useRef<ISeriesApi<'Candlestick'> | null>(null)

  useEffect(() => {
    let alive = true
    // The ticket outcome and the backtest belong to the previous symbol: an
    // order result sitting under a different ticker reads as this symbol's.
    setData(null)
    setOutcome(null)
    setBacktest(null)
    setError(null)
    api
      .research(symbol)
      .then((d) => {
        if (!alive) return
        setData(d)
        setError(null)
      })
      .catch((e) => alive && setError(String(e)))
    return () => {
      alive = false
    }
  }, [symbol])

  useEffect(() => {
    let alive = true
    api
      .candles(symbol, period)
      .then((r) => alive && setCandles(r.candles))
      .catch(() => alive && setCandles([]))
    return () => {
      alive = false
    }
  }, [symbol, period])

  // The extra tabs fetch lazily: only the open tab's endpoint is called, the
  // payload is cleared the moment the tab or the symbol changes (so the last
  // ticker's numbers can never sit under the new one), and a thrown error is
  // folded into the same `error` field the payloads already carry.
  useEffect(() => {
    let alive = true
    if (section !== 'Technicals' && section !== 'Risk') return
    setTech(null)
    api
      .technicals(symbol)
      .then((r) => alive && setTech(r))
      .catch((e) => alive && setTech({ symbol, error: String(e) }))
    return () => {
      alive = false
    }
  }, [section, symbol])

  useEffect(() => {
    let alive = true
    if (section !== 'Relationships') return
    setRel(null)
    api
      .relationships(symbol)
      .then((r) => alive && setRel(r))
      .catch((e) => alive && setRel({ symbol, peers: [], error: String(e) }))
    return () => {
      alive = false
    }
  }, [section, symbol])

  useEffect(() => {
    let alive = true
    if (section !== 'Filings') return
    setFil(null)
    api
      .filings(symbol)
      .then((r) => alive && setFil(r))
      .catch((e) => alive && setFil({ symbol, filings: [], error: String(e) }))
    return () => {
      alive = false
    }
  }, [section, symbol])

  useEffect(() => {
    let alive = true
    if (section !== 'News') return
    setFeed(null)
    api
      .news(symbol)
      .then((r) => alive && setFeed(r))
      .catch((e) => alive && setFeed({ symbol, news: [], error: String(e) }))
    return () => {
      alive = false
    }
  }, [section, symbol])

  useEffect(() => {
    let alive = true
    if (section !== 'Macro') return
    api
      .macro()
      .then((r) => {
        if (!alive) return
        setMacro(r.series)
        setMacroFred(r.fred_available)
      })
      .catch(() => alive && setMacro([]))
    return () => {
      alive = false
    }
  }, [section])

  useEffect(() => {
    let alive = true
    if (section !== 'Options') return
    setChain(null)
    setChainError(null)
    api
      .optionsChain(symbol)
      .then((r) => alive && setChain(r))
      .catch((e) => alive && setChainError(String(e)))
    return () => {
      alive = false
    }
  }, [section, symbol])

  useEffect(() => {
    if (!el.current || candles.length === 0) return
    // lightweight-charts parses colours in JS, so it cannot take `var()` — every
    // colour here has to be resolved to a concrete rgb() string first.
    const ch = createChart(el.current, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: 'transparent' }, textColor: chartColor('dim') },
      grid: { vertLines: { color: chartColor('edge', 0.4) }, horzLines: { color: chartColor('edge', 0.4) } },
    })
    const s = ch.addCandlestickSeries({
      upColor: chartColor('pos'), downColor: chartColor('neg'), borderVisible: false,
      wickUpColor: chartColor('pos'), wickDownColor: chartColor('neg'),
    })
    s.setData(candles.map((c) => ({ time: c.time as UTCTimestamp, open: c.open, high: c.high, low: c.low, close: c.close })))
    chart.current = ch
    series.current = s
    return () => { ch.remove(); chart.current = null; series.current = null }
  }, [candles])

  const submitOrder = () => {
    const qty = Number(order.quantity)
    if (!qty || qty <= 0) { setError('enter a quantity'); return }
    setError(null)
    api.placeOrder({
      symbol, side: order.side as 'buy' | 'sell', quantity: qty, order_type: 'market',
      time_in_force: 'day', stop_loss: order.stop ? Number(order.stop) : null,
    }).then((o) => {
      setOutcome(o)
      setError(null)
    }).catch((e) => setError(String(e)))
  }

  const q = data?.quote
  const last = q?.last
  const prev = q?.prev_close
  const chg = q?.change
  const chgPct = q?.change_pct

  return (
    <div className="flex h-full flex-col">
      <div className="border-b border-edge px-3 py-2">
        <div className="flex flex-wrap items-center gap-2 font-mono text-[11px]">
          <input value={input} onChange={(e) => setInput(e.target.value.toUpperCase())} onKeyDown={(e) => { if (e.key === 'Enter') setSymbol(input) }} onBlur={() => setSymbol(input)} spellCheck={false}
            className="w-24 border border-edge bg-panel2 px-2 py-1 text-xs text-fg outline-none focus:border-live" />
          <span className="text-fg">{data?.name ?? symbol}</span>
          <span className="text-dim">{data?.exchange ?? ''}</span>
          <div className="ml-auto flex items-center gap-2">
            <button onClick={() => setOrder((o) => ({ ...o, side: 'buy' }))} className={`border px-3 py-1 ${order.side === 'buy' ? 'border-pos text-pos' : 'text-dim'}`}>Buy</button>
            <button onClick={() => setOrder((o) => ({ ...o, side: 'sell' }))} className={`border px-3 py-1 ${order.side === 'sell' ? 'border-neg text-neg' : 'text-dim'}`}>Sell</button>
            <button onClick={runBacktest} className="border border-edge px-2 text-dim hover:text-fg" title="Backtest — runs the StrategyAgent gate on this ticker">Backtest</button>
            <button onClick={exportCsv} disabled={!candles.length} className="border border-edge px-2 text-dim disabled:opacity-40" title="Export the loaded candles as CSV">CSV</button>
          </div>
        </div>
        {q && (
          <div className="mt-1 flex flex-wrap items-baseline gap-3 font-mono text-xs">
            <span className="num text-2xl text-fg">{fmtNum(last ?? 0, 2)}</span>
            {chg != null && <span className={`num ${COLOR[signOf(chg)]}`}>{fmtNum(chg, 2)} ({chgPct != null ? fmtPct(chgPct * 100) : '—'})</span>}
            <span className="text-dim">O {fmtNum(q.open ?? 0, 2)} · H {fmtNum(q.high ?? 0, 2)} · L {fmtNum(q.low ?? 0, 2)} · PC {fmtNum(prev ?? 0, 2)}</span>
            <span className="text-dim">Vol {q.volume != null ? fmtBig(q.volume) : '—'}</span>
            <span className="text-dim">Mkt cap {fmtBig(q.market_cap)}</span>
            <span className="text-dim">· {data?.currency}</span>
          </div>
        )}
      </div>

      <div className="flex min-h-0 flex-1">
        <nav className="w-36 shrink-0 border-r border-edge bg-panel py-2">
          {NAV.map((n) => (
            <button key={n} onClick={() => setSection(n)} className={`block w-full px-3 py-1 text-left font-mono text-[11px] ${n === section ? 'border-l-2 border-live text-live' : 'text-dim hover:text-fg'}`}>{n}</button>
          ))}
        </nav>

        <div className="min-w-0 flex-1 overflow-auto p-3">
          {error && <div className="panel mb-3 border-neg p-2 font-mono text-xs text-neg">{error}</div>}
          {!data && !error && (
            <div className="panel mb-3 p-3 font-mono text-xs text-dim">LOADING {symbol} …</div>
          )}
          {data?.error && <div className="panel mb-3 border-warn p-2 font-mono text-xs text-warn">{data.error}</div>}
          {data?.note && <div className="panel mb-3 border-warn p-2 font-mono text-xs text-warn">{data.note}</div>}
          {backtest && (
            <div className="panel mb-3 border-live p-2 font-mono text-xs text-live">
              Backtest {backtest.strategy} · {backtest.symbol} ({backtest.source}) — Sharpe {backtest.metrics.sharpe.toFixed(2)}, CAGR {(backtest.metrics.cagr * 100).toFixed(1)}%, {backtest.metrics.trades} trades, win {Math.round(backtest.metrics.win_rate * 100)}%, max DD {(backtest.metrics.max_drawdown * 100).toFixed(1)}%
            </div>
          )}

          {section === 'Overview' && data && !data.error && (
            <div className="grid grid-cols-1 gap-3 xl:grid-cols-3">
              <div className="flex flex-col gap-3">
                <div className="panel p-3">
                  <div className="label mb-1">Today's trading</div>
                  {[['Open', data.quote.open], ['High', data.quote.high], ['Low', data.quote.low], ['Prev close', data.quote.prev_close]].map(([l, v]) => (
                    <div key={l} className="flex justify-between border-b border-edge py-1 font-mono text-xs last:border-0"><span className="text-dim">{l}</span><span className="text-fg">{typeof v === 'number' ? fmtNum(v, 2) : v ?? '—'}</span></div>
                  ))}
                </div>
                <div className="panel p-3">
                  <div className="label mb-1">Valuation</div>
                  {[['P/E', data.valuation.pe], ['Fwd P/E', data.valuation.fwd_pe], ['PEG', data.valuation.peg], ['P/B', data.valuation.pb], ['Div yield', data.valuation.div_yield != null ? `${(data.valuation.div_yield * 100).toFixed(2)}%` : null], ['Beta', data.valuation.beta]].map(([l, v]) => (
                    <div key={l} className="flex justify-between border-b border-edge py-1 font-mono text-xs last:border-0"><span className="text-dim">{l}</span><span className="text-fg">{v == null ? '—' : String(v)}</span></div>
                  ))}
                </div>
                <div className="panel p-3">
                  <div className="label mb-1">Share stats</div>
                  {[['Shares out', data.share_stats.shares_out], ['Float', data.share_stats.float], ['Insiders', data.share_stats.insider_pct != null ? `${(data.share_stats.insider_pct * 100).toFixed(1)}%` : null], ['Institutions', data.share_stats.inst_pct != null ? `${(data.share_stats.inst_pct * 100).toFixed(1)}%` : null], ['Short', data.share_stats.short_pct != null ? `${(data.share_stats.short_pct * 100).toFixed(1)}%` : null]].map(([l, v]) => (
                    <div key={l} className="flex justify-between border-b border-edge py-1 font-mono text-xs last:border-0"><span className="text-dim">{l}</span><span className="text-fg">{v == null ? '—' : String(v)}</span></div>
                  ))}
                </div>
              </div>

              <div className="flex flex-col gap-2 xl:col-span-2">
                <div className="panel p-3">
                  <div className="mb-2 flex items-center gap-2">
                    <span className="label">{symbol} · {data.name}</span>
                    <span className="ml-auto flex gap-1">
                      {PERIODS.map((p) => (
                        <button key={p.label} onClick={() => setPeriod(p.value)} className={`border border-edge px-1.5 text-[10px] text-dim hover:text-fg ${period === p.value ? 'text-live' : ''}`}>{p.label}</button>
                      ))}
                    </span>
                  </div>
                  <div ref={el} className="h-72 w-full" />
                </div>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <div className="panel p-3">
                    <div className="label mb-1">Analyst targets</div>
                    {[['High', data.analyst.high], ['Mean', data.analyst.mean], ['Low', data.analyst.low], ['Count', data.analyst.count]].map(([l, v]) => (
                      <div key={l} className="flex justify-between border-b border-edge py-1 font-mono text-xs last:border-0"><span className="text-dim">{l}</span><span className="text-fg">{v == null ? '—' : String(v)}</span></div>
                    ))}
                    <div className="mt-1 font-mono text-[10px] text-accent">Consensus: {data.analyst.consensus ?? '—'}</div>
                  </div>
                  <div className="panel p-3">
                    <div className="label mb-1">52-week range</div>
                    {[['High', data.range.high_52w], ['Low', data.range.low_52w], ['Today high', data.range.today_high], ['Today low', data.range.today_low]].map(([l, v]) => (
                      <div key={l} className="flex justify-between border-b border-edge py-1 font-mono text-xs last:border-0"><span className="text-dim">{l}</span><span className="text-fg">{typeof v === 'number' ? fmtNum(v, 2) : v ?? '—'}</span></div>
                    ))}
                  </div>
                  <div className="panel p-3">
                    <div className="label mb-1">Profitability</div>
                    {[['Margins', data.profitability.margins != null ? `${(data.profitability.margins * 100).toFixed(1)}%` : null], ['ROA', data.profitability.roa != null ? `${(data.profitability.roa * 100).toFixed(1)}%` : null], ['ROE', data.profitability.roe != null ? `${(data.profitability.roe * 100).toFixed(1)}%` : null]].map(([l, v]) => (
                      <div key={l} className="flex justify-between border-b border-edge py-1 font-mono text-xs last:border-0"><span className="text-dim">{l}</span><span className="text-fg">{v ?? '—'}</span></div>
                    ))}
                  </div>
                  <div className="panel p-3">
                    <div className="label mb-1">Growth</div>
                    {[['Earnings', data.growth.earnings != null ? `${(data.growth.earnings * 100).toFixed(1)}%` : null], ['Revenue', data.growth.revenue != null ? `${(data.growth.revenue * 100).toFixed(1)}%` : null]].map(([l, v]) => (
                      <div key={l} className="flex justify-between border-b border-edge py-1 font-mono text-xs last:border-0"><span className="text-dim">{l}</span><span className="text-fg">{v ?? '—'}</span></div>
                    ))}
                  </div>
                </div>

                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <div className="panel p-3">
                    <div className="label mb-2">Scorecard · {summaryOf(scores(data))}</div>
                    <Radar values={scores(data)} />
                    <div className="grid grid-cols-2 gap-1 font-mono text-[10px] text-dim">
                      {scores(data).map((s) => <span key={s.name} className="flex justify-between"><span>{s.name}</span><span className="text-fg">{(s.value * 100).toFixed(0)}</span></span>)}
                    </div>
                  </div>
                  <div className="panel p-3">
                    <div className="label mb-2">Where the price stands</div>
                    {data.range.high_52w != null && data.range.low_52w != null && (
                      <div className="mb-4">
                        <div className="mb-1 flex justify-between font-mono text-[10px] text-dim"><span>{fmtNum(data.range.low_52w, 0)}</span><span>{fmtNum(data.range.high_52w, 0)}</span></div>
                        <div className="relative h-1.5 w-full bg-panel2">
                          {(() => { const lo = data.range.low_52w, hi = data.range.high_52w, p = last ?? 0; const t = Math.max(0, Math.min(1, (p - lo) / (hi - lo || 1))); return <span className="absolute top-0 h-1.5 w-0.5 bg-live" style={{ left: `${t * 100}%` }} /> })()}
                        </div>
                        <div className="mt-1 font-mono text-[10px] text-dim">last {fmtNum(last ?? 0, 2)}</div>
                      </div>
                    )}
                    <div className="mt-3">
                      <div className="label mb-1">Order ticket · {order.side.toUpperCase()} via RiskAgent</div>
                      <div className="flex items-center gap-2">
                        <input value={order.quantity} onChange={(e) => setOrder({ ...order, quantity: e.target.value })} placeholder="qty" className="w-16 border border-edge bg-panel2 px-2 py-1 font-mono text-xs text-fg" />
                        <input value={order.stop} onChange={(e) => setOrder({ ...order, stop: e.target.value })} placeholder="stop" className="w-20 border border-edge bg-panel2 px-2 py-1 font-mono text-xs text-fg" />
                        <button onClick={submitOrder} className="border border-live px-3 py-1 text-live">Submit</button>
                      </div>
                      {outcome && (
                        <div className="mt-2 font-mono text-[11px]">
                          <span className={outcome.status === 'submitted' ? 'text-pos' : outcome.status === 'blocked' ? 'text-neg' : 'text-warn'}>{outcome.status}</span>
                          {outcome.blockers.length > 0 && <span className="text-neg"> · {outcome.blockers.join('; ')}</span>}
                          {outcome.fill && <span className="text-pos"> · filled {outcome.fill.order_id}</span>}
                        </div>
                      )}
                    </div>
                  </div>
                </div>
              </div>
            </div>
          )}

          {section === 'Financials' && data && !data.error && <Financials data={data} />}
          {section === 'Quality' && data && !data.error && <Quality data={data} />}
          {section === 'Valuation' && data && !data.error && <Valuation data={data} />}
          {section === 'Relationships' && (
            rel == null ? <Loading label="relationships" /> :
            rel.error ? <Notice>{rel.error}</Notice> :
            <Relationships rel={rel} />
          )}
          {section === 'Filings' && (
            fil == null ? <Loading label="filings" /> :
            fil.error ? <Notice>{fil.error}</Notice> :
            <Filings fil={fil} />
          )}
          {section === 'News' && (
            feed == null ? <Loading label="news" /> :
            feed.error ? <Notice>{feed.error}</Notice> :
            <News feed={feed} />
          )}
          {section === 'Technicals' && (
            tech == null ? <Loading label="technicals" /> :
            tech.error ? <Notice>{tech.error}</Notice> :
            <Technicals tech={tech} />
          )}
          {section === 'Risk' && data && !data.error && (
            tech == null ? (
              <Loading label="risk inputs" />
            ) : (
              <>
                {tech.error && (
                  <Notice>Daily bars unavailable ({tech.error}) — beta only.</Notice>
                )}
                <Risk data={data} tech={tech.error ? null : tech} />
              </>
            )
          )}
          {section === 'Options' && (
            chainError ? <Notice>{chainError}</Notice> :
            chain == null ? <Loading label="options chain" /> :
            <Options data={chain} />
          )}
          {section === 'Macro' && <Macro series={macro} fredAvailable={macroFred} />}
          {section === 'Quant Lab' && <StrategyLab />}
        </div>
      </div>
    </div>
  )
}