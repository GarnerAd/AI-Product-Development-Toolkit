import { useEffect, useRef, useState } from 'react'
import { APP_NAME, TABS, type TabId } from '../lib/config'
import LiveValue from './LiveValue'
import ModeSwitch from './ModeSwitch'
import { fmtNum, fmtPct, signOf, type Sign } from '../lib/format'
import type { LiveTradingStatus, TickerChip } from '../lib/types'

const COLOR: Record<Sign, string> = {
  pos: 'text-pos',
  neg: 'text-neg',
  flat: 'text-dim',
}

const SUBTITLE: Record<TabId, string> = {
  MKTS: 'MACRO REGIME',
  BTST: 'BACKTEST LAB',
  PORT: 'PORTFOLIO',
  NODE: 'ALGO TRADING',
  AGENTS: 'AGENT DESK',
  NEWS: 'WIRE',
  RSCH: 'EQUITY RESEARCH',
  ECON: 'GLOBAL ECONOMY',
  SOV: 'SOVEREIGN BONDS',
}

/** Quick-launch chips; the rest collapse into the "+n" overflow menu. */
const QUICK: TabId[] = ['MKTS', 'PORT', 'NODE', 'NEWS']

function decimals(price: number): number {
  return price < 10 ? 4 : 2
}

function tzShort(): string {
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
  return tz.split('/').pop()?.replace('_', ' ') || tz
}

