import { useEffect, useMemo, useState } from 'react'
import { api } from '../lib/api'
import { cv } from '../lib/theme'
import type { SovereignDetail, SovereignList, SovereignRow } from '../lib/types'

/** Colour a rating by IG/HY; null = unavailable (dim). */
function ratingColor(sp: string | null | undefined): string {
  if (sp == null) return 'text-dim'
  const ig = ['AAA', 'AA+', 'AA', 'AA-', 'A+', 'A', 'A-', 'BBB+', 'BBB', 'BBB-']
  return ig.includes(sp) ? 'text-pos' : 'text-neg'
}

/** Yield change in bp: falling yields are the positive move, flat/unavailable is dim. */
function bpTone(change: number | null): string {
  if (change == null || change === 0) return 'text-dim'
  return change < 0 ? 'text-pos' : 'text-neg'
}

/** Inline 10Y yield bar, width ∝ yield (24% = full). */
function YieldBar({ value }: { value: number | null }) {
  if (value == null) return <span className="text-dim">—</span>
  const w = Math.max(3, Math.min(100, (value / 24) * 100))
  return (
    <span className="flex items-center gap-1.5">
      <span className="inline-block h-1.5 rounded-sm" style={{ width: `${w}px`, background: cv('accent') }} />
      <span className="num text-fg">{value.toFixed(2)}%</span>
    </span>
  )
}

/** Minimal SVG line chart for yield series (history + curve snapshots). */
function LineChart({
  series,
  height = 160,
}: {
  series: { label: string; color?: string; points: [number, number][] }[]
  height?: number
}) {
  const MAX_W = 900
  const MAX_H = height
  const pad = 8
  const xs = series.flatMap((s) => s.points.map((p) => p[0]))
  const ys = series.flatMap((s) => s.points.map((p) => p[1]))
  const minX = xs.length ? Math.min(...xs) : 0
  const maxX = xs.length ? Math.max(...xs) : 1
  const minY = ys.length ? Math.min(...ys) : 0
  const maxY = ys.length ? Math.max(...ys) : 1
  const sx = (x: number) => pad + ((x - minX) / (maxX - minX || 1)) * (MAX_W - pad * 2)
  const sy = (y: number) => MAX_H - pad - ((y - minY) / (maxY - minY || 1)) * (MAX_H - pad * 2)
  const colors = ['rgba(var(--c-accent))', 'rgba(var(--c-warn))', 'rgba(var(--c-live))', 'rgba(var(--c-allocation))']

  return (
    <svg viewBox={`0 0 ${MAX_W} ${MAX_H}`} className="h-full w-full" preserveAspectRatio="none">
      {[0.25, 0.5, 0.75].map((f) => (
        <line key={f} x1={pad} y1={pad + f * (MAX_H - pad * 2)} x2={MAX_W - pad} y2={pad + f * (MAX_H - pad * 2)} stroke={cv('edge', '0.4')} strokeWidth="0.5" />
      ))}
      {series.map((s, i) => {
        const d = s.points.map((p, j) => `${j === 0 ? 'M' : 'L'} ${sx(p[0])} ${sy(p[1])}`).join(' ')
        const color = s.color ?? colors[i % colors.length]
        return (
          <g key={s.label}>
            <path d={d} fill="none" stroke={color} strokeWidth="1.5" />
            <title>{s.label}</title>
          </g>
        )
      })}
    </svg>
  )
}

const FILTERS = ['All', 'Investment grade', 'High yield', 'Inverted curve'] as const
type Filter = (typeof FILTERS)[number]

function agoLabel(iso: string | null): string {
  if (!iso) return '—'
  const t = Date.parse(iso)
  if (Number.isNaN(t)) return '—'
  const mins = Math.max(0, Math.round((Date.now() - t) / 60000))
  if (mins < 1) return 'updated just now'
  if (mins < 60) return `updated ${mins}m ago`
  return `updated ${Math.round(mins / 60)}h ago`
}

