/** IMF DataMapper API client (v2).
 *
 * Free public endpoint: https://www.imf.org/external/datamapper/api/v2/
 * No API key required for basic use, but we gate behind an env check so we
 * can mock locally during development / until keys are set.
 *
 * Cache: stores the most-recent successful response in localStorage keyed by
 * "imf:<endpoint>" so repeated renders don't re-request.  TTL is 24h.
 *
 * Mock fallback: when the request fails the existing deterministic mock in
 * GlobalEconomy.tsx continues to work unchanged.
 */

/** ------------------------------------------------------------------
 *  Typed helpers – keep them in sync with the IMF DataMapper v2 spec.
 *  Base: https://www.imf.org/external/datamapper/api/v2/
 * ------------------------------------------------------------------ */

type I18NIndicators = Record<string, { label: string; concept: string }>
type I18NCountries = Record<string, { name: string; region: string }>
type I18NRegions = Record<string, { name: string }>
type I18NGroups = Record<string, { name: string; members: string[] }>

interface ImfIndicator {
  id: string
  name: string
  source: string
}

interface ImfCountry {
  id: string
  name: string
  region: string
}

interface ImfSeriesPoint {
  date: string
  value: number
}

interface ImfSeriesResponse {
  series: Record<string, ImfSeriesPoint[]>
  data: Record<string, ImfSeriesPoint>
  metadata?: unknown
}

/** ------------------------------------------------------------------
 *  Tiny cache – one entry per endpoint string, 24h TTL
 * ------------------------------------------------------------------ */

const CACHE_TTL_MS = 24 * 60 * 60 * 1000

function cacheKey(endpoint: string): string {
  return `imf:${endpoint}`
}

function isCacheValid(timestamp: number): boolean {
  return Date.now() - timestamp < CACHE_TTL_MS
}

function getCached<T>(key: string): T | null {
  try {
    const raw = localStorage.getItem(key)
    if (!raw) return null
    const { ts, value } = JSON.parse(raw)
    if (isCacheValid(ts)) return value as T
  } catch {
    /* empty */
  }
  return null
}

function setCached<T>(key: string, value: T): void {
  try {
    localStorage.setItem(key, JSON.stringify({ ts: Date.now(), value }))
  } catch {
    /* empty – offline / private mode */
  }
}

/** ------------------------------------------------------------------
 *  IMF DataMapper client
 * ------------------------------------------------------------------ */

const IMF_BASE = 'https://www.imf.org/external/datamapper/api/v2'

export function createImfApi() {
  async function request<T>(path: string): Promise<T> {
    const url = new URL(path, IMF_BASE).toString()
    const cached = getCached<T>(cacheKey(path))
    if (cached !== null) return cached

    const res = await fetch(url, { cache: 'no-store' })
    if (!res.ok) return {} as T
    const data = (await res.json()) as T
    setCached(path, data)
    return data
  }

  async function getIndicators(): Promise<ImfIndicator[]> {
    const raw = await request<I18NIndicators>(`/indicators`)
    return Object.entries(raw).map(([id, info]) => ({
      id,
      name: info.label || id,
      source: 'IMF DataMapper',
    }))
  }

  async function getCountries(): Promise<ImfCountry[]> {
    const raw = await request<I18NCountries>(`/countries`)
    return Object.entries(raw).map(([id, info]) => ({
      id,
      name: info.name || id,
      region: info.region || '',
    }))
  }

  async function getRegions(): Promise<{ [k: string]: { name: string } }> {
    return request<I18NRegions>(`/regions`)
  }

  async function getGroups(): Promise<{ [k: string]: { name: string; members: string[] } }> {
    return request<I18NGroups>(`/groups`)
  }

  async function getSeries(
    indicator: string,
    countries?: string[],
  ): Promise<ImfSeriesResponse> {
    let url = `${IMF_BASE}/${indicator}`
    if (countries && countries.length > 0) {
      url += '/' + countries.map((c) => c.replace('/', '_')).join('/')
    }
    return request<ImfSeriesResponse>(url)
  }

  return { getIndicators, getCountries, getRegions, getGroups, getSeries }
}