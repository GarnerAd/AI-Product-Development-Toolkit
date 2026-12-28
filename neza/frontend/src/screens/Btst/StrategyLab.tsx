import { useCallback, useEffect, useState } from 'react'
import { api } from '../../lib/api'
import type { StrategyLiveRecord, StrategyStatus, StrategyTrial } from '../../lib/types'

const CLASS_COLOR: Record<string, string> = {
  equity: 'text-fg',
  crypto: 'text-accent',
  any: 'text-dim',
}

const LIVE_TONE: Record<string, string> = {
  'tape disagrees': 'text-neg',
  'tape agrees': 'text-live',
}

function fmtParams(p: Record<string, number | number[]>): string {
  const parts = Object.entries(p).map(([k, v]) => `${k}=${Array.isArray(v) ? v.join('/') : v}`)
  return parts.length ? parts.join(' · ') : '—'
}

function fmtTs(ts: string | null): string {
  return ts ? ts.slice(0, 16).replace('T', ' ') : '—'
}

/** "14 · -0.90R" — round trips closed, and what each was worth in R. */
function liveLabel(record: StrategyLiveRecord | null): string {
  if (!record || !record.round_trips) return '—'
  if (record.avg_r == null) return `${record.round_trips} · —`
  const r = `${record.avg_r >= 0 ? '+' : ''}${record.avg_r.toFixed(2)}R`
  return `${record.round_trips} · ${r}`
}

function liveTone(record: StrategyLiveRecord | null): string {
  if (!record || record.avg_r == null) return 'text-dim'
  return LIVE_TONE[record.verdict] ?? (record.avg_r < 0 ? 'text-neg' : 'text-live')
}

/** The tape's verdict and the exits that produced it, on hover. */
function liveTitle(record: StrategyLiveRecord | null): string {
  if (!record || !record.round_trips) return 'No closed round trips yet'
  const mean =
    record.avg_r == null
      ? '—'
      : `${record.avg_r.toFixed(2)}R${record.se_r == null ? '' : ` ± ${record.se_r.toFixed(2)}`}`
  const exits = Object.entries(record.exits)
    .map(([reason, v]) => `${reason} ${v.n}${v.avg_r == null ? '' : ` @ ${v.avg_r.toFixed(2)}R`}`)
    .join(' · ')
  const exitNote = exits ? ` — ${exits}` : ''
  return `${record.verdict}: ${record.round_trips} round trips, mean ${mean}${exitNote}`
}

/** "6.5R · 2 dry" — what the rule has left to stake, and the patience it has used. */
function stakeLabel(row: StrategyStatus): string {
  if (row.stake_r == null) return '—'
  const left = `${row.stake_r.toFixed(1)}R`
  if (row.dead) return `${left} · dead`
  return row.dry_sessions > 0 ? `${left} · ${row.dry_sessions} dry` : left
}

function stakeTone(row: StrategyStatus): string {
  if (row.stake_r == null) return 'text-dim'
  if (row.dead) return 'text-neg'
  return row.stake_r < 4 ? 'text-warn' : 'text-fg'
}

/**
 * What the self-improvement loop last decided about each strategy.
 *
 * Every row is the verdict of the nightly review (score = average deflated
 * Sharpe over the strategy's own asset-class universe, note = how many symbols
 * the gate approved) plus the last accepted walk-forward params. The review
 * follows the gate: a strategy stays on while the gate approves it on at least
 * one symbol it could be asked to trade, and "enabled" is false once it has
 * gone `UNDERPERFORM_DAYS` nights with nothing passing, so the agent stops
 * proposing it.
 *
 * Live is the other half of the verdict: the round trips the rule actually
 * closed and their mean R, replayed from the trade log. When that record says
 * the rule has stopped paying (mean R's error bar entirely below zero, over at
 * least twenty trips) the nightly review counts the night as a failure however
 * well the backtest scores.
 *
 * Best / ×N come from the trial ledger (`strategy_trials`), which keeps every
 * gate verdict rather than the last one. Click a row to read its recent
 * verdicts and why they were rejected.
 */
