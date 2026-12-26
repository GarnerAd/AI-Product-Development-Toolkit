/**
 * The shared secret this device sends with every API call.
 *
 * Kept in localStorage because the alternative is retyping a 43-character key
 * every time the phone gives the tab back — the screen sleeps, Safari reclaims
 * it, and the dashboard is a lock screen again. The token never leaves this
 * origin: same-origin fetch and the WebSocket upgrade, nothing else.
 */
const KEY = 'neza.token'

/** Fallback for a browser that refuses localStorage (private mode, blocked
 *  storage): the session works, it just cannot remember the token on reload. */
let memory: string | null = null

export function getToken(): string | null {
  try {
    return window.localStorage.getItem(KEY) || memory
  } catch {
    return memory
  }
}

export function setToken(token: string): void {
  memory = token
  try {
    window.localStorage.setItem(KEY, token)
  } catch {
    /* see `memory` */
  }
}

export function clearToken(): void {
  memory = null
  try {
    window.localStorage.removeItem(KEY)
  } catch {
    /* see `memory` */
  }
}

const unauthorized = new Set<() => void>()

/**
 * Called when a request comes back 401 — a token was rotated, or one was never
 * sent. The gate that listens puts the lock screen up instead of letting every
 * pane report its own failure.
 */
export function onUnauthorized(handler: () => void): () => void {
  unauthorized.add(handler)
  return () => unauthorized.delete(handler)
}

export function notifyUnauthorized(): void {
  for (const handler of [...unauthorized]) handler()
}
