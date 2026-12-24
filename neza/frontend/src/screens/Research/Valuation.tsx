import { fmtNum } from '../../lib/format'
import type { ResearchData } from '../../lib/types'
import { Note, Row, fmtBig } from './parts'

export default function Valuation({ data }: { data: ResearchData }) {
  const v = data.valuation
  // Earnings yield is the reciprocal of P/E — undefined for loss-makers.
  const earningsYield = v.pe != null && v.pe > 0 ? 1 / v.pe : null
  return (
    <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
      <div className="panel p-3">
        <div className="label mb-1">Multiples</div>
        <Row l="P/E (trailing)" v={v.pe == null ? '—' : fmtNum(v.pe, 1)} />
        <Row l="P/E (forward)" v={v.fwd_pe == null ? '—' : fmtNum(v.fwd_pe, 1)} />
        <Row l="PEG" v={v.peg == null ? '—' : fmtNum(v.peg, 2)} />
        <Row l="P/B" v={v.pb == null ? '—' : fmtNum(v.pb, 2)} />
        <Row l="P/S" v={v.price_to_sales == null ? '—' : fmtNum(v.price_to_sales, 2)} />
        <Row l="EV / EBITDA" v={v.ev_ebitda == null ? '—' : fmtNum(v.ev_ebitda, 1)} />
      </div>
      <div className="panel p-3">
        <div className="label mb-1">Yield & risk</div>
        <Row l="Earnings yield" v={earningsYield == null ? '—' : `${(earningsYield * 100).toFixed(2)}%`} />
        <Row l="Dividend yield" v={v.div_yield == null ? '—' : `${(v.div_yield * 100).toFixed(2)}%`} />
        <Row l="Beta" v={v.beta == null ? '—' : fmtNum(v.beta, 2)} />
        <Row l="Market cap" v={fmtBig(data.quote.market_cap)} />
        <Note>
          Absolute multiples only — no industry peer multiples are wired. The Relationships tab shows how
          this name moves against the universe.
        </Note>
      </div>
    </div>
  )
}
