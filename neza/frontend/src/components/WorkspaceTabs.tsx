import { useEffect, useRef, useState } from 'react'
import { TABS, type TabId } from '../lib/config'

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

/** Closable window tabs, drawn below the top bar. The active screen's window is
 *  the one rendered; closing removes it, "+" reopens it via the Screens menu. */
export default function WorkspaceTabs({
  openTabs,
  activeTab,
  onTab,
  onClose,
  onAdd,
}: {
  openTabs: TabId[]
  activeTab: TabId
  onTab: (t: TabId) => void
  onClose: (t: TabId) => void
  onAdd: (t: TabId) => void
}) {
  const [screensOpen, setScreensOpen] = useState(false)
  const menuRef = useRef<HTMLDivElement>(null)
  const closed = TABS.filter((t) => !openTabs.includes(t))

  // Clicking anywhere outside the Screens menu closes it.
  useEffect(() => {
    if (!screensOpen) return
    const onDown = (e: MouseEvent) => {
      if (!menuRef.current?.contains(e.target as Node)) setScreensOpen(false)
    }
    document.addEventListener('mousedown', onDown)
    return () => document.removeEventListener('mousedown', onDown)
  }, [screensOpen])

  return (
    <div className="flex h-7 shrink-0 items-center gap-px border-b border-edge bg-panel px-2 font-mono text-[11px]">
      {openTabs.map((t) => (
        <div
          key={t}
          className={`group flex items-center gap-1 border border-edge px-2 py-0.5 ${
            t === activeTab ? 'bg-panel2 text-fg' : 'text-dim hover:text-fg'
          }`}
          title={SUBTITLE[t]}
        >
          <button onClick={() => onTab(t)} className="uppercase tracking-widest">
            {t}
          </button>
          <button
            onClick={() => window.open(window.location.href, '_blank', 'noopener')}
            className="hidden text-dim hover:text-live group-hover:inline"
            title="Pop out"
          >
            ⧉
          </button>
          {openTabs.length > 1 && (
            <button
              onClick={() => onClose(t)}
              className="hidden text-dim hover:text-neg group-hover:inline"
              title="Close"
            >
              ×
            </button>
          )}
        </div>
      ))}

      {/* Screens menu / add */}
      <div ref={menuRef} className="relative ml-1">
        <button
          onClick={() => setScreensOpen((o) => !o)}
          className="border border-edge px-1.5 text-dim hover:text-fg"
          title="Screens"
        >
          {closed.length ? `+${closed.length}` : '+'}
        </button>
        {screensOpen && (
          <div className="absolute left-0 top-full z-10 mt-1 w-40 border border-edge bg-panel shadow-lg">
            <div className="border-b border-edge px-3 py-1 text-[10px] uppercase tracking-widest text-dim">
              Screens
            </div>
            {closed.map((t) => (
              <button
                key={t}
                onClick={() => {
                  onAdd(t)
                  setScreensOpen(false)
                }}
                className="block w-full px-3 py-1 text-left text-fg hover:bg-panel2"
              >
                {t} <span className="text-[10px] text-dim">· {SUBTITLE[t]}</span>
              </button>
            ))}
            {closed.length === 0 && <div className="px-3 py-1 text-dim">all screens open</div>}
          </div>
        )}
      </div>

      <span className="ml-auto text-[10px] uppercase tracking-widest text-dim">
        {activeTab} · {SUBTITLE[activeTab]}
      </span>
    </div>
  )
}