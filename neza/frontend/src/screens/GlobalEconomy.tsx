import { useEffect, useMemo, useRef, useState } from 'react'
import { fmtNum } from '../lib/format'
import { cv } from '../lib/theme'

/** Region hues per spec: Asia blue, Europe amber, N. America teal, Africa
 *  orange, S. America magenta, Oceania purple. */
const REGION = {
  Asia: { name: 'Asia', hue: 'rgb(var(--c-accent))' },
  Europe: { name: 'Europe', hue: 'rgb(var(--c-warn))' },
  'North America': { name: 'N. America', hue: 'rgb(var(--c-live))' },
  Africa: { name: 'Africa', hue: 'rgb(var(--c-pos))' },
  'South America': { name: 'S. America', hue: 'rgb(var(--c-allocation))' },
  Oceania: { name: 'Oceania', hue: 'rgb(var(--c-edge))' },
} as const

type Region = keyof typeof REGION

const INDICATORS = [
  { id: 'gdp', label: 'GDP (current US$)', unit: 'US$', log: true },
  { id: 'gdp_per_capita', label: 'GDP per capita (current US$)', unit: 'US$', log: true },
  { id: 'inflation', label: 'Inflation, consumer prices (annual %)', unit: '%', log: false },
  { id: 'unemployment', label: 'Unemployment (% of labor force)', unit: '%', log: false },
  { id: 'debt_gdp', label: 'General government gross debt (% of GDP)', unit: '%', log: false },
  { id: 'current_account', label: 'Current account balance (% of GDP)', unit: '%', log: false },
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

/** Deterministic mock series for a handful of countries (no live provider is wired). */
const COUNTRY_NAMES: Record<string, { name: string; region: Region }> = {
  USA: { name: 'United States', region: 'North America' },
  CHN: { name: 'China', region: 'Asia' },
  JPN: { name: 'Japan', region: 'Asia' },
  DEU: { name: 'Germany', region: 'Europe' },
  GBR: { name: 'United Kingdom', region: 'Europe' },
  FRA: { name: 'France', region: 'Europe' },
  IND: { name: 'India', region: 'Asia' },
  BRA: { name: 'Brazil', region: 'South America' },
  MEX: { name: 'Mexico', region: 'North America' },
  CAN: { name: 'Canada', region: 'North America' },
  AUS: { name: 'Australia', region: 'Oceania' },
  RUS: { name: 'Russia', region: 'Europe' },
  ZAF: { name: 'South Africa', region: 'Africa' },
  NGA: { name: 'Nigeria', region: 'Africa' },
  EGY: { name: 'Egypt', region: 'Africa' },
  ARG: { name: 'Argentina', region: 'South America' },
  TUR: { name: 'Türkiye', region: 'Europe' },
  KOR: { name: 'South Korea', region: 'Asia' },
  IDN: { name: 'Indonesia', region: 'Asia' },
  SAU: { name: 'Saudi Arabia', region: 'Asia' },
}

const ISO3S = Object.keys(COUNTRY_NAMES)

/** Seeded-ish pseudo values so the animation is stable across renders. */
function mockValue(iso3: string, indicator: IndicatorId, year: number): number | null {
  const idx = ISO3S.indexOf(iso3)
  const base = (idx * 37 + 11) % 97
  const drift = Math.sin((year - 1995) / 8 + idx) * 12
  switch (indicator) {
    case 'gdp':
      return Math.round((2000 + base * 850) * (1 + (year - 1995) * 0.045) + drift * 40) * 1e8
    case 'gdp_per_capita':
      return Math.round(950 + base * 340 + (year - 1995) * 26 + drift * 5)
    case 'inflation':
      return +(2 + Math.abs(drift) * 0.35 + Math.sin(idx) * 1.4).toFixed(1)
    case 'unemployment':
      return +(4 + Math.abs(Math.cos(idx)) * 6 + Math.sin((year - 1995) / 5 + idx) * 1.8).toFixed(1)
    case 'debt_gdp':
      return +(40 + base * 0.9 + Math.sin(idx) * 22 + (year - 1995) * 0.2).toFixed(1)
    case 'current_account':
      return +(Math.sin(idx * 2.1) * 6 + Math.sin((year - 1995) / 3 + idx) * 2).toFixed(1)
    default:
      return null
  }
}

/** Approximate country centroids for an equirectangular projection. */
const LATLON: Record<string, { lon: number; lat: number }> = {
  USA: { lon: -98, lat: 39 }, CAN: { lon: -106, lat: 56 }, MEX: { lon: -102, lat: 23 },
  BRA: { lon: -52, lat: -10 }, ARG: { lon: -64, lat: -34 }, GBR: { lon: -2, lat: 54 },
  DEU: { lon: 10, lat: 51 }, FRA: { lon: 2, lat: 47 }, RUS: { lon: 90, lat: 60 },
  TUR: { lon: 35, lat: 39 }, EGY: { lon: 30, lat: 27 }, NGA: { lon: 8, lat: 10 },
  ZAF: { lon: 25, lat: -29 }, SAU: { lon: 45, lat: 24 }, IND: { lon: 79, lat: 22 },
  CHN: { lon: 104, lat: 35 }, JPN: { lon: 138, lat: 36 }, KOR: { lon: 128, lat: 36 },
  IDN: { lon: 117, lat: -2 }, AUS: { lon: 134, lat: -25 },
}

const MAP_W = 1000
const MAP_H = 500

function project(lon: number, lat: number): { x: number; y: number } {
  return { x: ((lon + 180) / 360) * MAP_W, y: ((90 - lat) / 180) * MAP_H }
}

function logTier(v: number, min: number, max: number): number {
  // brightness on a log scale, 0..1
  if (max <= min) return 0.5
  const span = Math.log(max) - Math.log(min)
  return Math.max(0, Math.min(1, (Math.log(v) - Math.log(min)) / span))
}

function WorldMap({
  data,
  indicator,
  year,
  selected,
  onSelect,
}: {
  data: CountryDatum[]
  indicator: IndicatorId
  year: number
  selected: string | null
  onSelect: (iso3: string) => void
}) {
  const meta = INDICATORS.find((i) => i.id === indicator)!
  const vals = data.filter((d) => d.value != null).map((d) => d.value as number)
  const min = vals.length ? Math.min(...vals) : 0
  const max = vals.length ? Math.max(...vals) : 0

  return (
    <div className="space-y-3">
      <div className="panel relative overflow-hidden p-3">
        <div className="mb-1 flex items-baseline justify-between">
          <span className="label text-[10px] uppercase tracking-widest text-dim">
            {meta.label} · {year}
          </span>
          <span className="font-mono text-[10px] text-dim">bubble area ∝ value</span>
        </div>

        <svg viewBox={`0 0 ${MAP_W} ${MAP_H}`} className="w-full">
          {/* graticule */}
          {[-150, -120, -90, -60, -30, 0, 30, 60, 90, 120, 150].map((lon) => (
            <line
              key={`lon${lon}`}
              x1={project(lon, -60).x} y1={0} x2={project(lon, 75).x} y2={MAP_H}
              stroke={cv('edge', '0.3')} strokeWidth="0.5"
            />
          ))}
          {[-60, -30, 0, 30, 60].map((lat) => (
            <line
              key={`lat${lat}`}
              x1={10} y1={project(-170, lat).y} x2={MAP_W - 10} y2={project(170, lat).y}
              stroke={cv('edge', '0.3')} strokeWidth="0.5"
            />
          ))}

          {data.map((d) => {
            const pos = LATLON[d.iso3]
            if (!pos) return null
            const { x, y } = project(pos.lon, pos.lat)
            const v = d.value
            const r = v == null ? 5 : 6 + Math.sqrt(v / (max || 1)) * 16
            const opacity = v == null ? 0.18 : 0.35 + logTier(v, min, max) * 0.6
            const hue = REGION[d.region].hue
            const ring = selected === d.iso3 ? cv('fg') : cv('panel')
            return (
              <g key={d.iso3} onClick={() => onSelect(d.iso3)} className="cursor-pointer">
                <circle cx={x} cy={y} r={r} fill={hue} opacity={opacity} stroke={ring} strokeWidth={selected === d.iso3 ? 1.5 : 0.5} />
                <title>{`${d.name} · ${v == null ? 'no data' : `${fmtNum(v, 1)} ${meta.unit}`}`}</title>
                <text x={x} y={y - r - 2} textAnchor="middle" fill={cv('dim')} fontSize="7" fontFamily="monospace">
                  {d.iso3}
                </text>
              </g>
            )
          })}
        </svg>
      </div>

      {/* Legend: region hue + value scale */}
      <div className="panel flex flex-wrap items-center gap-4 p-3 font-mono text-[10px] text-dim">
        <span className="label uppercase tracking-widest">Regions</span>
        {Object.values(REGION).map((r) => (
          <span key={r.name} className="flex items-center gap-1">
            <span className="inline-block h-2.5 w-2.5 rounded-full" style={{ background: r.hue }} />
            {r.name}
          </span>
        ))}
        <span className="ml-auto flex items-center gap-2">
          <span>low</span>
          <span className="inline-block h-2 w-16 rounded" style={{ background: `linear-gradient(90deg, ${cv('dim', '0.35')}, ${cv('fg')})` }} />
          <span>high</span>
          <span>grey = no data</span>
        </span>
      </div>
    </div>
  )
}

function loadSeries(indicator: IndicatorId, year: number): CountryDatum[] {
  return ISO3S.map((iso3) => ({
    iso3,
    name: COUNTRY_NAMES[iso3].name,
    region: COUNTRY_NAMES[iso3].region,
    value: mockValue(iso3, indicator, year),
  }))
}

/** Slice-and-dice treemap: horizontal bands split into vertical columns,
 *  each block sized by value and hue-coded by region. */
function TreemapView({ data, indicator }: { data: CountryDatum[]; indicator: IndicatorId }) {
  const meta = INDICATORS.find((i) => i.id === indicator)!
  const ranked = [...data].filter((d) => d.value != null).sort((a, b) => (b.value as number) - (a.value as number))
  if (ranked.length === 0) return <div className="panel p-4 text-dim">No data</div>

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
                  title={`${d.name} · ${fmtNum(d.value as number, 1)} ${meta.unit}`}
                >
                  <span className="truncate font-mono text-[9px] text-fg">{d.name}</span>
                  <span className="font-mono text-[10px] text-fg">{fmtNum(d.value as number, 1)}</span>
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

/** Radial chord diagram of synthetic trade flows (UN Comtrade / WITS plugs in later). */
function ChordView({ data }: { data: CountryDatum[] }) {
  const n = Math.min(data.length, 12)
  const items = data.slice(0, n)
  const cx = 200, cy = 200, r = 150
  const pt = (i: number) => {
    const a = (Math.PI * 2 * i) / n - Math.PI / 2
    return { x: cx + Math.cos(a) * r, y: cy + Math.sin(a) * r }
  }
  const flow = (i: number, j: number) => Math.abs(Math.sin(i * 1.7 + j * 0.9)) * 60 + 4

  // Precompute chords as a flat list (i < j).
  const chords: { i: number; j: number; op: number; width: number }[] = []
  for (let i = 0; i < n; i++) {
    for (let j = i + 1; j < n; j++) {
      chords.push({ i, j, op: Math.max(0.05, flow(i, j) / 70), width: 1 + flow(i, j) / 30 })
    }
  }

  return (
    <div className="space-y-2">
      <svg viewBox="0 0 400 400" className="mx-auto w-full max-w-md">
        {chords.map((c) => {
          const a = pt(c.i), b = pt(c.j)
          const mx = cx + (a.x + b.x - 2 * cx) / 4, my = cy + (a.y + b.y - 2 * cy) / 4
          return (
            <path
              key={`${c.i}-${c.j}`}
              d={`M ${a.x} ${a.y} Q ${mx} ${my} ${b.x} ${b.y}`}
              fill="none"
              stroke={cv('accent', String(c.op))}
              strokeWidth={c.width}
            />
          )
        })}
        {items.map((d, i) => {
          const p = pt(i)
          return (
            <g key={d.iso3}>
              <circle cx={p.x} cy={p.y} r={11} fill={REGION[d.region].hue} stroke={cv('panel')} strokeWidth="1" />
              <text x={p.x} y={p.y + 3} textAnchor="middle" fill={cv('fg')} fontSize="7" fontFamily="monospace">{d.iso3}</text>
            </g>
          )
        })}
      </svg>
      <div className="text-center font-mono text-[10px] text-dim">Trade flows (synthetic — UN Comtrade / WITS plugs in later)</div>
    </div>
  )
}
export default function GlobalEconomy() {
  const [view, setView] = useState<View>('World map')
  const [indicator, setIndicator] = useState<IndicatorId>('gdp')
  const [year, setYear] = useState(2024)
  const [orderBy, setOrderBy] = useState<'value' | 'name'>('value')
  const [country, setCountry] = useState<string>('All')
  const [series, setSeries] = useState<CountryDatum[]>(() => loadSeries('gdp', 2024))
  const [loading, setLoading] = useState(false)
  const [playing, setPlaying] = useState(false)
  const [selected, setSelected] = useState<string | null>(null)
  const tweenRef = useRef<ReturnType<typeof setInterval> | null>(null)

  const MIN_YEAR = 1995
  const LATEST = 2024

  useEffect(() => {
    setLoading(true)
    // Simulate an IMF/WB fetch; real provider swaps in here with caching.
    const id = setTimeout(() => {
      setSeries(loadSeries(indicator, year))
      setLoading(false)
    }, 240)
    return () => clearTimeout(id)
  }, [indicator, year])

  // Play button animates 1995 → LATEST, wrapping around.
  useEffect(() => {
    if (!playing) {
      if (tweenRef.current) clearInterval(tweenRef.current)
      return
    }
    tweenRef.current = setInterval(() => {
      setYear((y) => (y >= LATEST ? MIN_YEAR : y + 1))
    }, 200)
    return () => {
      if (tweenRef.current) clearInterval(tweenRef.current)
    }
  }, [playing])

  useEffect(() => () => { if (tweenRef.current) clearInterval(tweenRef.current) }, [])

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
            {ISO3S.map((iso3) => <option key={iso3} value={iso3}>{COUNTRY_NAMES[iso3].name}</option>)}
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
            title="Play animation 1995 → 2024"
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

        <button
          onClick={() => setSeries(loadSeries(indicator, year))}
          disabled={loading}
          className="border border-live px-3 py-1 font-mono text-[10px] text-live disabled:opacity-40"
        >
          {loading ? 'Loading…' : 'Load'}
        </button>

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
              year={year}
              selected={selected}
              onSelect={(iso3) => setSelected(iso3 === selected ? null : iso3)}
            />
          )}
          {view === 'Treemap' && <TreemapView data={shown} indicator={indicator} />}
          {view === 'Chord' && <ChordView data={shown} />}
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
                  {selectedDatum.value != null ? fmtNum(selectedDatum.value, 1) : '—'}
                  <span className="ml-1 text-xs text-dim">{INDICATORS.find((i) => i.id === indicator)!.unit}</span>
                </div>
              </div>
            </div>
          </aside>
        )}
      </div>

      {/* Attribution footer */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-edge px-3 py-1.5 font-mono text-[10px] text-dim">
        <span>🌍 Global Economy · {year} · {INDICATORS.find((i) => i.id === indicator)!.label}</span>
        <span>Data: simulated series — no IMF / World Bank feed is wired to this screen yet</span>
      </div>
    </div>
  )
}