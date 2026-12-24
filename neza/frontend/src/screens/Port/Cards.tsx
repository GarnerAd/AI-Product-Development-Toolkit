import type { PortfolioSummary } from '../../lib/types'
import { signOf, type Sign } from '../../lib/format'

const ZONE_COLOR: Record<string, string> = { green: 'text-pos', amber: 'text-warn', red: 'text-neg' }
const TONE: Record<Sign, string> = { pos: 'text-pos', neg: 'text-neg', flat: 'text-dim' }

function Card({ label, value, sub, tone }: { label: string; value: string; sub?: string; tone: string }) {
  return (
    <div className="panel flex flex-col gap-1 p-3">
      <div className="label">{label}</div>
      <div className={`num text-2xl ${tone}`}>{value}</div>
      {sub && <div className="num text-[11px] text-dim">{sub}</div>}
    </div>
  )
}

export default function Cards({ s }: { s: PortfolioSummary }) {
  const day = signOf(s.day_pnl)
  return (
    <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
      <Card label="Live NAV" value={`$${s.nav.toLocaleString()}`} tone="text-fg" />
      <Card
        label="Day P&L"
        value={`${s.day_pnl >= 0 ? '+' : ''}${(s.day_pnl_pct * 100).toFixed(2)}%`}
        sub={`$${s.day_pnl.toLocaleString()}`}
        tone={TONE[day]}
      />
      <Card
        label="Net Exposure"
        value={`${(s.net_exposure_pct * 100).toFixed(1)}%`}
        sub={`$${s.net_exposure.toLocaleString()}`}
        tone="text-fg"
      />
      <div className="panel flex flex-col gap-1 p-3">
        <div className="label">Risk Zone</div>
        <div className={`num text-2xl uppercase ${ZONE_COLOR[s.risk_zone] ?? 'text-dim'}`}>{s.risk_zone}</div>
        <div className="text-[11px] text-dim">{s.risk_zone_label}</div>
      </div>
    </div>
  )
}