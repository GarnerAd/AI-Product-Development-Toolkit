/** Microsoft qlib cross-section model — research only, never a trade.
 *
 * The ranking is an opinion about the next few sessions, not a signal the loop
 * acts on: nothing here sizes or places an order. The screen says so at the
 * top, next to the gate the candidate would still have to clear.
 */
import { useCallback, useEffect, useState } from 'react'
import { api } from '../../lib/api'
import { cv } from '../../lib/theme'
import type { QlibModelResponse, QlibModelResult } from '../../lib/types'

const W = 420
const H = 110
const PAD = 4

/** Growth-of-one curves on one shared scale, so the lines can be compared. */
function CurveChart({
  series,
  title,
}: {
  series: { label: string; points: number[]; color: string }[]
  title: string
}) {
  const all = series.flatMap((s) => s.points)
  const n = Math.max(0, ...series.map((s) => s.points.length))
  if (!all.length || n < 2) return null
  const lo = Math.min(...all)
  const hi = Math.max(...all)
  const span = hi - lo || 1
  const x = (i: number) => PAD + (i / (n - 1)) * (W - PAD * 2)
  const y = (v: number) => PAD + (1 - (v - lo) / span) * (H - PAD * 2)
  const path = (points: number[]) =>
    points.map((v, i) => `${i === 0 ? 'M' : 'L'}${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join(' ')

  return (
    <div className="w-full max-w-[420px]" title={title}>
      <div className="flex items-center justify-between gap-2">
        <span className="label">Growth of 1</span>
        <span className="flex flex-wrap items-center gap-2 font-mono text-[9px] text-dim">
          {series.map((s) => (
            <span key={s.label} className="flex items-center gap-1">
              <span className="inline-block h-[2px] w-2.5" style={{ background: s.color }} />
              {s.label} {s.points.length ? s.points[s.points.length - 1].toFixed(2) : '—'}
            </span>
          ))}
        </span>
      </div>
      <svg viewBox={`0 0 ${W} ${H}`} width={W} height={H} role="img" aria-label={title} className="mt-1 block">
        <line x1={0} x2={W} y1={y(1)} y2={y(1)} stroke={cv('edge')} strokeDasharray="3 3" />
        {series.map((s) =>
          s.points.length >= 2 ? (
            <path key={s.label} d={path(s.points)} fill="none" stroke={s.color} strokeWidth={1.25} />
          ) : null,
        )}
      </svg>
      <div className="flex justify-between font-mono text-[9px] text-dim">
        <span>first out-of-sample period</span>
        <span>latest</span>
      </div>
    </div>
  )
}

function Stat({ label, value, title }: { label: string; value: string; title?: string }) {
  return (
    <div className="panel px-3 py-2" title={title}>
      <div className="label">{label}</div>
      <div className="num text-sm text-fg">{value}</div>
    </div>
  )
}

const pct = (v: number | null | undefined, digits = 1) =>
  v == null ? '—' : `${(v * 100).toFixed(digits)}%`
const num = (v: number | null | undefined, digits = 2) => (v == null ? '—' : v.toFixed(digits))

function Report({ result }: { result: QlibModelResult }) {
  const p = result.provenance
  const ic = result.rank_ic
  return (
    <div className="grid grid-cols-1 gap-3">
      <div className="panel flex flex-wrap items-center gap-x-4 gap-y-1 p-3 font-mono text-[10px] text-dim">
        <span className="text-fg">{p.model}</span>
        <span>
          qlib <span className="text-fg">{p.qlib}</span>
        </span>
        <span>
          lightgbm <span className="text-fg">{p.lightgbm}</span>
        </span>
        <span>
          horizon <span className="text-fg">{p.horizon_days}d</span>
        </span>
        <span>
          train <span className="text-fg">{p.train_days}d</span> · refit{' '}
          <span className="text-fg">{p.retrain_every}d</span>
        </span>
        <span>
          folds <span className="text-fg">{p.folds}</span>
        </span>
        <span>
          panel <span className="text-fg">{p.symbols}</span> names ×{' '}
          <span className="text-fg">{p.sessions}</span> sessions
        </span>
        <span>
          out-of-sample <span className="text-fg">{p.oos_start}</span> →{' '}
          <span className="text-fg">{p.oos_end}</span> ({p.oos_dates} dates)
        </span>
        <span>
          ran <span className="text-fg">{result.generated_at.replace('T', ' ').replace('+00:00', 'Z')}</span>
        </span>
      </div>

      <div className="grid grid-cols-2 gap-2 sm:grid-cols-5">
        <Stat
          label="RankIC (mean)"
          value={num(ic.mean, 3)}
          title={`Mean Spearman rank correlation between the score and the next ${p.horizon_days}-session return, one value per out-of-sample date.`}
        />
        <Stat label="ICIR" value={num(ic.icir, 3)} title="Mean IC divided by its standard deviation." />
        <Stat
          label="IC hit rate"
          value={pct(ic.hit_rate, 0)}
          title="Share of scored dates where the ranking was right on average."
        />
        <Stat
          label="t-stat"
          value={num(ic.t_stat, 2)}
          title="ICIR × √dates. Under ~2 the mean is indistinguishable from luck."
        />
        <Stat label="IC dates" value={String(ic.n_dates)} />
      </div>

      <div className="panel overflow-auto p-3">
        <div className="label">Ranking · {result.ranking_date}</div>
        <table className="mt-2 w-full max-w-md font-mono text-xs">
          <thead>
            <tr>
              <th className="label text-left">Symbol</th>
              <th className="label text-right">Score</th>
              <th className="label text-right">Percentile</th>
            </tr>
          </thead>
          <tbody>
            {result.ranking.map((row) => (
              <tr key={row.symbol}>
                <td className="text-fg">{row.symbol}</td>
                <td className="num text-right text-fg">{row.score.toFixed(4)}</td>
                <td className="num text-right text-dim">{row.percentile.toFixed(0)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <p className="mt-2 font-mono text-[10px] text-dim">
          An opinion about the next {p.horizon_days} sessions. Never an order — the trading loop does not read
          this.
        </p>
        {result.predictions && (
          <p className="mt-1 font-mono text-[10px] text-dim">
            {result.predictions.dates} out-of-sample dates ({result.predictions.rows} scores) also go to the
            backtest as the <span className="text-fg">qlib Model Rank</span> strategy — the only place this
            ranking is allowed to trade, and only on paper.
          </p>
        )}
      </div>

      <div className="panel flex flex-col gap-3 p-3">
        <div className="label">Out-of-sample behaviour</div>
        <div className="flex flex-wrap gap-4">
          <CurveChart
            title={`Top ${result.top_k.k} by score against the equal-weight universe and ${result.top_k.benchmark}, one point per non-overlapping ${p.horizon_days}-session period.`}
            series={[
              { label: `top ${result.top_k.k}`, points: result.top_k.curve, color: cv('live') },
              { label: 'universe', points: result.top_k.universe_curve, color: cv('accent') },
              { label: result.top_k.benchmark, points: result.top_k.benchmark_curve, color: cv('dim') },
            ]}
          />
          <CurveChart
            title={`Top decile minus bottom decile of the score, one point per non-overlapping ${p.horizon_days}-session period. Before costs: a ranking statistic, not a strategy.`}
            series={[{ label: 'top − bottom decile', points: result.long_short.curve, color: cv('live') }]}
          />
        </div>
        <div className="grid grid-cols-2 gap-2 font-mono text-[10px] text-dim sm:grid-cols-4">
          <span>
            top-{result.top_k.k} per period{' '}
            <span className="text-fg">{pct(result.top_k.mean_period, 2)}</span>
          </span>
          <span>
            universe per period{' '}
            <span className="text-fg">{pct(result.top_k.universe_mean_period, 2)}</span>
          </span>
          <span>
            long–short per period{' '}
            <span className="text-fg">{pct(result.long_short.mean_period, 2)}</span>
          </span>
          <span>
            periods <span className="text-fg">{result.long_short.periods}</span>
          </span>
        </div>
      </div>

      <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
        <div className="panel p-3">
          <div className="label">Decile spread (mean forward return)</div>
          <table className="mt-2 w-full font-mono text-[11px]">
            <tbody>
              {result.deciles.map((d) => (
                <tr key={d.bucket}>
                  <td className="w-16 text-dim">D{d.bucket}</td>
                  <td>
                    <span
                      className="block h-2"
                      style={{
                        width: `${Math.min(100, Math.abs(d.mean_fwd) * 4000)}%`,
                        background: d.mean_fwd >= 0 ? cv('pos') : cv('neg'),
                      }}
                    />
                  </td>
                  <td className="w-20 text-right text-fg">{pct(d.mean_fwd, 2)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p className="mt-1 font-mono text-[10px] text-dim">D1 is the lowest score, D10 the highest.</p>
        </div>

        <div className="panel p-3">
          <div className="label">IC by horizon</div>
          <table className="mt-2 w-full font-mono text-[11px]">
            <thead>
              <tr>
                <th className="label text-left">Hold</th>
                <th className="label text-right">RankIC</th>
                <th className="label text-right">ICIR</th>
                <th className="label text-right">t</th>
              </tr>
            </thead>
            <tbody>
              {result.ic_by_horizon.map((row) => (
                <tr key={row.horizon} className={row.horizon === p.horizon_days ? 'text-fg' : 'text-dim'}>
                  <td>{row.horizon}d</td>
                  <td className="num text-right">{num(row.mean, 3)}</td>
                  <td className="num text-right">{num(row.icir, 3)}</td>
                  <td className="num text-right">{num(row.t_stat, 2)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="label mt-3">Top features (split share)</div>
          <div className="mt-1 grid grid-cols-1 gap-y-0.5 font-mono text-[11px]">
            {result.importance.slice(0, 8).map((f) => (
              <div key={f.name} className="flex items-center justify-between gap-2">
                <span className="text-fg">{f.name}</span>
                <span className="text-dim">{f.share.toFixed(1)}%</span>
              </div>
            ))}
          </div>
        </div>
      </div>

      <div className="panel border-warn p-3 font-mono text-[11px] leading-snug text-warn">
        RESEARCH ONLY. {result.disclaimer} A ~40-name panel is thin for 158 features: read a RankIC of ±0.03
        as noise until the CPCV/PBO gate says otherwise.
      </div>
    </div>
  )
}

export default function QlibModel() {
  const [state, setState] = useState<QlibModelResponse | null>(null)
  const [running, setRunning] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api.qlibModel().then(setState).catch((e) => setError(String(e)))
  }, [])

  // Training takes about a minute on the API host, so the button shows the
  // wait; nothing else on the screen blocks behind it.
  const train = useCallback(() => {
    setRunning(true)
    setError(null)
    api
      .runQlibModel()
      .then(setState)
      .catch((e) => setError(String(e)))
      .finally(() => setRunning(false))
  }, [])

  if (error && !state) return <div className="panel p-3 font-mono text-xs text-neg">{error}</div>
  if (!state) return <div className="font-mono text-xs text-dim">LOADING …</div>

  return (
    <div className="grid grid-cols-1 gap-3">
      <div className="flex flex-wrap items-center gap-3">
        <span className="label">Microsoft qlib · cross-section model</span>
        <span className="font-mono text-[10px] text-warn">RESEARCH ONLY · NEVER TRADES</span>
        <button
          onClick={train}
          disabled={running || !state.available}
          className={`btn ml-auto ${state.available && !running ? 'border-live text-live' : 'text-dim'}`}
        >
          {running ? 'TRAINING …' : state.ready ? 'Refit model' : 'Train model'}
        </button>
      </div>

      {error && <div className="panel p-3 font-mono text-xs text-neg">{error}</div>}
      {running && (
        <div className="font-mono text-xs text-live">
          WALK-FORWARD FIT IN PROGRESS — a ~40-name panel takes a minute or two (the bars fetch on top
          of it). Nothing else on this screen is blocked by it.
        </div>
      )}

      {!state.available && (
        <div className="panel border-warn p-3 font-mono text-[11px] leading-snug text-warn">
          {state.note || 'qlib is not available in this install.'}
          {state.install && (
            <>
              {' '}
              Run <span className="text-fg">{state.install}</span> on the API host, then restart it.
            </>
          )}
        </div>
      )}

      {state.available && !state.result && !running && (
        <div className="panel p-3 font-mono text-xs text-dim">
          No run yet. Train the model to write the first result — it ranks the {state.universe} names in the
          equity universe; it does not trade them.
        </div>
      )}

      {state.result && <Report result={state.result} />}
    </div>
  )
}
