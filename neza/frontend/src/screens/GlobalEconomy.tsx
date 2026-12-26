import { useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../lib/api'
import { fmtNum } from '../lib/format'
import { cv } from '../lib/theme'
import type { EconomyIndicators, EconomyTrade } from '../lib/types'
import { COUNTRY_SHAPES, GRATICULE, MAP_H, MAP_W, WORLD_LAND } from '../lib/worldMap'

/** Region hues per spec: Asia blue, Europe amber, N. America teal, Africa
 *  orange, S. America magenta, Oceania purple — except that purple is already
 *  spoken for twice, so Oceania carries slate. It used to be `edge`, which is
 *  the colour of the map's own land mass: Australia was painted in the
 *  background. */
const REGION = {
  Asia: { name: 'Asia', hue: 'rgb(var(--c-accent))' },
  Europe: { name: 'Europe', hue: 'rgb(var(--c-warn))' },
  'North America': { name: 'N. America', hue: 'rgb(var(--c-live))' },
  Africa: { name: 'Africa', hue: 'rgb(var(--c-pos))' },
  'South America': { name: 'S. America', hue: 'rgb(var(--c-allocation))' },
  Oceania: { name: 'Oceania', hue: 'rgb(var(--c-dim))' },
} as const

type Region = keyof typeof REGION

/** Indicator ids as the backend names them. The unit arrives with the data, so
 *  it is not repeated here where it could drift from the payload. */
const INDICATORS = [
  { id: 'gdp', label: 'GDP (current US$)' },
  { id: 'gdp_per_capita', label: 'GDP per capita (current US$)' },
  { id: 'inflation', label: 'Inflation, consumer prices (annual %)' },
  { id: 'unemployment', label: 'Unemployment (% of labor force)' },
  { id: 'debt_gdp', label: 'General government gross debt (% of GDP)' },
  { id: 'current_account', label: 'Current account balance (% of GDP)' },
] as const

type IndicatorId = (typeof INDICATORS)[number]['id']

const VIEWS = ['Chord', 'Treemap', 'World map'] as const
type View = (typeof VIEWS)[number]

/** A single country observation for one year + indicator. */
interface CountryDatum {
  iso3: string
  name: string
  region: Region
  value: number | null
}

/** Compact US$ — GDP totals and trade flows are 12-digit numbers. */
function fmtUsd(n: number): string {
  const abs = Math.abs(n)
  if (abs >= 1e12) return `$${(n / 1e12).toFixed(2)}T`
  if (abs >= 1e9) return `$${(n / 1e9).toFixed(1)}B`
  if (abs >= 1e6) return `$${(n / 1e6).toFixed(1)}M`
  return `$${Math.round(n).toLocaleString('en-US')}`
}

/** A value in the indicator's own unit: big US$ compact, percentages bare. */
function fmtValue(value: number, unit: string): string {
  if (unit === 'US$' && Math.abs(value) >= 1e6) return fmtUsd(value)
  return unit === '%' ? `${fmtNum(value, 1)}%` : `${fmtNum(value, 1)} ${unit}`
}


/** Brightness across [min, max], 0..1: log-scaled while every value is positive
 *  (GDP spans six orders of magnitude), linear otherwise — a log of the
 *  negative current-account balances real data contains is NaN on the attribute. */
function valueTier(v: number, min: number, max: number): number {
  if (max <= min) return 0.5
  const t =
    min > 0
      ? (Math.log(v) - Math.log(min)) / (Math.log(max) - Math.log(min))
      : (v - min) / (max - min)
  return Math.max(0, Math.min(1, t))
}

function WorldMap({
  data,
  indicator,
  unit,
  year,
  selected,
  onSelect,
}: {
  data: CountryDatum[]
  indicator: IndicatorId
  unit: string
  year: number
  selected: string | null
  onSelect: (iso3: string) => void
}) {
  const meta = INDICATORS.find((i) => i.id === indicator)!
  const vals = data.filter((d) => d.value != null).map((d) => d.value as number)
  const min = vals.length ? Math.min(...vals) : 0
  const max = vals.length ? Math.max(...vals) : 0
  /** Only legend the hatch when a country is actually wearing it: on GDP no
   *  country is, and a swatch for an unused symbol reads as "the data is gone". */
  const hatched = data.filter((d) => d.value == null && COUNTRY_SHAPES[d.iso3]).length

  return (
    <div className="space-y-3">
      <div className="panel relative overflow-hidden p-3">
        <div className="mb-1 flex items-baseline justify-between">
          <span className="label text-[10px] uppercase tracking-widest text-dim">
            {meta.label} · {year}
          </span>
          <span className="font-mono text-[10px] text-dim">shaded by value · click a country</span>
        </div>

        <svg viewBox={`0 0 ${MAP_W} ${MAP_H}`} className="w-full">
          <defs>
            {/* A year the WEO does not report is hatched as absent, rather than
                shaded as if it were the lowest value on the map. */}
            <pattern
              id="economy-nodata"
              width="5"
              height="5"
              patternUnits="userSpaceOnUse"
              patternTransform="rotate(45)"
            >
              <rect width="5" height="5" fill={cv('panel')} />
              <line x1="0" y1="0" x2="0" y2="5" stroke={cv('dim')} strokeWidth="0.7" />
            </pattern>
          </defs>
          <path d={GRATICULE} fill="none" stroke={cv('edge', '0.7')} strokeWidth="0.4" />
          {/* The rest of the world, so the twenty countries sit somewhere real. */}
          <path d={WORLD_LAND} fill={cv('edge', '0.45')} stroke={cv('edge')} strokeWidth="0.4" />

          {data.map((d) => {
            const shape = COUNTRY_SHAPES[d.iso3]
            if (!shape) return null
            const v = d.value
            const isSel = selected === d.iso3
            const fill = v == null ? 'url(#economy-nodata)' : REGION[d.region].hue
            const fillOpacity = v == null ? 1 : 0.3 + valueTier(v, min, max) * 0.65
            return (
              <path
                key={d.iso3}
                d={shape.d}
                fill={fill}
                fillOpacity={fillOpacity}
                stroke={isSel ? cv('fg') : cv('edge')}
                strokeWidth={isSel ? 1.4 : 0.5}
                className="cursor-pointer"
                onClick={() => onSelect(d.iso3)}
              >
                <title>{`${d.name} · ${v == null ? 'no data' : fmtValue(v, unit)}`}</title>
              </path>
            )
          })}

          {/* ISO3 inside the country's largest polygon, haloed so it reads over
              any fill. Drawn last: a neighbour's shape must not cover a label. */}
          {data.map((d) => {
            const shape = COUNTRY_SHAPES[d.iso3]
            if (!shape) return null
            return (
              <text
                key={d.iso3}
                x={shape.cx}
                y={shape.cy + 2.5}
                textAnchor="middle"
                fontSize="7.5"
                fontFamily="monospace"
                fill={selected === d.iso3 ? cv('live') : cv('fg')}
                stroke={cv('void')}
                strokeWidth="2"
                paintOrder="stroke"
                className="pointer-events-none select-none"
              >
                {d.iso3}
              </text>
            )
          })}
        </svg>
      </div>

      {/* Legend: region hue, then the value ramp labelled with the range's own
          ends — "low"/"high" named a direction and nothing else — then, only
          when a country on the map is wearing the hatch, its swatch. */}
      <div className="panel flex flex-wrap items-center gap-4 p-3 font-mono text-[10px] text-dim">
        <span className="label uppercase tracking-widest">Regions</span>
        {Object.values(REGION).map((r) => (
          <span key={r.name} className="flex items-center gap-1">
            <span className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: r.hue }} />
            {r.name}
          </span>
        ))}
        <span className="ml-auto flex items-center gap-4">
          {vals.length > 0 && (
            <span className="flex items-center gap-2 tabular-nums">
              <span>{fmtValue(min, unit)}</span>
              <span
                className="inline-block h-2 w-16 rounded"
                style={{
                  background: `linear-gradient(90deg, ${cv('fg', '0.3')}, ${cv('fg', '0.95')})`,
                }}
              />
              <span>{fmtValue(max, unit)}</span>
            </span>
          )}
          {hatched > 0 && (
            <span className="flex items-center gap-1.5">
              <span
                className="inline-block h-2.5 w-2.5 rounded-sm border border-edge"
                style={{
                  background:
                    'repeating-linear-gradient(45deg, rgb(var(--c-panel)) 0 3px, rgb(var(--c-dim) / 0.7) 3px 4.5px)',
                }}
              />
              no data
            </span>
          )}
        </span>
      </div>
    </div>
  )
}

