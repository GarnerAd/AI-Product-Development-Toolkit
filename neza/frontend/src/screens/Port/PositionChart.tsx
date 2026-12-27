import { useEffect, useMemo, useRef, useState } from 'react'
import {
  ColorType, LineStyle, createChart,
  type IChartApi, type IPriceLine, type ISeriesApi, type MouseEventParams, type UTCTimestamp,
} from 'lightweight-charts'
import { api } from '../../lib/api'
import { fmtNum, parseTs } from '../../lib/format'
import { chartColor } from '../../lib/theme'
import type { Candle, ExitPlanView } from '../../lib/types'

type Period = '1mo' | '3mo' | '6mo' | '1y'
const PERIODS: { value: Period; label: string }[] = [
  { value: '1mo', label: '1M' }, { value: '3mo', label: '3M' },
  { value: '6mo', label: '6M' }, { value: '1y', label: '1Y' },
]
type Interval = '5m' | '15m' | '1h' | '1d'
const INTERVALS: { value: Interval; label: string }[] = [
  { value: '5m', label: '5M' }, { value: '15m', label: '15M' },
  { value: '1h', label: '1H' }, { value: '1d', label: 'D' },
]

function dp(price: number): number {
  return price < 1 ? 6 : price < 10 ? 4 : 2
}

/** Local date + time for a backend timestamp; '' when it will not parse. */
function stamp(iso: string | null | undefined): string {
  if (!iso) return ''
  const d = parseTs(iso)
  if (Number.isNaN(d.getTime())) return ''
  return d.toLocaleString(undefined, {
    day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit',
  })
}

/**
 * The bars a plan's levels belong to: the bar the plan was opened in, and every
 * one after it.
 *
 * A level is a promise made on a date, so it must not be drawn across candles
 * that predate it. A price line spans the whole pane whatever the position's
 * age — DOGE/USD's 25 Dec target of 0.0596 was painted over 8 Dec bars and read
 * as "the target was touched and never taken", when there was neither a
 * position nor a target on the 8th. The levels are series clipped to `opened_at`
 * instead, and the header says when the plan started.
 *
 * The bar that *contains* `opened_at` is kept: a candle is stamped at its open,
 * so a plan opened at 22:08 has no bar of its own on the daily interval and the
 * level would vanish from the 1D chart until the next one printed.
 */
function planBars(candles: Candle[], plan: ExitPlanView | null): Candle[] {
  if (!plan) return []
  const opened = parseTs(plan.opened_at).getTime() / 1000
  if (!Number.isFinite(opened)) return candles
  const first = candles.findIndex((c) => c.time >= opened)
  if (first < 0) return candles.slice(-1)      // opened inside the last bar shown
  return candles.slice(Math.max(first - 1, 0))
}

/**
 * A position's chart with its exit contract drawn on it: entry, stop-loss,
 * take-profit and the live last price as horizontal lines. The plan is the
 * PositionManager's ledger row; the last price updates with every portfolio
 * poll so the lines move with the book. The three plan levels are clipped to
 * the plan's own life (`opened_at`) so a level can never appear to predate the
 * position that owns it.
 */
