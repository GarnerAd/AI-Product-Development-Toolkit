import { useCallback, useEffect, useState } from 'react'
import { api } from '../lib/api'
import type {
  BacktestMetrics,
  BacktestResponse,
  OptimizationResponse,
  StrategyInfo,
  VolSurfaceResponse,
} from '../lib/types'
import EquityChart from '../components/EquityChart'
import AntiOverfit from './Btst/AntiOverfit'
import MetricCards from './Btst/MetricCards'
import QlibModel from './Btst/QlibModel'
import StrategyLab from './Btst/StrategyLab'
import Sweep from './Btst/Sweep'
import VolSurface from './Btst/VolSurface'

type Tab = 'report' | 'sweep' | 'vol' | 'overfit' | 'lab' | 'model'

const TAB_LABELS: Record<Tab, string> = {
  report: 'Report',
  sweep: 'Optimize Sweep',
  vol: 'Vol Surface',
  overfit: 'Anti-overfit',
  lab: 'Strategy Lab',
  model: 'Model',
}

function StatsTable({ m }: { m: BacktestMetrics }) {
  // Sharpe and alpha are excess-of-cash unless a risk-free rate is configured,
  // so the rate is named in the label instead of being assumed.
  const rf = `${(m.risk_free * 100).toFixed(1)}%`
  const rows: [string, string, string?][] = [
    [`Sharpe (rf ${rf})`, m.sharpe.toFixed(2), 'Return-to-volatility ratio in excess of the risk-free rate.'],
    [
      `Deflated Sharpe (${m.n_trials} trials)`,
      `${(m.deflated_sharpe * 100).toFixed(1)}%`,
      'Probability the Sharpe beats the best expected from luck across the parameter trials. With N trials the bar is roughly sqrt(2·ln N), so a Sharpe below ~2 reads 0%.',
    ],
    ['Volatility (ann.)', `${(m.volatility * 100).toFixed(1)}%`],
    [
      'Up days (in-mkt)',
      `${(m.win_rate * 100).toFixed(0)}%`,
      'Share of in-market days that closed positive. Not a per-trade win rate — that needs closed-trade PnL.',
    ],
    ['Beta', m.beta.toFixed(2)],
    ['Trades', String(m.trades)],
    ['Final equity', `$${m.final_equity.toLocaleString()}`],
    [`Alpha (rf ${rf})`, `${(m.alpha * 100).toFixed(2)}%`, 'CAPM alpha annualized against the benchmark.'],
    ['Benchmark CAGR', `${(m.benchmark_cagr * 100).toFixed(2)}%`],
  ]
  return (
    <div className="panel grid grid-cols-2 gap-x-6 gap-y-1 p-3 sm:grid-cols-4">
      {rows.map(([k, v, title]) => (
        <div key={k} className="flex items-baseline justify-between gap-2" title={title}>
          <span className="label">{k}</span>
          <span className="num text-sm text-fg">{v}</span>
        </div>
      ))}
    </div>
  )
}

/** Warn when the strategy barely had a window in which to act. */
function WarmupNotice({ result }: { result: BacktestResponse }) {
  const firstSignal = Number(result.config?.first_signal_bar ?? 0)
  const tradable = Number(result.config?.tradable_bars ?? 0)
  const sessions = result.series.dates.length
  const degenerate = result.metrics.trades <= 1 || (tradable > 0 && tradable < 252)
  if (!degenerate) return null
  return (
    <div className="panel border-warn p-3 font-mono text-[11px] leading-snug text-warn">
      SAMPLE TOO SHORT: no entry signal for the first {firstSignal} of {sessions} bars, leaving{' '}
      {tradable} bars where a position could exist and {result.metrics.trades} trade
      {result.metrics.trades === 1 ? '' : 's'}. Sharpe, drawdown and beta here describe one
      position, not a strategy. Run a longer window.
    </div>
  )
}