/** Slice-and-dice treemap: horizontal bands split into vertical columns,
 *  each block sized by value and hue-coded by region. */
function TreemapView({ data, indicator, unit }: { data: CountryDatum[]; indicator: IndicatorId; unit: string }) {
  const meta = INDICATORS.find((i) => i.id === indicator)!
  // A treemap is a share-of-total chart, so only positive values have a share:
  // the signed indicators (current account) keep their negative side on the map.
  const ranked = [...data]
    .filter((d) => d.value != null && d.value > 0)
    .sort((a, b) => (b.value as number) - (a.value as number))
  if (ranked.length === 0) return <div className="panel p-4 font-mono text-xs text-dim">No positive values to size a treemap</div>

  // split into 3 bands by index roughly (slice-and-dice first pass)
  const thirds = Math.ceil(ranked.length / 3)
  const bands = [ranked.slice(0, thirds), ranked.slice(thirds, thirds * 2), ranked.slice(thirds * 2)]
  const bandTotals = bands.map((b) => b.reduce((s, d) => s + (d.value as number), 0))
  const grandTotal = bandTotals.reduce((s, t) => s + t, 0)

  return (
    <div className="flex h-full flex-col gap-0.5">
      {bands.map((band, bi) => {
        // Share of the total, in percent: the three bands must add up to 100,
        // not to the 84–264% the old 28 + share*60 weighting produced.
        const bh = grandTotal > 0 ? (bandTotals[bi] / grandTotal) * 100 : 100 / bands.length
        return (
          <div key={bi} className="flex gap-0.5" style={{ height: `${bh}%` }}>
            {band.map((d) => {
              const w = ((d.value as number) / bandTotals[bi]) * 100
              return (
                <div
                  key={d.iso3}
                  className="flex min-w-0 flex-col items-start justify-end overflow-hidden rounded-sm p-1.5"
                  style={{ width: `${w}%`, background: REGION[d.region].hue, opacity: 0.55 }}
                  title={`${d.name} · ${fmtValue(d.value as number, unit)}`}
                >
                  <span className="truncate font-mono text-[9px] text-fg">{d.name}</span>
                  <span className="font-mono text-[10px] text-fg">{fmtValue(d.value as number, unit)}</span>
                </div>
              )
            })}
          </div>
        )
      })}
      <div className="mt-1 font-mono text-[10px] text-dim">{meta.label} · treemap</div>
    </div>
  )
}