export default function SovereignBonds() {
  const [list, setList] = useState<SovereignList | null>(null)
  const [detail, setDetail] = useState<SovereignDetail | null>(null)
  const [selectedIso, setSelectedIso] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState<Filter>('All')
  const [sortKey, setSortKey] = useState<'yield' | 'name' | 'cds' | 'spread'>('yield')
  const [error, setError] = useState<string | null>(null)

  const load = () => {
    api.sovereigns()
      .then((l) => { setList(l); setError(null) })
      .catch((e) => setError(String(e)))
  }

  useEffect(() => { load() }, [])

  const openDetail = (row: SovereignRow) => {
    setSelectedIso(row.iso3)
    setDetail(null)
    api.sovereignDetail(row.iso3)
      .then(setDetail)
      .catch((e) => setError(String(e)))
  }

  const rows = useMemo(() => {
    if (!list) return [] as SovereignRow[]
    let r = list.rows
    if (query.trim()) {
      const q = query.trim().toLowerCase()
      r = r.filter((row) => row.country.toLowerCase().includes(q) || row.iso3.toLowerCase().includes(q))
    }
    if (filter === 'Investment grade') r = r.filter((row) => row.is_investment_grade)
    if (filter === 'High yield') r = r.filter((row) => !row.is_investment_grade)
    if (filter === 'Inverted curve') r = r.filter((row) => row.curve_inverted)
    const by: Record<string, (a: SovereignRow, b: SovereignRow) => number> = {
      yield: (a, b) => (b.yield_10y ?? -1) - (a.yield_10y ?? -1),
      name: (a, b) => a.country.localeCompare(b.country),
      cds: (a, b) => (b.cds_bp ?? -1) - (a.cds_bp ?? -1),
      spread: (a, b) => (b.spread_vs_us_bp ?? -1) - (a.spread_vs_us_bp ?? -1),
    }
    return [...r].sort(by[sortKey])
  }, [list, query, filter, sortKey])

  const s = list?.summary

  if (detail) {
    return <DetailView detail={detail} onBack={() => { setDetail(null); setSelectedIso(null) }} />
  }
// ---- List view ----
  return (
    <div className="flex h-full flex-col">
      {/* Toolbar */}
      <div className="flex flex-wrap items-center gap-3 border-b border-edge bg-panel/40 px-3 py-2">
        <input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Search sovereign…"
          spellCheck={false}
          className="w-44 border border-edge bg-panel2 px-2 py-1 font-mono text-xs text-fg outline-none focus:border-live"
        />
        <div className="flex items-center gap-1">
          {FILTERS.map((f) => (
            <button
              key={f}
              onClick={() => setFilter(f)}
              className={`border px-2 py-1 font-mono text-[10px] ${filter === f ? 'border-live text-live' : 'border-edge text-dim hover:text-fg'}`}
            >
              {f}
            </button>
          ))}
        </div>
        <label className="flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-widest text-dim">
          Sort
          <select
            value={sortKey}
            onChange={(e) => setSortKey(e.target.value as 'yield' | 'name' | 'cds' | 'spread')}
            className="border border-edge bg-panel2 px-2 py-1 text-xs text-fg"
          >
            <option value="yield">10Y yield</option>
            <option value="name">Country</option>
            <option value="cds">CDS</option>
            <option value="spread">Spread vs US</option>
          </select>
        </label>
        <button onClick={load} className="border border-edge px-2 py-1 font-mono text-[10px] text-dim hover:text-fg">↻ Refresh</button>
        <span className="ml-auto font-mono text-[10px] text-dim">{agoLabel(s?.updated_at ?? null)}</span>
      </div>

      {/* Summary tiles */}
      {s && (
        <div className="grid grid-cols-2 gap-2 border-b border-edge px-3 py-2 md:grid-cols-4 xl:grid-cols-7">
          <Tile label="Sovereigns" value={String(s.count)} sub="listed" />
          <Tile label="Median 10Y" value={s.median_10y != null ? `${s.median_10y.toFixed(2)}%` : '—'} sub="vs policy" />
          <Tile label="Highest 10Y" value={s.highest_10y ? `${s.highest_10y[1].toFixed(2)}%` : '—'} sub={s.highest_10y?.[0] ?? ''} />
          <Tile label="Lowest 10Y" value={s.lowest_10y ? `${s.lowest_10y[1].toFixed(2)}%` : '—'} sub={s.lowest_10y?.[0] ?? ''} />
          <Tile label="Inverted" value={String(s.inverted_count)} sub="10Y < 2Y" />
          <Tile label="IG / HY" value={`${s.ig_count} / ${s.hy_count}`} sub="investment grade" />
          <Tile label="Widest CDS" value={s.widest_cds ? `${s.widest_cds[1]}bp` : '—'} sub={s.widest_cds?.[0] ?? ''} />
        </div>
      )}

      {error && <div className="panel m-3 border-neg p-2 font-mono text-xs text-neg">{error}</div>}

      {/* Table */}
      <div className="min-h-0 flex-1 overflow-auto p-3">
        <table className="w-full border-collapse font-mono text-xs">
          <thead>
            <tr className="border-b border-edge text-left text-[10px] uppercase tracking-widest text-dim">
              <th className="px-2 py-1.5">Sovereign</th>
              <th className="px-2 py-1.5">S&P</th>
              <th className="px-2 py-1.5">Moody's</th>
              <th className="px-2 py-1.5">Fitch</th>
              <th className="px-2 py-1.5 text-right">10Y</th>
              <th className="px-2 py-1.5 text-right">vs US</th>
              <th className="px-2 py-1.5 text-right">vs DE</th>
              <th className="px-2 py-1.5 text-right">Policy</th>
              <th className="px-2 py-1.5 text-right">Real</th>
              <th className="px-2 py-1.5 text-right">10Y–2Y</th>
              <th className="px-2 py-1.5 text-right">CDS</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.iso3} onClick={() => openDetail(row)} className="cursor-pointer border-b border-edge/40 hover:bg-panel2/40">
                <td className="px-2 py-1.5 text-fg">{row.country} <span className="text-dim">({row.iso3})</span></td>
                <td className={`px-2 py-1.5 ${ratingColor(row.sp)}`}>{row.sp ?? '—'}</td>
                <td className={`px-2 py-1.5 ${ratingColor(row.moodys)}`}>{row.moodys ?? '—'}</td>
                <td className={`px-2 py-1.5 ${ratingColor(row.fitch)}`}>{row.fitch ?? '—'}</td>
                <td className="px-2 py-1.5 text-right"><YieldBar value={row.yield_10y} /></td>
                <td className="px-2 py-1.5 text-right text-dim">{row.spread_vs_us_bp != null ? `${row.spread_vs_us_bp}bp` : '—'}</td>
                <td className="px-2 py-1.5 text-right text-dim">{row.spread_vs_de_bp != null ? `${row.spread_vs_de_bp}bp` : '—'}</td>
                <td className="px-2 py-1.5 text-right text-fg">{row.policy_rate != null ? `${row.policy_rate.toFixed(2)}%` : '—'}</td>
                <td className="px-2 py-1.5 text-right text-dim">{row.real_rate != null ? `${row.real_rate.toFixed(2)}%` : '—'}</td>
                <td className={`px-2 py-1.5 text-right ${row.curve_inverted ? 'text-warn' : 'text-pos'}`}>
                  {row.yield_10y != null && row.yield_2y != null ? `${((row.yield_10y - row.yield_2y) * 100).toFixed(0)}bp` : '—'}
                </td>
                <td className="px-2 py-1.5 text-right text-dim">{row.cds_bp != null ? `${row.cds_bp}bp` : '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function Tile({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="panel px-3 py-2">
      <div className="text-[10px] uppercase tracking-widest text-dim">{label}</div>
      <div className="num text-lg text-fg">{value}</div>
      {sub && <div className="text-[10px] text-dim">{sub}</div>}
    </div>
  )
}
const RANGES = ['1M', '3M', '6M', '1Y', '3Y', '5Y', 'Max'] as const

