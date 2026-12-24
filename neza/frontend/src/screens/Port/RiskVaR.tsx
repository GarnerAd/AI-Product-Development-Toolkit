import type { Greeks, RiskContribution, VaRPanel } from '../../lib/types'

const METHOD_LABEL: Record<string, string> = {
  historical: 'Historical',
  parametric: 'Parametric',
  monte_carlo: 'Monte Carlo',
}

/**
 * VaR, calibration and greeks for whichever book is loaded.
 *
 * `varPanel` is null when there is nothing to measure (no positions, or too
 * little shared history); `greeks` is null when the book holds no options,
 * which is the normal case for a linear account.
 */
export default function RiskVaR({
  greeks,
  varPanel,
  note,
  method,
  contributions,
}: {
  greeks: Greeks | null
  varPanel: VaRPanel | null
  note?: string
  method?: string
  contributions?: RiskContribution[]
}) {
  const methods = ['historical', 'parametric', 'monte_carlo'].map((method) => ({
    method,
    p95: varPanel?.methods.find((m) => m.method === method && m.confidence === 0.95),
    p99: varPanel?.methods.find((m) => m.method === method && m.confidence === 0.99),
  }))

  const greekRows: [string, string][] = greeks
    ? [
        ['Delta', `$${greeks.delta.toLocaleString()}`],
        ['Gamma', `$${greeks.gamma.toLocaleString()}`],
        ['Vega', `$${greeks.vega.toLocaleString()} / 1pt`],
        ['Theta', `$${greeks.theta.toLocaleString()} / day`],
      ]
    : []

  return (
    <div className="grid grid-cols-1 gap-3">
      <div className="panel overflow-auto">
        <div className="label px-3 pt-2">
          Value-at-Risk · 1-day
          {varPanel ? ` · NAV $${varPanel.nav.toLocaleString()}` : ''}
        </div>

        {varPanel ? (
          <>
            <table className="mt-1 w-full font-mono text-xs">
              <thead>
                <tr className="border-b border-edge text-dim">
                  <th className="px-3 py-2 text-left font-medium">Method</th>
                  <th className="px-3 py-2 text-right font-medium">95% VaR</th>
                  <th className="px-3 py-2 text-right font-medium">99% VaR</th>
                </tr>
              </thead>
              <tbody>
                {methods.map((row) => (
                  <tr key={row.method} className="border-b border-edge text-fg">
                    <td className="px-3 py-1.5">{METHOD_LABEL[row.method]}</td>
                    <td className="px-3 py-1.5 text-right">
                      ${row.p95 ? row.p95.value_usd.toLocaleString() : '—'}
                      <span className="text-dim">
                        {' '}
                        ({row.p95 ? (row.p95.value_pct * 100).toFixed(2) : 0}%)
                      </span>
                    </td>
                    <td className="px-3 py-1.5 text-right">
                      ${row.p99 ? row.p99.value_usd.toLocaleString() : '—'}
                      <span className="text-dim">
                        {' '}
                        ({row.p99 ? (row.p99.value_pct * 100).toFixed(2) : 0}%)
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="border-t border-edge px-3 py-2 font-mono text-[11px] text-dim">
              Kupiec test p-value:{' '}
              <span className={varPanel.kupiec.p_value < 0.05 ? 'text-neg' : 'text-pos'}>
                {varPanel.kupiec.p_value.toFixed(3)}
              </span>{' '}
              · {varPanel.kupiec.breaches} breaches / {varPanel.kupiec.observations} obs · 95%
              confidence
            </div>
          </>
        ) : (
          <div className="px-3 py-3 font-mono text-xs text-dim">
            Not enough history to estimate VaR for the current book.
          </div>
        )}

        {note && (
          <div className="border-t border-edge px-3 py-2 font-mono text-[11px] text-warn" title={method}>
            {note}
          </div>
        )}
      </div>

      {contributions && contributions.length > 0 && (
        <div className="panel overflow-auto">
          <div className="label px-3 pt-2">Risk contribution · 1-day variance</div>
          <table className="mt-1 w-full font-mono text-xs">
            <thead>
              <tr className="border-b border-edge text-dim">
                <th className="px-3 py-2 text-left font-medium">Symbol</th>
                <th className="px-3 py-2 text-right font-medium">Weight</th>
                <th
                  className="px-3 py-2 text-right font-medium"
                  title="Share of portfolio variance: w·(Σw)/σ². Sums to 100% across holdings; cash has none."
                >
                  Risk share
                </th>
                <th className="px-3 py-2 text-right font-medium">Ann. vol</th>
                <th
                  className="px-3 py-2 text-right font-medium"
                  title="What sizing weights proportional to 1/vol would give instead. Ignores correlations — a reference, not a recommendation."
                >
                  Inv-vol wt
                </th>
                <th
                  className="px-3 py-2 text-right font-medium"
                  title="Weight minus inverse-vol weight. Positive = the book holds more of it than 1/vol would."
                >
                  Δ
                </th>
              </tr>
            </thead>
            <tbody>
              {[...contributions]
                .sort((a, b) => (b.risk_share ?? -1) - (a.risk_share ?? -1))
                .map((row) => {
                  // More than 1.5× its own weight in risk says a position is the
                  // book's main risk even though it does not look like it.
                  const concentrated =
                    row.risk_share != null && row.weight > 0 && row.risk_share > row.weight * 1.5
                  return (
                    <tr key={row.symbol} className="border-b border-edge text-fg">
                      <td className="px-3 py-1.5">{row.symbol}</td>
                      <td className="px-3 py-1.5 text-right">{(row.weight * 100).toFixed(1)}%</td>
                      <td
                        className={`px-3 py-1.5 text-right ${concentrated ? 'text-warn' : ''}`}
                        title={concentrated ? 'Carries more than 1.5× its weight in risk' : undefined}
                      >
                        {row.risk_share == null ? '—' : `${(row.risk_share * 100).toFixed(1)}%`}
                      </td>
                      <td className="px-3 py-1.5 text-right">{(row.ann_vol * 100).toFixed(1)}%</td>
                      <td className="px-3 py-1.5 text-right text-dim">
                        {(row.inverse_vol_weight * 100).toFixed(1)}%
                      </td>
                      <td
                        className={`px-3 py-1.5 text-right ${
                          row.overweight == null
                            ? 'text-dim'
                            : row.overweight > 0
                              ? 'text-neg'
                              : 'text-pos'
                        }`}
                      >
                        {row.overweight == null
                          ? '—'
                          : `${row.overweight > 0 ? '+' : ''}${(row.overweight * 100).toFixed(1)}%`}
                      </td>
                    </tr>
                  )
                })}
            </tbody>
          </table>
          <div className="border-t border-edge px-3 py-2 font-mono text-[11px] text-dim">
            Risk share is each holding's slice of measured variance, not a forecast. Inverse-vol
            weight is the 1/vol alternative for comparison only.
          </div>
        </div>
      )}

      {greeks ? (
        <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
          {greekRows.map(([label, value]) => (
            <div key={label} className="panel flex flex-col gap-1 p-3">
              <div className="label">{label}</div>
              <div className="num text-xl text-fg">{value}</div>
            </div>
          ))}
        </div>
      ) : (
        <div className="panel p-3 font-mono text-[11px] text-dim">
          No options in the book — delta, gamma, vega and theta do not apply.
        </div>
      )}
    </div>
  )
}
