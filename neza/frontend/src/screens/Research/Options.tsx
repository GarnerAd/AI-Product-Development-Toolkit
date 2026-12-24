import { useMemo, useState } from 'react'
import type { OptionContractView, OptionsChainResponse } from '../../lib/types'
import { Note, Notice } from './parts'

const fmt = (v: number | null | undefined): string => (v == null ? '—' : v.toFixed(2))
const fmtVol = (v: number | null | undefined): string => (v == null ? '—' : String(v))

/** Merge call and put legs onto one row per strike for a classic chain layout. */
function strikes(calls: OptionContractView[], puts: OptionContractView[]) {
  const byStrike = new Map<number, { call?: OptionContractView; put?: OptionContractView }>()
  for (const c of calls) byStrike.set(c.strike, { ...byStrike.get(c.strike), call: c })
  for (const p of puts) byStrike.set(p.strike, { ...byStrike.get(p.strike), put: p })
  return [...byStrike.entries()].sort(([a], [b]) => a - b)
}

function Leg({ c }: { c?: OptionContractView }) {
  if (!c) {
    return (
      <>
        <td className="px-2 py-1 text-right text-dim">—</td>
        <td className="px-2 py-1 text-right text-dim">—</td>
        <td className="px-2 py-1 text-right text-dim">—</td>
        <td className="px-2 py-1 text-right text-dim">—</td>
      </>
    )
  }
  return (
    <>
      <td className="px-2 py-1 text-right text-pos">{fmt(c.bid)}</td>
      <td className="px-2 py-1 text-right text-fg">{fmt(c.ask)}</td>
      <td className="px-2 py-1 text-right text-dim">{fmt(c.last)}</td>
      <td className="px-2 py-1 text-right text-dim">{fmtVol(c.volume)}</td>
    </>
  )
}

/**
 * Read-only option chain for one underlying, grouped by expiry.
 *
 * Quotes are the indicative feed's latest bid/ask. Options order placement is
 * not wired into the app yet, so this panel is a viewer, not a ticket.
 */
export default function Options({ data }: { data: OptionsChainResponse }) {
  const expiries = useMemo(() => Object.keys(data.chain).sort(), [data.chain])
  const [expiry, setExpiry] = useState<string | null>(null)

  if (expiries.length === 0) {
    return (
      <Notice>
        No listed options for {data.underlying} — the snapshot feed returned no contracts.
      </Notice>
    )
  }

  const active = expiry && data.chain[expiry] ? expiry : expiries[0]
  const leg = data.chain[active]
  const rows = strikes(leg.call, leg.put)


  return (
    <div className="panel p-3">
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <span className="label">{data.underlying} · option chain</span>
        <span className="ml-auto flex flex-wrap gap-1">
          {expiries.map((e) => (
            <button
              key={e}
              onClick={() => setExpiry(e)}
              className={`border border-edge px-1.5 text-[10px] text-dim hover:text-fg ${e === active ? 'text-live' : ''}`}
            >
              {e}
            </button>
          ))}
        </span>
      </div>

      <div className="overflow-auto">
        <table className="w-full font-mono text-xs">
          <thead>
            <tr className="border-b border-edge text-dim">
              <th className="px-2 py-1 text-right font-medium">Call bid</th>
              <th className="px-2 py-1 text-right font-medium">Call ask</th>
              <th className="px-2 py-1 text-right font-medium">Call last</th>
              <th className="px-2 py-1 text-right font-medium">Call vol</th>
              <th className="px-2 py-1 text-center font-medium">Strike</th>
              <th className="px-2 py-1 text-right font-medium">Put bid</th>
              <th className="px-2 py-1 text-right font-medium">Put ask</th>
              <th className="px-2 py-1 text-right font-medium">Put last</th>
              <th className="px-2 py-1 text-right font-medium">Put vol</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(([strike, { call, put }]) => (
              <tr key={strike} className="border-b border-edge last:border-0">
                <Leg c={call} />
                <td className="px-2 py-1 text-center text-live">{strike}</td>
                <Leg c={put} />
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <Note>
        Indicative feed, latest bid/ask — delayed, not a consolidated quote. Read-only: options order
        placement is not wired into the app yet.
      </Note>
    </div>
  )
}
