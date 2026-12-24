/**
 * Keep the display awake while the terminal is open.
 *
 * Browsers only grant a screen wake lock to a *visible* page, so the lock is
 * re-acquired whenever the tab becomes visible again. Unsupported browsers are
 * a no-op — the dashboard still works, it just follows the OS sleep settings.
 */

type Sentinel = {
  release: () => Promise<void>
  addEventListener: (type: 'release', listener: () => void) => void
}

type WakeLockCapableNavigator = Navigator & {
  wakeLock?: { request: (type: 'screen') => Promise<Sentinel> }
}

export function keepScreenAwake(): () => void {
  let sentinel: Sentinel | null = null
  let stopped = false

  const request = async () => {
    if (stopped || document.visibilityState !== 'visible') return
    const wakeLock = (navigator as WakeLockCapableNavigator).wakeLock
    if (!wakeLock) return
    try {
      sentinel = await wakeLock.request('screen')
      sentinel.addEventListener('release', () => {
        sentinel = null
      })
    } catch {
      sentinel = null // denied (battery saver, permissions, unsupported)
    }
  }

  const onVisibility = () => {
    if (document.visibilityState === 'visible' && !sentinel) void request()
  }

  void request()
  document.addEventListener('visibilitychange', onVisibility)

  return () => {
    stopped = true
    document.removeEventListener('visibilitychange', onVisibility)
    const current = sentinel
    sentinel = null
    void current?.release().catch(() => {})
  }
}
