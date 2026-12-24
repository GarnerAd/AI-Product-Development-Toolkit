import type { MarketPulse, PulseComponents } from '../../lib/types'
import Gauge from '../../components/Gauge'
import { fmtSigned } from '../../lib/format'
import PulseHistory from './PulseHistory'

const REGIME_COLOR: Record<string, string> = {
  'Risk-On': 'text-pos',
  Neutral: 'text-warn',
  'Risk-Off': 'text-neg',
}

/** The three inputs behind the score; `max` is the saturating weight in points
 *  (mirrors `pulse_components` in the backend). */
const DRIVERS: { key: keyof PulseComponents; label: string; max: number; hint: string }[] = [
  {
    key: 'equity',
    label: 'Equity momentum',
    max: 25,
    hint: 'S&P 500 daily move: ±1% saturates the term at ±25 points.',
  },
  {
    key: 'volatility',
    label: 'VIX move',
    max: 25,
    hint: 'VIX daily change, subtracted: a 3-point spike costs the full 25 points.',
  },
  {
    key: 'yields',
    label: '10y yield move',
    max: 10,
    hint: '10-year yield daily change, subtracted: a 10bp rise costs the full 10 points.',
  },
]

/** Diverging meter around zero: fill grows left (drag) or right (support). */
function DriverMeter({
  label,
  value,
  max,
  hint,
}: {
  label: string
  value: number
  max: number
  hint: string
}) {
  const width = `${(Math.min(1, Math.abs(value) / max) * 50).toFixed(1)}%`
  const fill = value > 0 ? 'bg-pos' : value < 0 ? 'bg-neg' : 'bg-dim'
  const ink = value > 0 ? 'text-pos' : value < 0 ? 'text-neg' : 'text-dim'
  return (
    <div className="flex flex-col gap-1" title={hint}>
      <div className="flex items-baseline justify-between gap-2">
        <span className="label">{label}</span>
        <span className={`num text-[11px] ${ink}`}>{fmtSigned(value, 1)}</span>
      </div>
      <div className="relative h-1.5 w-full bg-panel2">
        <div className="absolute left-1/2 top-0 h-full w-px bg-edge" />
        <div
          className={`absolute top-0 h-full ${fill}`}
          style={value >= 0 ? { left: '50%', width } : { right: '50%', width }}
        />
      </div>
    </div>
  )
}

export default function PulseCard({
  pulse,
  source,
}: {
  pulse: MarketPulse
  source?: string
}) {
  const smoothed = pulse.score_5d ?? null
  const smoothedRegime = pulse.regime_5d ?? null
  // Today's reading disagreeing with the 5-day average means one session moved
  // the headline, which is worth showing rather than hiding.
  const oneDayBlip = smoothedRegime != null && smoothedRegime !== pulse.regime
  // "live" = the price provider answered; anything else means the series was
  // replayed from the last good snapshot, so the score describes an older day.
  const stale = source != null && source !== 'live'
  const drivers = pulse.components ?? null

  return (
    <div className="panel p-3">
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
        <span className="label">Market pulse · 1-day</span>
        <span className="font-mono text-[10px] text-dim">
          S&amp;P momentum · VIX · 10y yield, scored 0–100 (higher = risk-on)
        </span>
        <div className="ml-auto flex items-center gap-2">
          {oneDayBlip && (
            <span
              className="border border-edge px-1 font-mono text-[9px] tracking-wider text-warn"
              title="Today's score and the 5-day mean sit in different regimes — a single session is moving the headline."
            >
              ONE-DAY MOVE
            </span>
          )}
          {stale && (
            <span
              className="border border-edge px-1 font-mono text-[9px] tracking-wider text-warn"
              title="The underlying price series came from the cached snapshot, not the live provider — this score may be a day old."
            >
              {String(source).toUpperCase()}
            </span>
          )}
        </div>
      </div>

      <div className="mt-2 flex flex-wrap items-end gap-x-6 gap-y-4">
        <div className="flex items-center gap-3">
          <Gauge value={pulse.score} />
          <div className="flex flex-col gap-1">
            <div
              className={`text-[13px] font-semibold uppercase tracking-wide ${
                REGIME_COLOR[pulse.regime] ?? 'text-dim'
              }`}
            >
              {pulse.regime}
            </div>
            {smoothed != null && (
              <div
                className={`font-mono text-[11px] ${oneDayBlip ? 'text-warn' : 'text-dim'}`}
                title="Mean of the last five daily scores — the same data with a single session's noise averaged out."
              >
                5-day avg {smoothed.toFixed(0)} ·{' '}
                <span className={REGIME_COLOR[smoothedRegime ?? ''] ?? 'text-dim'}>
                  {smoothedRegime ?? '—'}
                </span>
              </div>
            )}
            {smoothed != null && oneDayBlip && (
              <div className="font-mono text-[10px] text-warn">
                {fmtSigned(pulse.score - smoothed, 0)} pts vs 5-day
              </div>
            )}
          </div>
        </div>
        <div className="ml-auto">
          <PulseHistory points={pulse.sparkline} />
        </div>
      </div>

      {drivers && (
        <div className="mt-3 border-t border-edge pt-2">
          <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
            <span className="label">What's driving it</span>
            <span className="font-mono text-[10px] text-dim">
              points added to the neutral 50; each input saturates at its cap
            </span>
          </div>
          <div className="mt-1 grid grid-cols-1 gap-x-6 gap-y-2 sm:grid-cols-3">
            {DRIVERS.map((d) => (
              <DriverMeter
                key={d.key}
                label={d.label}
                value={drivers[d.key]}
                max={d.max}
                hint={d.hint}
              />
            ))}
          </div>
        </div>
      )}
    </div>
  )
}