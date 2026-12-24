import { fmtNum } from '../../lib/format'
import type { ResearchData } from '../../lib/types'
import { Note, Row, fmtBig, fmtFrac } from './parts'

function clamp01(x: number): number {
  return Math.max(0, Math.min(1, x))
}

/** One quality metric: the reported value and the level that scores full marks. */
type Metric = { name: string; raw: string; proxy: number | null; full: string }

/**
 * Quality tab — the same heuristics the Overview radar uses, but spelled out:
 * every bar is "value ÷ this full-marks level", clamped to 0–1. They are crude
 * proxies, not a rating, and the panel says so.
 */
export default function Quality({ data }: { data: ResearchData }) {
  const p = data.profitability
  const f = data.financials
  const g = data.growth
  const metrics: Metric[] = [
    {
      name: 'Gross margin',
      raw: fmtFrac(f.gross_margins),
      proxy: f.gross_margins == null ? null : clamp01(f.gross_margins / 0.6),
      full: '60%',
    },
    {
      name: 'Operating margin',
      raw: fmtFrac(f.operating_margins),
      proxy: f.operating_margins == null ? null : clamp01(f.operating_margins / 0.3),
      full: '30%',
    },
    {
      name: 'Net margin',
      raw: fmtFrac(p.margins),
      proxy: p.margins == null ? null : clamp01(p.margins / 0.2),
      full: '20%',
    },
    {
      name: 'Return on equity',
      raw: fmtFrac(p.roe),
      proxy: p.roe == null ? null : clamp01(p.roe / 0.25),
      full: '25%',
    },
    {
      name: 'Return on assets',
      raw: fmtFrac(p.roa),
      proxy: p.roa == null ? null : clamp01(p.roa / 0.1),
      full: '10%',
    },
    {
      name: 'Revenue growth',
      raw: fmtFrac(g.revenue),
      proxy: g.revenue == null ? null : clamp01(g.revenue / 0.2),
      full: '20%',
    },
    {
      name: 'Earnings growth',
      raw: fmtFrac(g.earnings),
      proxy: g.earnings == null ? null : clamp01(g.earnings / 0.2),
      full: '20%',
    },
  ]

  return (
    <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
      <div className="panel p-3">
        <div className="label mb-2">Margin, returns & growth</div>
        {metrics.map((m) => (
          <div key={m.name} className="mb-2 last:mb-0">
            <div className="flex justify-between font-mono text-xs">
              <span className="text-dim">{m.name}</span>
              <span className="text-fg">{m.raw}</span>
            </div>
            <div className="mt-0.5 h-1 w-full bg-panel2" title={`bar = value ÷ ${m.full} (full marks), clamped to 0–1`}>
              {m.proxy != null && <span className="block h-1 bg-live" style={{ width: `${m.proxy * 100}%` }} />}
            </div>
          </div>
        ))}
        <Note>
          Each bar is the value divided by its full-marks level (right end), clamped to 0–1 — a heuristic
          proxy like the Overview scorecard, not a rating.
        </Note>
      </div>
      <div className="panel p-3">
        <div className="label mb-1">Balance-sheet health</div>
        <Row
          l="Debt / equity"
          v={f.debt_to_equity == null ? '—' : `${(f.debt_to_equity / 100).toFixed(2)}x`}
        />
        <Row l="Current ratio" v={f.current_ratio == null ? '—' : fmtNum(f.current_ratio, 2)} />
        <Row
          l="Free cash flow"
          v={
            f.free_cashflow == null
              ? '—'
              : `${fmtBig(f.free_cashflow)} (${f.free_cashflow > 0 ? 'positive' : 'negative'})`
          }
        />
        <Row l="Cash on hand" v={fmtBig(f.total_cash)} />
        <Row l="Total debt" v={fmtBig(f.total_debt)} />
        <Note>Latest reported figures; banks and insurers do not map cleanly onto these ratios.</Note>
      </div>
    </div>
  )
}