export default function TopBar({
  activeTab,
  onTab,
  chips,
  clock,
  connected,
  liveStatus,
  onLiveChange,
}: {
  activeTab: TabId
  onTab: (t: TabId) => void
  chips: TickerChip[]
  clock: string
  connected: boolean
  liveStatus: LiveTradingStatus | null
  onLiveChange: (next: LiveTradingStatus) => void
}) {
  const [query, setQuery] = useState('')
  const [paletteOpen, setPaletteOpen] = useState(false)
  const [overflowOpen, setOverflowOpen] = useState(false)
  const inputRef = useRef<HTMLInputElement>(null)
  const paletteRef = useRef<HTMLDivElement>(null)
  const overflowRef = useRef<HTMLDivElement>(null)

  // Backtick opens the "search everything" command line; Escape closes it.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === '`') {
        e.preventDefault()
        inputRef.current?.focus()
        setPaletteOpen(true)
      } else if (e.key === 'Escape') {
        setPaletteOpen(false)
        setOverflowOpen(false)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  // A click anywhere outside an open menu dismisses it.
  useEffect(() => {
    if (!paletteOpen && !overflowOpen) return
    const onDown = (e: MouseEvent) => {
      const target = e.target as Node
      if (paletteOpen && !paletteRef.current?.contains(target)) setPaletteOpen(false)
      if (overflowOpen && !overflowRef.current?.contains(target)) setOverflowOpen(false)
    }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  }, [paletteOpen, overflowOpen])

  const matches = TABS.filter(
    (t) =>
      query.trim() === '' ||
      t.toLowerCase().includes(query.trim().toLowerCase()) ||
      SUBTITLE[t].toLowerCase().includes(query.trim().toLowerCase()),
  )

  const overflow = TABS.filter((t) => !QUICK.includes(t))

  const launch = (t: TabId) => {
    onTab(t)
    setQuery('')
    setPaletteOpen(false)
    setOverflowOpen(false)
  }

  return (
    <header className="relative z-20 flex h-10 shrink-0 items-center gap-3 border-b border-edge bg-panel2 px-3 font-mono text-xs">
      <span className="shrink-0 font-bold tracking-[0.25em] text-fg">{APP_NAME}</span>
      <span className="shrink-0 text-accent">›</span>

      {/* Command line — "Search everything", opened with the backtick key */}
      <div ref={paletteRef} className="relative flex min-w-0 shrink items-center self-stretch">
        <span className="mr-1 text-accent">⌕</span>
        <input
          ref={inputRef}
          value={query}
          onChange={(e) => {
            setQuery(e.target.value)
            setPaletteOpen(true)
          }}
          onFocus={() => setPaletteOpen(true)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && matches.length) launch(matches[0])
          }}
          placeholder="Search everything  ( ` )"
          spellCheck={false}
          className="w-48 bg-transparent font-mono text-xs text-fg outline-none placeholder:text-dim"
        />
        {paletteOpen && (
          <div className="absolute left-0 top-full mt-1 w-56 border border-edge bg-panel shadow-lg">
            {matches.map((t) => (
              <button
                key={t}
                onClick={() => launch(t)}
                className="flex w-full items-center justify-between px-3 py-1.5 text-left hover:bg-panel2"
              >
                <span className="text-fg">{t}</span>
                <span className="text-[10px] text-dim">{SUBTITLE[t]}</span>
              </button>
            ))}
            {matches.length === 0 && <div className="px-3 py-1.5 text-dim">no screens match</div>}
          </div>
        )}
      </div>

      {/* Quick-launch chips + overflow */}
      <nav className="flex shrink-0 items-center gap-1 self-stretch">
        {QUICK.map((t) => (
          <button
            key={t}
            onClick={() => launch(t)}
            className={`self-center border px-1.5 text-[10px] tracking-widest ${
              activeTab === t ? 'border-accent text-accent' : 'border-edge text-dim hover:text-fg'
            }`}
          >
            {t}
          </button>
        ))}
        {overflow.length > 0 && (
          <div ref={overflowRef} className="relative self-center">
            <button
              onClick={() => setOverflowOpen((o) => !o)}
              className="border border-edge px-1.5 text-[10px] text-dim hover:text-fg"
            >
              +{overflow.length}
            </button>
            {overflowOpen && (
              <div className="absolute left-0 top-full mt-1 w-28 border border-edge bg-panel shadow-lg">
                {overflow.map((t) => (
                  <button
                    key={t}
                    onClick={() => launch(t)}
                    className="block w-full px-3 py-1 text-left hover:bg-panel2"
                  >
                    {t}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
      </nav>

      {/* live ticker chips */}
      <div className="ml-auto flex min-w-0 items-center gap-3 overflow-x-auto">
        {chips.slice(0, 3).map((c) => (
          <div key={c.symbol} className="num flex shrink-0 items-center gap-2 text-xs">
            <span className="text-dim">{c.symbol}</span>
            <LiveValue value={c.price} format={(n) => fmtNum(n, decimals(c.price))} className="text-fg" />
            <span className={COLOR[signOf(c.change_pct)]}>{fmtPct(c.change_pct)}</span>
          </div>
        ))}
      </div>

      {/* broker account switch: PAPER ⇄ LIVE (own group — the teal LIVE next to
          it is the websocket, not the money) */}
      <div className="flex shrink-0 items-center border-l border-edge pl-3">
        <ModeSwitch status={liveStatus} onChanged={onLiveChange} />
      </div>

      {/* right cluster: bell · live · credits · time · help · user */}
      <div className="flex shrink-0 items-center gap-3 border-l border-edge pl-3">
        <button className="text-dim hover:text-fg" title="Alerts (no feed yet)">🔔</button>
        <span className={`flex items-center gap-1.5 ${connected ? 'text-pos' : 'text-warn'}`}>
          <span className={`inline-block h-1.5 w-1.5 ${connected ? 'animate-pulse bg-pos' : 'bg-warn'}`} />
          {connected ? 'LIVE' : 'OFFLINE'}
        </span>
        <span className="text-dim" title="data credits — no metering backend yet">CR —</span>
        <span className="num text-dim" title={Intl.DateTimeFormat().resolvedOptions().timeZone}>
          {clock} {tzShort()}
        </span>
        <button className="text-accent" title="User">⚙</button>
      </div>
    </header>
  )
}