function DetailView({ detail, onBack }: { detail: SovereignDetail; onBack: () => void }) {
  const [range, setRange] = useState<string>('1Y')

  const rangeDays: Record<string, number> = { '1M': 21, '3M': 63, '6M': 126, '1Y': 252, '3Y': 756, '5Y': 1260, Max: 100000 }
  const history = detail.history.slice(-(rangeDays[range] ?? 100000))

  const historySeries = [{
    label: '10Y yield',
    points: history.map((p) => [Date.parse(p.as_of ?? ''), p.yield_pct] as [number, number]),
  }]

  const tenorOrder = ['3M', '1Y', '2Y', '3Y', '5Y', '7Y', '10Y', '20Y', '30Y']
  const curveSeries = detail.curve_snapshots.map((snap) => ({
    label: snap.label,
    points: snap.points
      .map((p) => [tenorOrder.indexOf(p.tenor), p.yield_pct] as [number, number])
      .filter(([x]) => x >= 0),
  }))

  const rating = detail.ratings.find((r) => r.agency === 'S&P')?.grade
  const changes = Object.entries(detail.changes_bp)

  return (
    <div className="flex h-full flex-col overflow-auto">
      {/* Header / back */}
      <div className="flex items-center gap-3 border-b border-edge bg-panel/40 px-3 py-2">
        <button onClick={onBack} className="border border-edge px-2 py-1 font-mono text-[10px] text-dim hover:text-fg">← Back</button>
        <span className="text-lg text-fg">{detail.country}</span>
        <span className="font-mono text-[10px] text-dim">{detail.iso3}</span>
        <span className={`ml-auto font-mono text-xs ${detail.is_investment_grade ? 'text-pos' : 'text-neg'}`}>
          {detail.is_investment_grade ? 'INVESTMENT GRADE' : 'HIGH YIELD'}
        </span>
      </div>

      {/* KPI tiles */}
      <div className="grid grid-cols-2 gap-2 border-b border-edge px-3 py-2 md:grid-cols-3 xl:grid-cols-6">
        <Tile label="10Y yield" value={detail.yield_10y != null ? `${detail.yield_10y.toFixed(2)}%` : '—'} sub={detail.yield_rank != null ? `rank #${detail.yield_rank}` : ''} />
        <Tile label="Policy rate" value={detail.policy_rate != null ? `${detail.policy_rate.toFixed(2)}%` : '—'} />
        <Tile label="Real rate" value={detail.real_rate != null ? `${detail.real_rate.toFixed(2)}%` : '—'} sub="10Y − CPI" />
        <Tile label="10Y–2Y curve" value={detail.curve_10y2y_bps != null ? `${detail.curve_10y2y_bps}bp` : '—'} sub={detail.curve_10y2y_bps != null && detail.curve_10y2y_bps < 0 ? 'inverted' : 'normal'} />
        <Tile label="CDS" value={detail.cds_bp != null ? `${detail.cds_bp}bp` : '—'} />
        <Tile label="S&P rating" value={rating ?? '—'} />
      </div>

      {/* change chips */}
      <div className="flex flex-wrap gap-2 border-b border-edge px-3 py-2">
        {changes.map(([k, v]) => (
          <div key={k} className="panel px-2 py-1 text-center">
            <div className="text-[9px] uppercase tracking-widest text-dim">{k}</div>
            <div className={`num text-xs ${v != null && v < 0 ? 'text-pos' : v != null && v > 0 ? 'text-neg' : 'text-dim'}`}>
              {v != null ? `${v > 0 ? '+' : ''}${v}bp` : '—'}
            </div>
          </div>
        ))}
        <span className="ml-auto self-center font-mono text-[10px] text-dim">{detail.high_low_note}</span>
      </div>
<div className="grid min-h-0 flex-1 grid-cols-1 gap-3 overflow-auto p-3 xl:grid-cols-2">
        {/* 10Y history */}
        <div className="panel p-3">
          <div className="mb-2 flex items-center justify-between">
            <span className="label text-[10px] uppercase tracking-widest text-dim">10Y yield history</span>
            <div className="flex gap-1">
              {RANGES.map((r) => (
                <button key={r} onClick={() => setRange(r)} className={`border border-edge px-1.5 text-[10px] ${range === r ? 'text-live' : 'text-dim hover:text-fg'}`}>{r}</button>
              ))}
            </div>
          </div>
          <div className="h-48">
            <LineChart series={historySeries} height={180} />
          </div>
        </div>

        {/* Yield curve comparison */}
        <div className="panel p-3">
          <div className="mb-2 flex items-center justify-between">
            <span className="label text-[10px] uppercase tracking-widest text-dim">Yield curve</span>
            <span className="font-mono text-[10px] text-dim">now vs 1M / 6M / 12M ago</span>
          </div>
          <div className="h-48">
            <LineChart series={curveSeries} height={180} />
          </div>
        </div>

        {/* Maturities table */}
        <div className="panel p-3 xl:col-span-2">
          <div className="label mb-2 text-[10px] uppercase tracking-widest text-dim">Maturities · 3M → 30Y</div>
          <table className="w-full font-mono text-xs">
            <thead>
              <tr className="border-b border-edge text-left text-[10px] uppercase tracking-widest text-dim">
                <th className="px-2 py-1">Tenor</th>
                <th className="px-2 py-1 text-right">Yield</th>
                <th className="px-2 py-1 text-right">1M (bp)</th>
                <th className="px-2 py-1 text-right">6M (bp)</th>
                <th className="px-2 py-1 text-right">12M (bp)</th>
                <th className="px-2 py-1 text-right">Updated</th>
              </tr>
            </thead>
            <tbody>
              {detail.maturities.map((m) => (
                <tr key={m.tenor} className="border-b border-edge/40">
                  <td className="px-2 py-1 text-fg">{m.tenor}</td>
                  <td className="px-2 py-1 text-right text-fg">{m.yield_pct != null ? `${m.yield_pct.toFixed(2)}%` : '—'}</td>
                  <td className={`px-2 py-1 text-right ${bpTone(m.change_1m_bps)}`}>{m.change_1m_bps != null ? `${m.change_1m_bps > 0 ? '+' : ''}${m.change_1m_bps}` : '—'}</td>
                  <td className={`px-2 py-1 text-right ${bpTone(m.change_6m_bps)}`}>{m.change_6m_bps != null ? `${m.change_6m_bps > 0 ? '+' : ''}${m.change_6m_bps}` : '—'}</td>
                  <td className={`px-2 py-1 text-right ${bpTone(m.change_12m_bps)}`}>{m.change_12m_bps != null ? `${m.change_12m_bps > 0 ? '+' : ''}${m.change_12m_bps}` : '—'}</td>
                  <td className="px-2 py-1 text-right text-dim">{m.as_of ? m.as_of.slice(0, 10) : '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}