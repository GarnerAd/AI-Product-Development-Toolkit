import { fmtNum } from '../../lib/format'
import type { ResearchTechnicals } from '../../lib/types'
import { Note, Row, fmtFrac } from './parts'

function rel(close: number | null | undefined, level: number | null | undefined): string {
  if (close == null || level == null) return '—'
  return close >= level ? 'above' : 'below'
}

export default function Technicals({ tech }: { tech: ResearchTechnicals }) {
  const sma = tech.sma ?? { s20: null, s50: null, s200: null }
  const mom = tech.momentum ?? { m1: null, m3: null, m6: null, m12: null }
  const rsi = tech.rsi_14
  const zone = rsi == null ? '—' : rsi >= 70 ? 'overbought' : rsi <= 30 ? 'oversold' : 'neutral'
  const lvl = (v: number | null | undefined) =>
    v == null ? '—' : `${fmtNum(v, 2)} (${rel(tech.close, v)})`
  return (
    <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
      <div className="panel p-3">
        <div className="label mb-1">Trend</div>
        <Row l="Close" v={tech.close == null ? '—' : fmtNum(tech.close, 2)} />
        <Row l="SMA 20" v={lvl(sma.s20)} />
        <Row l="SMA 50" v={lvl(sma.s50)} />
        <Row l="SMA 200" v={lvl(sma.s200)} />
        <Note>Compared with the last close.</Note>
      </div>
      <div className="panel p-3">
        <div className="label mb-1">Momentum & range</div>
        <Row l={`RSI 14 (${zone})`} v={rsi == null ? '—' : fmtNum(rsi, 1)} />
        <Row l="1 month" v={fmtFrac(mom.m1)} />
        <Row l="3 months" v={fmtFrac(mom.m3)} />
        <Row l="6 months" v={fmtFrac(mom.m6)} />
        <Row l="12 months" v={fmtFrac(mom.m12)} />
        <Row
          l="52w high → last"
          v={tech.high_52w == null ? '—' : `${fmtNum(tech.high_52w, 2)} (${fmtFrac(tech.pct_from_high)})`}
        />
        <Row
          l="52w low → last"
          v={tech.low_52w == null ? '—' : `${fmtNum(tech.low_52w, 2)} (${fmtFrac(tech.pct_from_low)})`}
        />
      </div>
      <div className="panel p-3">
        <div className="label mb-1">Volatility</div>
        <Row l="ATR 14 (price)" v={tech.atr_14 == null ? '—' : fmtNum(tech.atr_14, 2)} />
        <Row l="ATR 14 (% of price)" v={fmtFrac(tech.atr_pct, 2)} />
        <Row l="Realised vol (60d, ann.)" v={fmtFrac(tech.vol_60d)} />
        <Row l="Max drawdown (1y)" v={fmtFrac(tech.max_drawdown_1y)} />
        <Note>
          Computed from cached Alpaca daily bars ({tech.bars ?? '—'} bars, as of {tech.as_of ?? '—'}) — the
          same frames the backtester reads, so the adjusted close can differ slightly from the chart.
        </Note>
      </div>
    </div>
  )
}
