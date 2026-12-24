import { useEffect, useState } from 'react'
import { api } from '../lib/api'
import type {
  BrokerPositionView,
  MacroSeries,
  MarketOverview,
  TickerChip,
  Timeframe,
  YieldPoint,
} from '../lib/types'
import FxCommodityPanels from './Mkts/FxCommodityPanels'
import Heatmap from './Mkts/Heatmap'
import IndexTable from './Mkts/IndexTable'
import LiveTape from './Mkts/LiveTape'
import Macro from './Mkts/Macro'
import PulseCard from './Mkts/PulseCard'
import Sovereign from './Mkts/Sovereign'

const TIMEFRAMES: Timeframe[] = ['1D', '1W', '1M', 'YTD', '1Y']
type Subtab = 'overview' | 'sovereign' | 'macro'

export default function Mkts({
  liveChips = [],
  positions = [],
}: {
  liveChips?: TickerChip[]
  positions?: BrokerPositionView[]
}) {
  const [timeframe, setTimeframe] = useState<Timeframe>('1D')
  const [subtab, setSubtab] = useState<Subtab>('overview')
  const [overview, setOverview] = useState<MarketOverview | null>(null)
  const [curve, setCurve] = useState<YieldPoint[]>([])
  const [curveFred, setCurveFred] = useState(false)
  const [curveAsOf, setCurveAsOf] = useState<string | null>(null)
  const [curveMixed, setCurveMixed] = useState(false)
  const [macro, setMacro] = useState<MacroSeries[]>([])
  const [macroFred, setMacroFred] = useState(false)
  const [error, setError] = useState<string | null>(null)

  // Load the overview on timeframe change, then refresh quietly so the tables
  // pick up new data as the server-side provider cache rolls over.
  useEffect(() => {
    let alive = true
    const load = () => {
      api
        .overview(timeframe)
        .then((o) => alive && setOverview(o))
        .catch((e) => alive && setError(String(e)))
    }
    setError(null)
    load()
    const id = window.setInterval(load, 60000)
    return () => {
      alive = false
      window.clearInterval(id)
    }
  }, [timeframe])

  // Sovereign + macro load once, then refresh on an interval.
  useEffect(() => {
    let alive = true
    const load = () => {
      api
        .sovereign()
        .then(
          (r) =>
            alive &&
            (setCurve(r.curve),
            setCurveFred(r.fred_available),
            setCurveAsOf(r.as_of),
            setCurveMixed(r.mixed_sources)),
        )
        .catch(() => {})
      api.macro().then((r) => alive && (setMacro(r.series), setMacroFred(r.fred_available))).catch(() => {})
    }
    load()
    const id = window.setInterval(load, 60000)
    return () => {
      alive = false
      window.clearInterval(id)
    }
  }, [])

  return (
    <div className="flex h-full flex-col">
      <div className="flex items-center justify-between border-b border-edge px-4 py-2">
        <div className="flex gap-1">
          {TIMEFRAMES.map((t) => (
            <button
              key={t}
              onClick={() => setTimeframe(t)}
              className={`btn ${t === timeframe ? 'border-live text-live' : ''}`}
            >
              {t}
            </button>
          ))}
        </div>
        <div className="flex gap-1">
          {(['overview', 'sovereign', 'macro'] as Subtab[]).map((s) => (
            <button
              key={s}
              onClick={() => setSubtab(s)}
              className={`btn uppercase ${s === subtab ? 'border-live text-live' : ''}`}
            >
              {s}
            </button>
          ))}
        </div>
      </div>

      <div className="min-h-0 flex-1 overflow-auto p-4">
        {error && (
          <div className="panel mb-3 p-3 font-mono text-xs text-neg">Failed to load: {error}</div>
        )}

        {subtab === 'overview' && (
          <div className="grid grid-cols-1 gap-3">
            {/* The tape follows the stream, not the overview request, so it
                renders even while the slower market data is still loading. */}
            <LiveTape chips={liveChips} positions={positions} />
            {overview && (
              <>
                <PulseCard pulse={overview.pulse} source={overview.source} />
                <Heatmap tiles={overview.heatmap} />
                <div className="grid grid-cols-1 gap-3 lg:grid-cols-4">
                  <div>
                    <IndexTable indices={overview.indices} />
                  </div>
                  <div className="lg:col-span-3">
                    <FxCommodityPanels
                      fx={overview.fx}
                      commodities={overview.commodities}
                      crypto={overview.crypto}
                    />
                  </div>
                </div>
              </>
            )}
            {!overview && !error && <div className="font-mono text-xs text-dim">LOADING …</div>}
          </div>
        )}

        {subtab === 'sovereign' && (
          <Sovereign
            curve={curve}
            fredAvailable={curveFred}
            asOf={curveAsOf}
            mixedSources={curveMixed}
          />
        )}
        {subtab === 'macro' && <Macro series={macro} fredAvailable={macroFred} />}
      </div>

      <div className="flex items-center justify-between border-t border-edge px-4 py-1 font-mono text-[10px] text-dim">
        <span>{overview ? `as of ${overview.as_of} · source ${overview.source}` : '—'}</span>
        <span>Neza · MKTS</span>
      </div>
    </div>
  )
}