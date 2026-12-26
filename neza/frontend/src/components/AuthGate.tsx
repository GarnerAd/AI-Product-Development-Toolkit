import { useEffect, useState, type ReactNode } from 'react'
import LockScreen from './LockScreen'
import { api, UnauthorizedError } from '../lib/api'
import { onUnauthorized } from '../lib/token'

/**
 * Runs the dashboard only once the API has agreed to talk to it.
 *
 * Boot spends one authenticated request — `/api/system/meta` — and reads the
 * answer: 401 means a token is configured and this device has not got it (or
 * has a stale one), so the lock screen goes up before any pane mounts and
 * before the socket dials. Anything else opens the dashboard, including no
 * answer at all: a server that is down must not be mistaken for a locked one,
 * and the shell already knows how to show OFFLINE.
 */
export default function AuthGate({ children }: { children: ReactNode }) {
  const [state, setState] = useState<'checking' | 'open' | 'locked'>('checking')

  useEffect(() => {
    let alive = true
    api
      .meta()
      .then(() => alive && setState('open'))
      .catch((err) => alive && setState(err instanceof UnauthorizedError ? 'locked' : 'open'))
    return () => {
      alive = false
    }
  }, [])

  // A 401 from anything later — the token was rotated while the tab sat open —
  // puts the lock screen up rather than leaving every pane to fail on its own.
  useEffect(() => onUnauthorized(() => setState('locked')), [])

  if (state === 'checking') {
    return (
      <div className="flex h-full items-center justify-center font-mono text-xs text-dim">
        connecting…
      </div>
    )
  }
  if (state === 'locked') return <LockScreen onUnlock={() => setState('open')} />
  return <>{children}</>
}
