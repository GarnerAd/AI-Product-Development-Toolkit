import type { BacktestMetrics } from '../../lib/types'
import { fmtPct, signOf, type Sign } from '../../lib/format'

const COLOR: Record<Sign, string> = { pos: 'text-pos', neg: 'text-neg', flat: 'text-dim' }

function Metric({
  label,
  value,
  sign,
  title,
}: {
  label: string
  value: string
  sign: Sign
  title?: string
}) {
  return (
    <div className="panel flex flex-col gap-1 p-3" title={title}>
      <div className="label">{label}</div>
      <div className={`num text-2xl ${COLOR[sign]}`}>{value}</div>
    </div>
  )
}

export default function MetricCards({ m }: { m: BacktestMetrics }) {
  // deflated_sharpe is a probability, not a ratio: PSR against the best Sharpe
  // you would expect from luck across this strategy's n_trials configurations.
  // The trial count is part of the label because it sets the bar — roughly
  // sqrt(2·ln N), so 12 trials already demand a Sharpe near 2.2 before this
  // reads above zero.
  const dsr = m.deflated_sharpe
  const rf = `${(m.risk_free * 100).toFixed(1)}%`
  const trials = `${m.n_trials} trial${m.n_trials === 1 ? '' : 's'}`
  const bar = Math.sqrt(2 * Math.log(Math.max(m.n_trials, 2))).toFixed(1)
  const dsrNote =
    m.n_trials === 1
      ? 'Single configuration, so no multiple-testing haircut applies: this is P(SR > 0). It confirms the sign of the Sharpe, not that the strategy was found by search.'
      : `Probability the observed Sharpe beats the best expected from luck across ${trials} (Bailey & López de Prado). The bar is ~sqrt(2·ln ${m.n_trials}) ≈ ${bar}, so a Sharpe below that always reads 0%. Needs ~95% to be credible.`
  return (
    <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
      <Metric label="CAGR (net)" value={fmtPct(m.cagr * 100)} sign={signOf(m.cagr)} />
      <Metric
        label={`Deflated Sharpe · ${trials}`}
        value={`${(dsr * 100).toFixed(1)}%`}
        sign={dsr >= 0.95 ? 'pos' : dsr >= 0.5 ? 'flat' : 'neg'}
        title={dsrNote}
      />
      <Metric label="Max Drawdown" value={`${(m.max_drawdown * 100).toFixed(1)}%`} sign={signOf(m.max_drawdown)} />
      <Metric
        label={`Alpha (rf ${rf})`}
        value={fmtPct(m.alpha * 100)}
        sign={signOf(m.alpha)}
        title="CAPM alpha annualized against the benchmark, net of the risk-free rate."
      />
    </div>
  )
}