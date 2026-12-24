import { useState } from 'react'
import type { BrokerAccountView, NewsItem } from '../lib/types'
import { fmtNum, fmtPct, signOf } from '../lib/format'
import { getTheme, toggleTheme, type Theme } from '../lib/theme'

const COLOR = { pos: 'text-pos', neg: 'text-neg', flat: 'text-dim' } as const

/** Live workflow state published by the NODE screen (null on other screens). */
export interface WorkflowStatus {
  runId: number | null
  text: string | null
}

export default function StatusBar({
  news,
  latency,
  paused,
  onTogglePause,
  connected,
  version,
  mode,
  account,
  workflow,
}: {
  news: NewsItem[]
  latency: number | null
  paused: boolean
  onTogglePause: () => void
  connected: boolean
  version: string
  mode: string
  account: BrokerAccountView | null
  workflow: WorkflowStatus | null
}) {
  const [theme, setTheme] = useState<Theme>(() => getTheme())
  const [locked, setLocked] = useState(false)

  return (
    <footer className="flex h-7 shrink-0 items-center gap-3 border-t border-edge bg-panel2 px-3 font-mono text-[11px]">
      <span className="shrink-0 border border-edge px-1.5 text-accent">Main</span>

      {/* LIVE WIRE — BREAKING badge + scrolling ticker */}
      <div className="flex min-w-0 flex-1 items-center gap-2 overflow-hidden border-l border-edge pl-3">
        {!paused && news.length > 0 && (
          <span className="shrink-0 animate-pulse border border-neg px-1 text-[9px] font-bold tracking-widest text-neg">
            BREAKING
          </span>
        )}
        <div className="min-w-0 flex-1 overflow-hidden whitespace-nowrap">
          {paused ? (
            <span className="text-warn">PAUSED</span>
          ) : news.length ? (
            <div className="news-ticker gap-8">
              {[...news, ...news].map((n, i) => (
                <span key={i} className="flex items-center gap-2">
                  <span className="text-live">{n.source}</span>
                  <span className="text-fg">{n.headline}</span>
                </span>
              ))}
            </div>
          ) : (
            <span className="text-dim">no wire data</span>
          )}
        </div>
      </div>

      {/* Active workflow run (published via the NODE screen's SSE stream) */}
      {workflow && (workflow.runId != null || workflow.text) && (
        <span className="shrink-0 truncate border-l border-edge pl-3 text-dim" title={workflow.text ?? ''}>
          {workflow.runId != null && <span className="text-accent">RUN #{workflow.runId}</span>}
          {workflow.runId != null && workflow.text ? ' · ' : null}
          <span className="text-fg">{workflow.text ?? ''}</span>
        </span>
      )}

      {account && (
        <span className="flex shrink-0 items-center gap-2 border-l border-edge pl-3">
          <span className="text-dim">EQ</span>
          <span className="num text-fg">${fmtNum(account.equity, 2)}</span>
          {account.day_pl != null && (
            <span className={`num ${COLOR[signOf(account.day_pl)]}`}>{fmtPct(account.day_pl_pct ?? 0)}</span>
          )}
        </span>
      )}

      <span className="shrink-0 text-dim">
        {connected ? <span className="text-pos">CONNECTED</span> : <span className="text-warn">OFFLINE</span>}
        {latency != null ? ` · ${Math.round(latency)}ms` : ''}
      </span>

      <button
        onClick={onTogglePause}
        className={`shrink-0 border border-edge px-1.5 text-[10px] uppercase tracking-widest ${
          paused ? 'text-warn' : 'text-dim hover:text-fg'
        }`}
        title="Pause the live tape and news wire"
      >
        {paused ? 'Resume' : 'Pause'}
      </button>

      {/* icon toggles: layout, lock, theme, settings */}
      <div className="flex shrink-0 items-center gap-1.5 border-l border-edge pl-3">
        <button className="text-dim hover:text-fg" title="Layout">⛶</button>
        <button
          onClick={() => setLocked((l) => !l)}
          className={locked ? 'text-warn' : 'text-dim hover:text-fg'}
          title={locked ? 'Unlock layout' : 'Lock layout'}
        >
          {locked ? '🔒' : '🔓'}
        </button>
        <button
          onClick={() => setTheme(toggleTheme())}
          className="text-dim hover:text-fg"
          title={`Theme: ${theme}`}
        >
          {theme === 'dark' ? '☾' : '☀'}
        </button>
        <button className="text-dim hover:text-fg" title="Settings">⚙</button>
      </div>

      <span className="shrink-0 text-dim">{mode || 'PAPER'}</span>
      <span className="shrink-0 text-accent">v{version}</span>
    </footer>
  )
}