import type { BacktestMetrics, OptimizationResponse } from '../../lib/types'

function Block({ label, value, note }: { label: string; value: string; note: string }) {
  return (
    <div className="panel flex flex-col gap-1 p-3">
      <div className="label">{label}</div>
      <div className="num text-2xl text-fg">{value}</div>
      <div className="max-w-xs text-[11px] leading-snug text-dim">{note}</div>
    </div>
  )
}

export default function AntiOverfit({
  m,
  opt,
}: {
  m: BacktestMetrics | null
  opt: OptimizationResponse | null
}) {
  return (
    <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
      <Block
        label="PSR"
        value={m ? `${(m.psr * 100).toFixed(0)}%` : '—'}
        note="Probability the true Sharpe is positive, adjusted for skew and kurtosis (Bailey & López de Prado)."
      />
      <Block
        label="Deflated Sharpe"
        value={m ? `${(m.deflated_sharpe * 100).toFixed(1)}%` : '—'}
        note={
          m
            ? m.n_trials === 1
              ? 'Single configuration: no multiple-testing haircut applies, so this is P(SR > 0) — it confirms the sign of the Sharpe, not that a search found it.'
              : `PSR against the best Sharpe expected from luck across ${m.n_trials} trials (bar ≈ ${Math.sqrt(2 * Math.log(Math.max(m.n_trials, 2))).toFixed(1)}). Multiple-testing haircut, so 0% means "below the bar", not "proven worthless".`
            : 'PSR against the best Sharpe expected from luck across every trial in the sweep (multiple-testing haircut).'
        }
      />
      <Block
        label="Up days (in-market)"
        value={m ? `${(m.win_rate * 100).toFixed(0)}%` : '—'}
        note="Share of in-market days that closed positive. Not a per-trade win rate; compare with the trade count before reading anything into it."
      />
      <Block
        label="PBO"
        value={opt ? `${(opt.pbo * 100).toFixed(0)}%` : '—'}
        note="Probability of backtest overfitting (CSCV). Lower is better; above ~50% is a red flag. Run Optimize to compute."
      />
      <Block
        label="CPCV"
        value={opt ? `${opt.cpcv_mean.toFixed(2)} · ${Math.round(opt.cpcv_prob_positive * 100)}% > 0` : '—'}
        note="Out-of-sample Sharpe across purged folds for the selected configuration."
      />
    </div>
  )
}