import { fmtNum } from '../../lib/format'
import type { ResearchData, ResearchTechnicals } from '../../lib/types'
import { Note, Row, fmtFrac } from './parts'

export default function Risk({
  data,
  tech,
}: {
  data: ResearchData
  tech: ResearchTechnicals | null
}) {
  const vol = tech?.vol_60d ?? null
  // Normal approximation: 1.645 is the one-sided 95% z-score.
  const var95 = vol == null ? null : (1.645 * vol) / Math.sqrt(252)
  return (
    <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
      <div className="panel p-3">
        <div className="label mb-1">Single-name risk</div>
        <Row l="Beta (yfinance)" v={data.valuation.beta == null ? '—' : fmtNum(data.valuation.beta, 2)} />
        <Row l="Realised vol (60d, ann.)" v={fmtFrac(vol)} />
        <Row l="ATR 14 (% of price)" v={fmtFrac(tech?.atr_pct, 2)} />
        <Row l="Max drawdown (1y)" v={fmtFrac(tech?.max_drawdown_1y)} />
        <Row l="1-day 95% VaR" v={var95 == null ? '—' : fmtFrac(-var95, 2)} />
        <Row l="Drawdown from 52w high" v={fmtFrac(tech?.pct_from_high)} />
      </div>
      <div className="panel p-3">
        <div className="label mb-1">Reading it</div>
        <div className="font-mono text-xs text-dim">
          VaR uses a normal approximation — 1.645 × daily vol, where daily vol is the 60-session realised
          volatility annualised and divided by √252. It ignores fat tails and overnight gaps, so treat it
          as a typical bad day, not a worst case. Portfolio-level exposure lives in Portfolio → Risk.
        </div>
        <Note>
          {tech
            ? `Vol and range figures come from ${tech.bars ?? '—'} cached daily bars as of ${tech.as_of ?? '—'}.`
            : 'Vol and range figures need daily bars; none were available for this symbol.'}
        </Note>
      </div>
    </div>
  )
}
