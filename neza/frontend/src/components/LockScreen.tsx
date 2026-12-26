import { useState, type FormEvent } from 'react'
import { api, UnauthorizedError } from '../lib/api'
import { APP_NAME } from '../lib/config'
import { clearToken, setToken } from '../lib/token'

/**
 * The door: one field for the token from `make token`.
 *
 * Shown by `AuthGate` when the API answers 401. There is no "auth enabled" flag
 * to ask the server for, and that is deliberate — the only thing that can be
 * trusted about the guard is the guard itself, so the answer to a real request
 * decides whether this form appears.
 *
 * The token is checked by spending it on a real request rather than by trusting
 * the field: a typo has to fail here, with one sentence, instead of as a wall
 * of empty panes and a socket that keeps dropping.
 */
export default function LockScreen({ onUnlock }: { onUnlock: () => void }) {
  const [value, setValue] = useState('')
  const [visible, setVisible] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  async function submit(e: FormEvent) {
    e.preventDefault()
    const token = value.trim()
    if (!token || busy) return
    setBusy(true)
    setError(null)
    setToken(token)
    try {
      await api.meta() // a 401 here is the wrong token
      onUnlock()
    } catch (err) {
      clearToken()
      setError(
        err instanceof UnauthorizedError
          ? 'That token was refused.'
          : 'No answer from the API — is the server up?',
      )
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="flex h-full items-center justify-center bg-void p-4">
      <form onSubmit={submit} className="panel w-full max-w-sm p-4">
        <div className="label mb-2">{APP_NAME}</div>
        <h1 className="mb-1 font-mono text-sm text-fg">API token required</h1>
        <p className="mb-3 text-xs leading-relaxed text-dim">
          This dashboard is served by the trading API on your network, so it asks for the token
          printed by <span className="font-mono text-fg">make token</span> before it loads
          anything.
        </p>
        <input
          type={visible ? 'text' : 'password'}
          value={value}
          onChange={(e) => setValue(e.target.value)}
          placeholder="paste the token"
          autoFocus
          autoComplete="off"
          autoCapitalize="none"
          autoCorrect="off"
          spellCheck={false}
          className="mb-2 w-full border border-edge bg-void px-2 py-1.5 font-mono text-xs text-fg outline-none focus:border-accent"
        />
        {error && <div className="mb-2 font-mono text-xs text-neg">{error}</div>}
        <div className="flex items-center gap-3">
          <button
            type="submit"
            disabled={busy || !value.trim()}
            className="border border-edge px-3 py-1 font-mono text-xs text-fg hover:border-accent hover:text-accent disabled:opacity-40"
          >
            {busy ? 'Checking…' : 'Unlock'}
          </button>
          <button
            type="button"
            onClick={() => setVisible((v) => !v)}
            className="font-mono text-[10px] uppercase tracking-[0.18em] text-dim hover:text-fg"
          >
            {visible ? 'Hide' : 'Show'}
          </button>
        </div>
      </form>
    </div>
  )
}
