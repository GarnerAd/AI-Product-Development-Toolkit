import { useCallback, useEffect, useState } from 'react'
import { api } from '../../lib/api'
import type { StrategyStatus, StrategyTrial } from '../../lib/types'

const CLASS_COLOR: Record<string, string> = {
  equity: 'text-fg',
  crypto: 'text-accent',
  any: 'text-dim',
}

function fmtParams(p: Record<string, number | number[]>): string {
  const parts = Object.entries(p).map(([k, v]) => `${k}=${Array.isArray(v) ? v.join('/') : v}`)
  return parts.length ? parts.join(' · ') : '—'
}

function fmtTs(ts: string | null): string {
  return ts ? ts.slice(0, 16).replace('T', ' ') : '—'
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
        and is switched off after five nights with none passing. Weekly walk-forward tunes on
        the first 70% and gates the held-out tail, so accepted params are out-of-sample.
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
                    {r.live && r.enabled ? 'PROPOSABLE' : r.live ? 'SWITCHED OFF' : 'BACKTEST ONLY'}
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
                    <td colSpan={8} className="px-3 py-2">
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
                <td colSpan={8} className="px-3 py-3 text-dim">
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