export default function StrategyLab() {
  const [rows, setRows] = useState<StrategyStatus[]>([])
  const [error, setError] = useState<string | null>(null)
  const [open, setOpen] = useState<string | null>(null)
  const [trials, setTrials] = useState<Record<string, StrategyTrial[]>>({})
  const [trialError, setTrialError] = useState<string | null>(null)

  const load = useCallback(() => {
    setError(null)
    setTrialError(null)
    setTrials({})
    api
      .strategyStatus()
      .then((r) => setRows(r.strategies))
      .catch((e) => setError(String(e)))
  }, [])

  const toggle = useCallback(
    (id: string) => {
      if (open === id) {
        setOpen(null)
        return
      }
      setOpen(id)
      if (trials[id]) return
      setTrialError(null)
      api
        .strategyHistory(id, 25)
        .then((r) => setTrials((h) => ({ ...h, [id]: r.trials })))
        .catch((e) => setTrialError(String(e)))
    },
    [open, trials],
  )

  useEffect(() => {
    load()
  }, [load])

  return (
    <div className="flex flex-col gap-3">
      <div className="panel p-3 font-mono text-[11px] leading-snug text-dim">
        Nightly review scores each strategy on its own asset class with real bars only; a
        strategy with no real history is skipped, never invented. It follows the gate: a
        strategy stays on while the gate approves it on at least one symbol it could trade,
        and is switched off after five nights with none passing. Live is what the rule
        actually realised, in R — a negative record over twenty or more round trips counts a
        night as a failure even when the gate approves. Stake is the bankroll: eight R to start,
        every round trip booked against it, and the stake sets the size of the bet. Spend it and
        the rule is off until the weekly walk-forward accepts it again; double it and the rule
        pays for a challenger of its own. Weekly walk-forward tunes on the first
        70% and gates the held-out tail, so accepted params are out-of-sample.
        <button onClick={load} className="btn ml-3 border-live text-live">
          Refresh
        </button>
      </div>

      {error && <div className="panel p-3 font-mono text-xs text-neg">{error}</div>}

      <div className="panel overflow-auto">
        <table className="w-full font-mono text-xs">
          <thead>
            <tr className="border-b border-edge text-dim">
              <th className="px-3 py-2 text-left font-medium">Strategy</th>
              <th className="px-3 py-2 text-left font-medium">Class</th>
              <th className="px-3 py-2 text-left font-medium">Course</th>
              <th className="px-3 py-2 text-right font-medium" title="Average deflated Sharpe over the strategy's universe. 0.0 = no edge beyond luck.">
                Score
              </th>
              <th className="px-3 py-2 text-right font-medium" title="Best deflated Sharpe ever filed in the trial ledger, and how many real-bar verdicts were recorded.">
                Best
              </th>
              <th className="px-3 py-2 text-right font-medium" title="Consecutive nightly reviews with no symbol clearing the gate.">
                Fails
              </th>
              <th className="px-3 py-2 text-right font-medium" title="Round trips the rule actually closed and their mean R, measured against the stop set at entry. The nightly review counts a night as a failure when this record says the rule has stopped paying.">
                Live
              </th>
              <th className="px-3 py-2 text-right font-medium" title="Bankroll in R: eight stop-outs to start, plus or minus every round trip the rule has closed. The stake is also the size — half the bankroll bets half, double bets double. A rule that spends it is switched off until the weekly walk-forward accepts it again; one that doubles it pays for a challenger rule.">
                Stake
              </th>
              <th className="px-3 py-2 text-left font-medium">Note</th>
              <th className="px-3 py-2 text-left font-medium">Active params</th>
            </tr>
          </thead>
          <tbody>
            {rows.flatMap((r) => {
              const item = trials[r.id]
              const expanded = open === r.id
              const out = [
                <tr
                  key={r.id}
                  onClick={() => toggle(r.id)}
                  className="cursor-pointer border-b border-edge text-fg"
                  title="Click to read this strategy's recent gate verdicts"
                >
                  <td className="px-3 py-1.5">
                    <div>
                      <span className="mr-1 text-dim">{expanded ? '▾' : '▸'}</span>
                      {r.name}
                    </div>
                    <div className="text-[10px] text-dim">{r.id}</div>
                  </td>
                  <td className={`px-3 py-1.5 ${CLASS_COLOR[r.asset_class] ?? 'text-fg'}`}>
                    {r.panel ? `${r.asset_class} panel` : r.asset_class}
                  </td>
                  <td className="px-3 py-1.5 text-[10px] text-dim">
                    {r.research
                      ? 'RESEARCH'
                      : r.live && r.enabled
                        ? 'PROPOSABLE'
                        : r.live
                          ? 'SWITCHED OFF'
                          : 'BACKTEST ONLY'}
                  </td>
                  <td className="px-3 py-1.5 text-right">
                    {r.last_score == null ? '—' : r.last_score.toFixed(2)}
                  </td>
                  <td className="px-3 py-1.5 text-right">
                    {r.best_deflated_sharpe == null ? '—' : r.best_deflated_sharpe.toFixed(2)}
                    {r.attempts > 0 && (
                      <span className="ml-1 text-[10px] text-dim">×{r.attempts}</span>
                    )}
                  </td>
                  <td className={`px-3 py-1.5 text-right ${r.consecutive_failures > 0 ? 'text-warn' : 'text-dim'}`}>
                    {r.reviewed ? r.consecutive_failures : '—'}
                  </td>
                  <td
                    className={`px-3 py-1.5 text-right ${liveTone(r.live_record)}`}
                    title={liveTitle(r.live_record)}
                  >
                    {liveLabel(r.live_record)}
                  </td>
                  <td className={`px-3 py-1.5 text-right ${stakeTone(r)}`}>
                    {stakeLabel(r)}
                  </td>
                  <td className="px-3 py-1.5 text-[10px] text-dim">{r.note || '—'}</td>
                  <td className="px-3 py-1.5 text-[10px]">
                    {fmtParams(r.active_params)}
                    {Object.keys(r.tuned_params).length > 0 && (
                      <span className="ml-1 text-live">(tuned)</span>
                    )}
                  </td>
                </tr>,
              ]
              if (expanded) {
                out.push(
                  <tr key={`${r.id}-trials`} className="border-b border-edge">
                    <td colSpan={10} className="px-3 py-2">
                      {trialError && <div className="text-[10px] text-neg">{trialError}</div>}
                      {!item && !trialError && (
                        <div className="text-[10px] text-dim">LOADING …</div>
                      )}
                      {item && !item.length && (
                        <div className="text-[10px] text-dim">
                          No recorded verdicts yet — run the nightly review or{' '}
                          <span className="text-fg">scripts/strategy_sweep.py --record</span>.
                        </div>
                      )}
                      {item && item.length > 0 && (
                        <div className="flex flex-col gap-1">
                          {item.map((t) => (
                            <div key={t.id} className="flex flex-wrap gap-x-3 font-mono text-[10px]">
                              <span className="w-28 text-dim">{fmtTs(t.ts)}</span>
                              <span className="w-28 text-fg">{t.scope}</span>
                              <span className={`w-10 text-right ${t.passed ? 'text-live' : 'text-warn'}`}>
                                {t.deflated_sharpe == null ? '—' : t.deflated_sharpe.toFixed(2)}
                              </span>
                              <span className="text-dim">
                                {t.origin} · {t.source} · {t.n_bars ?? '—'} bars → {t.data_end ?? '—'}
                              </span>
                              <span className="text-dim">
                                {t.reasons.length ? t.reasons.join('; ') : 'passed'}
                              </span>
                            </div>
                          ))}
                        </div>
                      )}
                    </td>
                  </tr>,
                )
              }
              return out
            })}
            {!rows.length && !error && (
              <tr>
                <td colSpan={9} className="px-3 py-3 text-dim">
                  LOADING …
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  )
}