/** Radial chord diagram of real goods exports (UN Comtrade, reporter → partner).
 *  One chord per country pair, taken from the larger of the two directions, so
 *  the ring reads as who ships the most to whom. */
function ChordView({
  trade,
  error,
  onRetry,
  regionOf,
  nameOf,
  country,
}: {
  trade: EconomyTrade | null
  error: string | null
  onRetry: () => void
  regionOf: (iso3: string) => Region
  nameOf: (iso3: string) => string
  country: string
}) {
  const flows = useMemo(() => {
    const rows = trade?.flows ?? []
    return country === 'All' ? rows : rows.filter((f) => f.reporter === country || f.partner === country)
  }, [trade, country])

  // Flows arrive sorted by value, so the first sight of a country is its biggest
  // trade; twelve labels is as many as the ring carries legibly.
  const nodes = useMemo(() => {
    const seen: string[] = []
    for (const f of flows) {
      for (const iso3 of [f.reporter, f.partner]) if (!seen.includes(iso3)) seen.push(iso3)
    }
    return seen.slice(0, 12)
  }, [flows])

  const chords = useMemo(() => {
    const index = new Map(nodes.map((iso3, i) => [iso3, i]))
    const pairs = new Map<string, { i: number; j: number; from: string; to: string; value: number }>()
    for (const f of flows) {
      const a = index.get(f.reporter)
      const b = index.get(f.partner)
      if (a == null || b == null || a === b) continue
      const i = Math.min(a, b)
      const j = Math.max(a, b)
      const hit = pairs.get(`${i}-${j}`)
      if (!hit || f.value > hit.value) {
        pairs.set(`${i}-${j}`, { i, j, from: f.reporter, to: f.partner, value: f.value })
      }
    }
    return [...pairs.values()].sort((x, y) => y.value - x.value)
  }, [flows, nodes])

  if (error) {
    return (
      <div className="panel flex flex-wrap items-center justify-between gap-3 p-4 font-mono text-xs text-neg">
        <span>UN Comtrade unavailable: {error}</span>
        <button onClick={onRetry} className="border border-edge px-2 py-0.5 text-dim hover:text-fg">
          Retry
        </button>
      </div>
    )
  }
  if (!trade) {
    return <div className="panel p-4 font-mono text-xs text-dim">Loading goods trade from UN Comtrade…</div>
  }
  if (chords.length === 0) {
    return (
      <div className="panel p-4 font-mono text-xs text-dim">
        UN Comtrade reports no bilateral goods exports for {trade.year}
        {country === 'All' ? ' between these countries' : ` involving ${nameOf(country)}`}.
      </div>
    )
  }

  const maxValue = chords[0].value
  const cx = 200, cy = 200, r = 150
  const pt = (i: number) => {
    const a = (Math.PI * 2 * i) / nodes.length - Math.PI / 2
    return { x: cx + Math.cos(a) * r, y: cy + Math.sin(a) * r }
  }

  return (
    <div className="space-y-2">
      <svg viewBox="0 0 400 400" className="mx-auto w-full max-w-md">
        {chords.map((c) => {
          const a = pt(c.i), b = pt(c.j)
          const mx = cx + (a.x + b.x - 2 * cx) / 4, my = cy + (a.y + b.y - 2 * cy) / 4
          const share = c.value / maxValue
          return (
            <path
              key={`${c.i}-${c.j}`}
              d={`M ${a.x} ${a.y} Q ${mx} ${my} ${b.x} ${b.y}`}
              fill="none"
              stroke={cv('accent', (0.12 + share * 0.7).toFixed(2))}
              strokeWidth={1 + Math.sqrt(share) * 8}
            >
              <title>{`${c.from} → ${c.to} · ${fmtUsd(c.value)} of goods exported (${trade.year})`}</title>
            </path>
          )
        })}
        {nodes.map((iso3, i) => {
          const p = pt(i)
          return (
            <g key={iso3}>
              <circle cx={p.x} cy={p.y} r={11} fill={REGION[regionOf(iso3)].hue} stroke={cv('panel')} strokeWidth="1" />
              <text x={p.x} y={p.y + 3} textAnchor="middle" fill={cv('fg')} fontSize="7" fontFamily="monospace">{iso3}</text>
            </g>
          )
        })}
      </svg>
      <div className="text-center font-mono text-[10px] text-dim">
        Goods exports · {trade.year} · UN Comtrade
        {trade.source === 'cached' ? ` (cached ${trade.as_of.slice(0, 10)})` : ''} · thicker chord = larger flow
      </div>
    </div>
  )
}
export default function GlobalEconomy() {
  const [view, setView] = useState<View>('World map')
  const [indicator, setIndicator] = useState<IndicatorId>('gdp')
  const [year, setYear] = useState<number | null>(null)
  const [orderBy, setOrderBy] = useState<'value' | 'name'>('value')
  const [country, setCountry] = useState<string>('All')
  const [payload, setPayload] = useState<EconomyIndicators | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [trade, setTrade] = useState<EconomyTrade | null>(null)
  const [tradeError, setTradeError] = useState<string | null>(null)
  const [playing, setPlaying] = useState(false)
  const [selected, setSelected] = useState<string | null>(null)
  const tweenRef = useRef<ReturnType<typeof setInterval> | null>(null)

  const MIN_YEAR = 1995

  // One request carries six IMF WEO indicators × 20 countries × every year, so
  // the year slider, the indicator picker and the play animation are all
  // client-side after this — the old per-change refetch was only ever pretend.
  useEffect(() => {
    let alive = true
    api
      .economyIndicators()
      .then((doc) => {
        if (!alive) return
        setPayload(doc)
        setYear((y) => y ?? doc.latest_year)
      })
      .catch((e) => {
        if (alive) setError(String(e))
      })
    return () => {
      alive = false
    }
  }, [])

  // Comtrade flows are drawn only by the chord view, so that is when they are
  // asked for — and only once per visit.
  useEffect(() => {
    if (view !== 'Chord' || trade || tradeError) return
    let alive = true
    api
      .economyTrade()
      .then((doc) => {
        if (alive) setTrade(doc)
      })
      .catch((e) => {
        if (alive) setTradeError(String(e))
      })
    return () => {
      alive = false
    }
  }, [view, trade, tradeError])

  const LATEST = payload?.latest_year ?? 2024

  // Play button animates MIN_YEAR → LATEST, wrapping around.
  useEffect(() => {
    if (!playing) {
      if (tweenRef.current) clearInterval(tweenRef.current)
      return
    }
    tweenRef.current = setInterval(() => {
      setYear((y) => (y == null || y >= LATEST ? MIN_YEAR : y + 1))
    }, 200)
    return () => {
      if (tweenRef.current) clearInterval(tweenRef.current)
    }
  }, [playing, LATEST])

  useEffect(() => () => { if (tweenRef.current) clearInterval(tweenRef.current) }, [])

  const unit = payload?.indicators[indicator]?.unit ?? ''
  const countries = payload?.countries ?? []

  /** A null value is a country-year the WEO does not report — hatched, not zero. */
  const series = useMemo<CountryDatum[]>(() => {
    if (!payload || year == null) return []
    const rows = payload.indicators[indicator]?.values ?? {}
    return payload.countries.map((c) => ({
      iso3: c.iso3,
      name: c.name,
      region: c.region in REGION ? (c.region as Region) : 'Asia',
      value: rows[c.iso3]?.[String(year)] ?? null,
    }))
  }, [payload, indicator, year])

  const shown = useMemo(() => {
    let s = country === 'All' ? series : series.filter((d) => d.iso3 === country)
    s = [...s].sort((a, b) =>
      orderBy === 'name'
        ? a.name.localeCompare(b.name)
        : (b.value ?? -1) - (a.value ?? -1),
    )
    return s
  }, [series, country, orderBy])

  const selectedDatum = series.find((d) => d.iso3 === selected) ?? null
  const regionOf = (iso3: string): Region =>
    series.find((d) => d.iso3 === iso3)?.region ?? 'Asia'
  const nameOf = (iso3: string): string => series.find((d) => d.iso3 === iso3)?.name ?? iso3

  if (error) {
    return (
      <div className="flex h-full items-center justify-center p-6">
        <div className="panel max-w-lg p-4 font-mono text-xs text-neg">
          No data: the IMF World Economic Outlook feed is unreachable and there is no snapshot to
          fall back on. {error}
        </div>
      </div>
    )
  }
  if (!payload || year == null) {
    return (
      <div className="flex h-full items-center justify-center p-6 font-mono text-xs text-dim">
        Loading IMF World Economic Outlook series…
      </div>
    )
  }

  return (
    <div className="flex h-full flex-col">
      {/* Controls */}
      <div className="flex flex-wrap items-center gap-3 border-b border-edge bg-panel/40 px-3 py-2">
        <label className="flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-widest text-dim">
          Country
          <select
            value={country}
            onChange={(e) => { setCountry(e.target.value); if (e.target.value === 'All') setSelected(null) }}
            className="border border-edge bg-panel2 px-2 py-1 text-xs text-fg"
          >
            <option value="All">All countries</option>
            {countries.map((c) => <option key={c.iso3} value={c.iso3}>{c.name}</option>)}
          </select>
        </label>

        <label className="flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-widest text-dim">
          Year
          <input
            type="range"
            min={MIN_YEAR}
            max={LATEST}
            value={year}
            onChange={(e) => { setPlaying(false); setYear(Number(e.target.value)) }}
            className="accent-live"
          />
          <span className="num w-9 text-fg">{year}</span>
          <button
            onClick={() => setPlaying((p) => !p)}
            className={`border px-2 py-0.5 font-mono text-[10px] ${playing ? 'border-live text-live' : 'border-edge text-dim hover:text-fg'}`}
            title={`Play animation ${MIN_YEAR} → ${LATEST}`}
          >
            {playing ? '⏸' : '▶'}
          </button>
        </label>

        <label className="flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-widest text-dim">
          Indicator
          <select
            value={indicator}
            onChange={(e) => setIndicator(e.target.value as IndicatorId)}
            className="max-w-[16rem] border border-edge bg-panel2 px-2 py-1 text-xs text-fg"
          >
            {INDICATORS.map((i) => <option key={i.id} value={i.id}>{i.label}</option>)}
          </select>
        </label>

        <label className="flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-widest text-dim">
          Order by
          <select
            value={orderBy}
            onChange={(e) => setOrderBy(e.target.value as 'value' | 'name')}
            className="border border-edge bg-panel2 px-2 py-1 text-xs text-fg"
          >
            <option value="value">Value</option>
            <option value="name">Name</option>
          </select>
        </label>

        {/* Every indicator and year arrived with the first request, so there is
            nothing left to "Load". */}

        {/* View toggle */}
        <div className="ml-auto flex items-center gap-0.5 border border-edge p-0.5">
          {VIEWS.map((v) => (
            <button
              key={v}
              onClick={() => setView(v)}
              className={`px-2 py-1 font-mono text-[10px] ${view === v ? 'bg-panel2 text-live' : 'text-dim hover:text-fg'}`}
            >
              {v}
            </button>
          ))}
        </div>
      </div>
{/* Body */}
      <div className="flex min-h-0 flex-1 gap-3 overflow-auto p-3">
        <div className="min-w-0 flex-1">
          {view === 'World map' && (
            <WorldMap
              data={shown}
              indicator={indicator}
              unit={unit}
              year={year}
              selected={selected}
              onSelect={(iso3) => setSelected(iso3 === selected ? null : iso3)}
            />
          )}
          {view === 'Treemap' && <TreemapView data={shown} indicator={indicator} unit={unit} />}
          {view === 'Chord' && (
            <ChordView
              trade={trade}
              error={tradeError}
              onRetry={() => setTradeError(null)}
              regionOf={regionOf}
              nameOf={nameOf}
              country={country}
            />
          )}
        </div>

        {/* Country detail panel */}
        {selectedDatum && (
          <aside className="w-64 shrink-0 space-y-3">
            <div className="panel p-3">
              <div className="flex items-start justify-between">
                <div>
                  <div className="text-lg text-fg">{selectedDatum.name}</div>
                  <div className="font-mono text-[10px] text-dim">
                    {selectedDatum.iso3} · {REGION[selectedDatum.region].name}
                  </div>
                </div>
                <button onClick={() => setSelected(null)} className="text-dim hover:text-fg">×</button>
              </div>
              <div className="mt-3 font-mono">
                <div className="text-[10px] uppercase tracking-widest text-dim">
                  {INDICATORS.find((i) => i.id === indicator)!.label}
                </div>
                <div className="num text-2xl text-fg">
                  {selectedDatum.value != null ? fmtValue(selectedDatum.value, unit) : '—'}
                </div>
              </div>
            </div>
          </aside>
        )}
      </div>

      {/* Attribution footer */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-edge px-3 py-1.5 font-mono text-[10px] text-dim">
        <span>🌍 Global Economy · {year} · {INDICATORS.find((i) => i.id === indicator)!.label}</span>
        <span>
          Data: IMF World Economic Outlook (DataMapper) ·{' '}
          {payload.source === 'cached' ? 'cached from' : 'fetched'} {payload.as_of.slice(0, 10)}
        </span>
      </div>
    </div>
  )
}