export default function Btst() {
  const [strategies, setStrategies] = useState<StrategyInfo[]>([])
  const [strategy, setStrategy] = useState('momentum_12_1')
  const [symbol, setSymbol] = useState('SPY')
  const [symbolInput, setSymbolInput] = useState('SPY')
  const [tab, setTab] = useState<Tab>('report')
  const [result, setResult] = useState<BacktestResponse | null>(null)
  const [opt, setOpt] = useState<OptimizationResponse | null>(null)
  const [vol, setVol] = useState<VolSurfaceResponse | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  // A panel strategy trades a basket, so the symbol field does not apply: the
  // basket name (UNIVERSE / CRYPTO) is what the report is run against.
  const selected = strategies.find((s) => s.id === strategy)
  const basket = selected?.panel ? (selected.asset_class === 'crypto' ? 'CRYPTO' : 'UNIVERSE') : null
  const runSymbol = basket ?? symbol

  const run = useCallback(
    (sid: string) => {
      setLoading(true)
      setError(null)
      api
        .runBacktest({ strategy: sid, symbol: runSymbol })
        .then(setResult)
        .catch((e) => setError(String(e)))
        .finally(() => setLoading(false))
    },
    [runSymbol],
  )

  // Applying the symbol field re-runs the report, so what is on screen always
  // belongs to the symbol named in the header.
  const applySymbol = useCallback(() => {
    const next = symbolInput.trim().toUpperCase()
    if (!next) {
      setSymbolInput(symbol)
      return
    }
    setSymbolInput(next)
    setSymbol(next)
  }, [symbolInput, symbol])

  useEffect(() => {
    api.strategies().then((r) => {
      setStrategies(r.strategies)
      if (r.strategies.length) setStrategy(r.strategies[0].id)
    }).catch(() => {})
  }, [])

  // The vol surface follows the selected symbol, encoded because crypto pairs
  // carry a slash. The sweep belongs to the previous strategy/symbol, so it is
  // dropped too rather than shown under the new header.
  useEffect(() => {
    setVol(null)
    setOpt(null)
    api.volSurface(symbol).then(setVol).catch(() => {})
  }, [symbol])

  useEffect(() => {
    setOpt(null)
  }, [strategy])

  // Auto-run the selected strategy so the Report tab is never empty.
  useEffect(() => {
    if (strategy) run(strategy)
  }, [strategy, run])

  const optimize = () => {
    setLoading(true)
    setError(null)
    api
      .optimize({ strategy, symbol: runSymbol })
      .then((o) => {
        setOpt(o)
        setTab('sweep')
      })
      .catch((e) => setError(String(e)))
      .finally(() => setLoading(false))
  }

  return (
    <div className="flex h-full flex-col">
      <div className="flex flex-wrap items-center gap-3 border-b border-edge px-4 py-2">
        <select
          value={strategy}
          onChange={(e) => setStrategy(e.target.value)}
          className="border border-edge bg-panel2 px-3 py-1 font-mono text-xs text-fg"
        >
          {strategies.map((s) => (
            <option key={s.id} value={s.id}>
              {s.name}
            </option>
          ))}
        </select>
        {basket ? (
          <span
            className="flex items-center gap-1 font-mono text-[11px] text-dim"
            title="This strategy trades a basket, so every leg is backtested together on real bars."
          >
            BASKET
            <span className="border border-edge bg-panel2 px-2 py-1 text-accent">{basket}</span>
          </span>
        ) : (
          <label className="flex items-center gap-1 font-mono text-[11px] text-dim">
            SYMBOL
            <input
              value={symbolInput}
              onChange={(e) => setSymbolInput(e.target.value.toUpperCase())}
              onBlur={applySymbol}
              onKeyDown={(e) => {
                if (e.key === 'Enter') applySymbol()
              }}
              placeholder="SPY or BTC/USD"
              spellCheck={false}
              className="w-28 border border-edge bg-panel2 px-2 py-1 text-fg outline-none focus:border-live"
            />
          </label>
        )}
        {selected?.research && (
          <span
            className="border border-warn px-2 py-1 font-mono text-[10px] text-warn"
            title="Research only: the scores are refreshed by hand on the Model tab and the nightly review never scores this rule. It is not proposable — the strategy agent only reads live rules."
          >
            RESEARCH ONLY
          </span>
        )}
        <button
          onClick={() => run(strategy)}
          className={`btn ${loading ? 'text-dim' : 'border-live text-live'}`}
        >
          Run Backtest
        </button>
        <button
          onClick={optimize}
          className={`btn ${loading ? 'text-dim' : 'border-accent text-accent'}`}
        >
          Optimize
        </button>
        <span className="ml-auto flex items-center gap-2 font-mono text-[10px] text-dim">
          <span className="text-fg">{result ? result.symbol : symbol}</span>
          <span className={result?.source === 'real' ? 'text-live' : 'text-warn'}>
            {result ? (result.source === 'real' ? 'REAL BARS' : 'SYNTHETIC') : '…'}
          </span>
          {result && <span>{result.series.dates.length} SESSIONS</span>}
          {result?.basket && <span>{result.basket.length} LEGS</span>}
          <span title="Round-trip costs the equity curve was charged, per side.">
            {result
              ? `${result.config.slippage_bps ?? 5} bps slip + ${result.config.commission_bps ?? 2} bps comm`
              : 'costs per config'}
          </span>
        </span>
      </div>

      <div className="flex gap-1 border-b border-edge px-4 py-1.5">
        {(Object.keys(TAB_LABELS) as Tab[]).map((t) => (
          <button
            key={t}
            onClick={() => setTab(t)}
            className={`btn text-[10px] ${t === tab ? 'border-live text-live' : ''}`}
          >
            {TAB_LABELS[t]}
          </button>
        ))}
      </div>

      <div className="min-h-0 flex-1 overflow-auto p-4">
        {error && <div className="panel mb-3 p-3 font-mono text-xs text-neg">{error}</div>}
        {loading && <div className="mb-3 font-mono text-xs text-live">COMPUTING …</div>}

        {tab === 'report' && result && (
          <div className="grid grid-cols-1 gap-3">
            <WarmupNotice result={result} />
            <MetricCards m={result.metrics} />
            <EquityChart
              dates={result.series.dates}
              equity={result.series.equity}
              benchmark={result.series.benchmark}
              drawdown={result.series.drawdown}
            />
            <StatsTable m={result.metrics} />
          </div>
        )}
        {tab === 'report' && !result && !loading && (
          <div className="font-mono text-xs text-dim">LOADING …</div>
        )}

        {tab === 'sweep' &&
          (opt ? (
            <Sweep opt={opt} />
          ) : (
            <div className="panel flex flex-col items-start gap-2 p-4 font-mono text-xs text-dim">
              <span>No sweep yet for this strategy.</span>
              <button onClick={optimize} className="btn border-accent text-accent">
                Run Optimize
              </button>
            </div>
          ))}

        {tab === 'vol' && (vol ? <VolSurface vs={vol} /> : <div className="font-mono text-xs text-dim">LOADING …</div>)}

        {tab === 'overfit' && <AntiOverfit m={result?.metrics ?? null} opt={opt} />}

        {tab === 'lab' && <StrategyLab />}

        {tab === 'model' && <QlibModel />}
      </div>
    </div>
  )
}