export type Theme = 'dark' | 'paper'

const STORAGE_KEY = 'neza-theme'

export function getTheme(): Theme {
  try {
    return localStorage.getItem(STORAGE_KEY) === 'paper' ? 'paper' : 'dark'
  } catch {
    return 'dark'
  }
}

function apply(theme: Theme) {
  if (theme === 'paper') document.documentElement.dataset.theme = 'paper'
  else delete document.documentElement.dataset.theme
}

export function setTheme(theme: Theme) {
  apply(theme)
  try {
    localStorage.setItem(STORAGE_KEY, theme)
  } catch {
    /* storage unavailable (private mode) — theme just won't persist */
  }
}

export function toggleTheme(): Theme {
  const next: Theme = getTheme() === 'dark' ? 'paper' : 'dark'
  setTheme(next)
  return next
}

/** Apply the persisted theme before first paint to avoid a dark flash. */
export function initTheme() {
  apply(getTheme())
}

/** Resolve a token to a CSS color usable in SVG presentation attributes or
 *  inline styles: `cv('live')` → `rgb(var(--c-live))`, `cv('pos', '0.4')` →
 *  `rgb(var(--c-pos) / 0.4)`. Charts read colors through this, never hex. */
export function cv(name: string, alpha?: string): string {
  return alpha ? `rgb(var(--c-${name}) / ${alpha})` : `rgb(var(--c-${name}))`
}

/** Fallback used when a token is unreadable (e.g. before stylesheets apply). */
const FALLBACK_TRIPLET = '100 116 139'

/**
 * Resolve a token to a concrete colour string for libraries that parse colours
 * in JS (canvas renderers like lightweight-charts, which throw
 * `Cannot parse color: rgb(var(--c-dim))` on `var()`). Reads the live triplet
 * off the document so the chart follows the active theme:
 *   chartColor('dim')       → 'rgb(100, 116, 139)'
 *   chartColor('edge', 0.4) → 'rgba(38, 38, 38, 0.4)'
 * DOM/SVG styling should keep using `cv()`.
 */
export function chartColor(name: string, alpha?: number): string {
  const raw = getComputedStyle(document.documentElement)
    .getPropertyValue(`--c-${name}`)
    .trim()
  const parts = (raw || FALLBACK_TRIPLET).split(/\s+/)
  const [r, g, b] = parts.length === 3 ? parts : FALLBACK_TRIPLET.split(/\s+/)
  return alpha != null ? `rgba(${r}, ${g}, ${b}, ${alpha})` : `rgb(${r}, ${g}, ${b})`
}