export default function PositionChart({
  symbol, plan, lastPrice,
}: {
  symbol: string
  plan: ExitPlanView | null
  lastPrice: number | null
}) {
  const el = useRef<HTMLDivElement>(null)
  const series = useRef<ISeriesApi<'Candlestick'> | null>(null)
  const planSeries = useRef<ISeriesApi<'Line'>[]>([])
  const lastLine = useRef<IPriceLine | null>(null)
  const lastCandle = useRef<Candle | null>(null)
  const [candles, setCandles] = useState<Candle[]>([])
  const [period, setPeriod] = useState<Period>('3mo')
  const [interval, setIv] = useState<Interval>('1d')
  const [hover, setHover] = useState<Candle | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const chartRef = useRef<IChartApi | null>(null)
  const fitted = useRef(false)
  // The bars the plan's levels belong to — see `planBars`.
  const bars = useMemo(() => planBars(candles, plan), [candles, plan])

  useEffect(() => {
    let alive = true
    setCandles([])
    setHover(null)
    setErr(null)
    // Crypto loses its slash in a path param; the backend resolves the pair.
    const load = () => {
      api
        .candles(symbol.replace('/', ''), period, interval)
        .then((r) => alive && setCandles(r.candles))
        .catch((e) => alive && setErr(String(e)))
    }
    load()
    // Intraday buckets roll over: refetch so new bars appear (the data effect
    // pushes them into the existing chart, so the zoom survives the refresh).
    if (interval === '1d') return () => { alive = false }
    const id = window.setInterval(load, 60_000)
    return () => { alive = false; window.clearInterval(id) }
  }, [symbol, period, interval])

  // One chart per (symbol, interval, period); data is fed in separately so a
  // periodic refetch does not recreate the chart.
  useEffect(() => {
    if (!el.current) return
    const ch: IChartApi = createChart(el.current, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: 'transparent' }, textColor: chartColor('dim') },
      grid: { vertLines: { color: chartColor('edge', 0.4) }, horzLines: { color: chartColor('edge', 0.4) } },
    })
    const s = ch.addCandlestickSeries({
      upColor: chartColor('pos'), downColor: chartColor('neg'), borderVisible: false,
      wickUpColor: chartColor('pos'), wickDownColor: chartColor('neg'),
    })
    series.current = s
    chartRef.current = ch
    fitted.current = false
    // Hover readout: the candle under the crosshair, or nothing when away.
    const onMove = (param: MouseEventParams) => {
      if (param.time === undefined || !param.point) { setHover(null); return }
      const d = param.seriesData.get(s) as { open?: number; high?: number; low?: number; close?: number } | undefined
      if (!d || d.close == null) { setHover(null); return }
      setHover({
        time: param.time as number,
        open: d.open ?? d.close, high: d.high ?? d.close, low: d.low ?? d.close,
        close: d.close, volume: 0,
      })
    }
    ch.subscribeCrosshairMove(onMove)
    return () => {
      ch.unsubscribeCrosshairMove(onMove)
      series.current = null
      chartRef.current = null
      lastCandle.current = null
      planSeries.current = []
      lastLine.current = null
      ch.remove()
    }
  }, [symbol, interval, period])

  useEffect(() => {
    const s = series.current
    if (!s || candles.length === 0) return
    s.setData(candles.map((c) => ({ time: c.time as UTCTimestamp, open: c.open, high: c.high, low: c.low, close: c.close })))
    lastCandle.current = candles[candles.length - 1]
    if (!fitted.current) {
      chartRef.current?.timeScale().fitContent()
      fitted.current = true
    }
  }, [candles])

  // Live price: breathe the last candle and move the LAST line with it. The
  // ticks arrive over the WebSocket (chips ~1s, book ~5s), so this is the
  // part that makes the chart live rather than a daily snapshot.
  useEffect(() => {
    const s = series.current
    const c = lastCandle.current
    const price = lastPrice
    if (!s || !c || price == null || !(price > 0)) return
    const next: Candle = {
      ...c,
      high: Math.max(c.high, price),
      low: Math.min(c.low, price),
      close: price,
    }
    lastCandle.current = next
    s.update({ time: next.time as UTCTimestamp, open: next.open, high: next.high, low: next.low, close: next.close })
    const title = `LAST ${fmtNum(price, dp(price))}`
    if (lastLine.current) {
      lastLine.current.applyOptions({ price, title })
    } else {
      lastLine.current = s.createPriceLine({
        price, color: chartColor('live'), lineWidth: 2, lineStyle: LineStyle.Dashed, axisLabelVisible: true, title,
      })
    }
  }, [lastPrice, candles])

  // Plan levels: redrawn when the plan (a ratcheting stop) or the data changes.
  // They are line series over the bars the plan has existed for, not price
  // lines: a price line spans the whole pane, so a level opened yesterday was
  // drawn across last week's candles and looked like a promise that was broken.
  useEffect(() => {
    const ch = chartRef.current
    if (!ch) return
    for (const line of planSeries.current) ch.removeSeries(line)
    planSeries.current = []
    if (!plan || bars.length === 0) return
    const add = (price: number, color: string, title: string, style: LineStyle) => {
      const line = ch.addLineSeries({
        color, lineWidth: 1, lineStyle: style, title,
        // The default price line on a series is the same full-pane stroke.
        priceLineVisible: false,
        lastValueVisible: true,
        crosshairMarkerVisible: false,
        priceFormat: { type: 'price', precision: dp(price), minMove: 1 / 10 ** dp(price) },
      })
      line.setData(bars.map((c) => ({ time: c.time as UTCTimestamp, value: price })))
      planSeries.current.push(line)
    }
    add(plan.entry, chartColor('dim'), `ENTRY ${fmtNum(plan.entry, dp(plan.entry))}`, LineStyle.Dotted)
    add(plan.stop, chartColor('neg'), `STOP ${fmtNum(plan.stop, dp(plan.stop))}`, LineStyle.Solid)
    add(plan.target, chartColor('pos'), `TARGET ${fmtNum(plan.target, dp(plan.target))}`, LineStyle.Solid)
  }, [plan, bars])

  const r = useMemo(
    () => (plan && lastPrice != null && plan.risk_per_unit > 0
      ? (plan.side === 'buy' ? 1 : -1) * (lastPrice - plan.entry) / plan.risk_per_unit
      : null),
    [plan, lastPrice],
  )
  const toStop = plan && lastPrice ? ((plan.stop - lastPrice) / lastPrice) * 100 : null
  const toTarget = plan && lastPrice ? ((plan.target - lastPrice) / lastPrice) * 100 : null

  return (
    <div className="panel p-3">
      <div className="mb-2 flex flex-wrap items-baseline gap-x-3 gap-y-1 font-mono text-[11px]">
        <span className="label">{symbol} · exit levels</span>
        {plan ? (
          <>
            <span className="text-dim">entry <span className="text-fg">{fmtNum(plan.entry, dp(plan.entry))}</span></span>
            <span className="text-dim">
              stop <span className="text-neg">{fmtNum(plan.stop, dp(plan.stop))}</span>
              {toStop != null && <span> ({toStop.toFixed(1)}% away)</span>}
            </span>
            <span className="text-dim">
              target <span className="text-pos">{fmtNum(plan.target, dp(plan.target))}</span>
              {toTarget != null && <span> ({toTarget.toFixed(1)}%)</span>}
            </span>
            <span className="text-dim">
              levels since <span className="text-fg">{stamp(plan.opened_at) || '—'}</span>
            </span>
            <span className="text-dim">{plan.strategy_id ?? '—'}</span>
          </>
        ) : (
          <span className="text-dim">No exit plan for this position — no stop/target lines are set.</span>
        )}
        <span className="ml-auto flex items-center gap-1">
          {INTERVALS.map((iv) => (
            <button
              key={iv.value}
              onClick={() => setIv(iv.value)}
              title="Candle interval"
              className={`border border-edge px-1.5 py-0.5 text-[10px] ${interval === iv.value ? 'text-live' : 'text-dim hover:text-fg'}`}
            >
              {iv.label}
            </button>
          ))}
          {interval === '1d' && (
            <>
              <span className="mx-1 text-dim">·</span>
              {PERIODS.map((p) => (
                <button
                  key={p.value}
                  onClick={() => setPeriod(p.value)}
                  className={`border border-edge px-1.5 py-0.5 text-[10px] ${period === p.value ? 'text-live' : 'text-dim hover:text-fg'}`}
                >
                  {p.label}
                </button>
              ))}
            </>
          )}
        </span>
      </div>
      <div className="mb-1 flex min-h-4 flex-wrap items-baseline gap-x-3 font-mono text-[11px] text-dim">
        {hover ? (
          <>
            <span className="text-fg">{new Date(hover.time * 1000).toLocaleDateString()}</span>
            <span>O <span className="text-fg">{fmtNum(hover.open, dp(hover.close))}</span></span>
            <span>H <span className="text-fg">{fmtNum(hover.high, dp(hover.close))}</span></span>
            <span>L <span className="text-fg">{fmtNum(hover.low, dp(hover.close))}</span></span>
            <span>C <span className={hover.close >= hover.open ? 'text-pos' : 'text-neg'}>{fmtNum(hover.close, dp(hover.close))}</span></span>
          </>
        ) : lastPrice != null ? (
          <>
            <span>last <span className="text-fg">{fmtNum(lastPrice, dp(lastPrice))}</span></span>
            {r != null && <span className={r >= 0 ? 'text-pos' : 'text-neg'}>{r >= 0 ? '+' : ''}{r.toFixed(2)}R</span>}
            <span className="ml-auto flex items-center gap-1 text-live">
              <span className="inline-block h-1.5 w-1.5 animate-pulse rounded-full bg-live" />
              LIVE
            </span>
          </>
        ) : null}
      </div>
      {err && <div className="font-mono text-xs text-neg">{err}</div>}
      {!candles.length && !err && <div className="font-mono text-xs text-dim">LOADING …</div>}
      <div ref={el} className="h-72 w-full" />
    </div>
  )
}
