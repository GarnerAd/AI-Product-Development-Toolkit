import { fmtNum } from '../../lib/format'
import type { ResearchData } from '../../lib/types'
import { Note, Row, fmtBig, fmtFrac } from './parts'

export default function Financials({ data }: { data: ResearchData }) {
  const f = data.financials
  const p = data.profile
  return (
    <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
      <div className="panel p-3">
        <div className="label mb-1">Income summary</div>
        <Row l="Revenue" v={fmtBig(f.revenue)} />
        <Row l="Gross margin" v={fmtFrac(f.gross_margins)} />
        <Row l="Operating margin" v={fmtFrac(f.operating_margins)} />
        <Row l="Net margin" v={fmtFrac(data.profitability.margins)} />
        <Row l="EBITDA" v={fmtBig(f.ebitda)} />
        <Row l="Free cash flow" v={fmtBig(f.free_cashflow)} />
        <Row l="EPS (trailing)" v={f.trailing_eps == null ? '—' : fmtNum(f.trailing_eps, 2)} />
        <Row l="EPS (forward)" v={f.forward_eps == null ? '—' : fmtNum(f.forward_eps, 2)} />
        <Row l="Revenue / share" v={f.revenue_per_share == null ? '—' : fmtNum(f.revenue_per_share, 2)} />
      </div>
      <div className="panel p-3">
        <div className="label mb-1">Balance sheet</div>
        <Row l="Total debt" v={fmtBig(f.total_debt)} />
        <Row l="Cash" v={fmtBig(f.total_cash)} />
        <Row
          l="Debt / equity"
          // yfinance reports the ratio as a percentage: 154.0 means 1.54x.
          v={f.debt_to_equity == null ? '—' : `${(f.debt_to_equity / 100).toFixed(2)}x`}
        />
        <Row l="Current ratio" v={f.current_ratio == null ? '—' : fmtNum(f.current_ratio, 2)} />
        <Row l="Book value / share" v={f.book_value == null ? '—' : fmtNum(f.book_value, 2)} />
        <Row l="Market cap" v={fmtBig(data.quote.market_cap)} />
        <Row l="EV / EBITDA" v={data.valuation.ev_ebitda == null ? '—' : fmtNum(data.valuation.ev_ebitda, 1)} />
        <Row
          l="Price / sales"
          v={data.valuation.price_to_sales == null ? '—' : fmtNum(data.valuation.price_to_sales, 1)}
        />
        <Note>
          {p.sector ?? '—'} · {p.industry ?? '—'} ·{' '}
          {p.employees != null ? `${p.employees.toLocaleString()} employees` : 'headcount n/a'}
        </Note>
      </div>
      <div className="md:col-span-2">
        <Note>Latest reported summary from yfinance — multi-year statements are not wired in this screen.</Note>
      </div>
    </div>
  )
}
