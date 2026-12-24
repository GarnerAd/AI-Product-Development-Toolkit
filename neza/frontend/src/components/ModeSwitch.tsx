import { useEffect, useRef, useState } from 'react'
import { api } from '../lib/api'
import type { LiveTradingStatus } from '../lib/types'

/**
 * Broker account switch: PAPER ⇄ LIVE, driven by `/api/system/live-trading`.
 *
 * The switch is clickable but it is not a way round the locks. Going live asks
 * the server, and the server refuses unless `.env` says `ENABLE_LIVE=true` and
 * `TRADING_MODE=LIVE` *and* the keys answer on the live host. When it refuses,
 * the popover lists every blocker in operator terms — the whole checklist at
 * once rather than one missing setting per attempt.
 *
 * Coming back to paper is one click and no confirmation: that direction is the
 * safe one, and a guard that blocks the safe direction is how a halt gets stuck.
 */
export default function ModeSwitch({
  status,
  onChanged,
}: {
  status: LiveTradingStatus | null
  onChanged: (next: LiveTradingStatus) => void
}) {
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [problem, setProblem] = useState<string | null>(null)
  const boxRef = useRef<HTMLDivElement>(null)

  const live = status?.enabled ?? false
  const authorized = status?.authorized ?? false
  const blockers = status?.blockers ?? []

  // Click-away closes the popover, so a refusal cannot sit on screen forever.
  useEffect(() => {
    if (!open) return
    const onDown = (e: MouseEvent) => {
      if (!boxRef.current?.contains(e.target as Node)) setOpen(false)
    }
    window.addEventListener('mousedown', onDown)
    return () => window.removeEventListener('mousedown', onDown)
  }, [open])

  const apply = async (enabled: boolean) => {
    setBusy(true)
    setProblem(null)
    try {
      const res = await api.setLiveTrading(enabled)
      if (res.error) {
        setProblem([res.error, ...(res.blockers ?? [])].join(': '))
        setOpen(true)
        return
      }
      setOpen(false)
    } catch (exc) {
      // A 5xx or a dead backend is not a refusal to reason about — say it plainly.
      setProblem(exc instanceof Error ? exc.message : 'switch failed')
      setOpen(true)
      return
    } finally {
      setBusy(false)
    }
    // Re-read the server's view rather than assuming the toggle took.
    const next = await api.liveTrading().catch(() => null)
    if (next) onChanged(next)
  }

  const chooseLive = () => {
    if (live) return
    setProblem(null)
    setOpen(true)
  }

  const choosePaper = () => {
    if (!live) return
    void apply(false)
  }

  return (
    <div ref={boxRef} className="relative flex shrink-0 items-center gap-1 font-mono text-[10px]">
      <button
        onClick={choosePaper}
        disabled={busy}
        title="Paper account — simulated fills, no real money"
        className={`border px-1.5 py-0.5 tracking-widest ${
          live ? 'border-edge text-dim hover:text-fg' : 'border-accent text-accent'
        }`}
      >
        PAPER
      </button>
      <button
        onClick={chooseLive}
        disabled={busy}
        title="Live account — real orders, real money"
        className={`border px-1.5 py-0.5 tracking-widest ${
          live ? 'border-neg bg-neg/10 text-neg' : 'border-edge text-dim hover:text-fg'
        }`}
      >
        {busy ? '…' : 'LIVE'}
      </button>

      {open && (
        <div className="absolute right-0 top-full z-30 mt-1 w-72 border border-edge bg-panel p-2 text-[11px] normal-case tracking-normal text-fg shadow-lg">
          {authorized ? (
            <>
              <p className="mb-2 leading-relaxed">
                Route real orders to your Alpaca <span className="text-neg">live</span> account?
                This is real money.
              </p>
              <div className="flex gap-2">
                <button
                  onClick={() => void apply(true)}
                  disabled={busy}
                  className="border border-neg px-2 py-0.5 text-neg hover:bg-neg/10"
                >
                  Go live
                </button>
                <button
                  onClick={() => setOpen(false)}
                  className="border border-edge px-2 py-0.5 text-dim hover:text-fg"
                >
                  Cancel
                </button>
              </div>
            </>
          ) : (
            <>
              <p className="mb-1 text-warn">Live trading is locked</p>
              {blockers.length > 0 && (
                <ul className="mb-2 space-y-0.5 text-dim">
                  {blockers.map((b) => (
                    <li key={b}>· {b}</li>
                  ))}
                </ul>
              )}
              <p className="leading-relaxed text-dim">
                Put your live Alpaca keys and these flags in{' '}
                <span className="text-fg">neza/.env</span>, run{' '}
                <span className="text-fg">make preflight</span>, restart, then click LIVE again.
              </p>
            </>
          )}
          {problem && <p className="mt-2 text-neg">{problem}</p>}
        </div>
      )}
    </div>
  )
}
