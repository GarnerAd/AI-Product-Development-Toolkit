import type { BrokerAccountView, BrokerPositionView, TickerChip } from './types'
import { getToken } from './token'

export type TickMessage = {
  type: 'tick'
  data: {
    chips: TickerChip[]
    account?: BrokerAccountView
    positions?: BrokerPositionView[]
  }
  t: number
}
export type LatencyMessage = { type: 'latency'; ms: number }

type MessageHandler = (msg: Record<string, unknown>) => void
type StatusHandler = (online: boolean) => void

const PING_MS = 1000
const WATCHDOG_MS = 5000
const STALE_MS = 15000 // the server pushes a tick every second
const BACKOFF_START_MS = 1000
const BACKOFF_MAX_MS = 15000

/**
 * WebSocket client for the `/ws` stream.
 *
 * Reconnects by itself with exponential backoff, and immediately when the tab
 * becomes visible again — browsers throttle and eventually drop sockets in
 * background tabs, which is what left the dashboard stuck "offline" until a
 * manual refresh. A watchdog also forces a reconnect if the stream goes quiet.
 */
export class MarketSocket {
  private ws: WebSocket | null = null
  private messageHandlers = new Set<MessageHandler>()
  private statusHandlers = new Set<StatusHandler>()
  private pingTimer: number | undefined
  private watchdogTimer: number | undefined
  private reconnectTimer: number | undefined
  private backoff = BACKOFF_START_MS
  private lastMessageAt = 0
  private stopped = false
  private seq = 0
  private pending = new Map<number, number>()

  onMessage(h: MessageHandler): () => void {
    this.messageHandlers.add(h)
    return () => this.messageHandlers.delete(h)
  }

  onStatus(h: StatusHandler): () => void {
    this.statusHandlers.add(h)
    return () => this.statusHandlers.delete(h)
  }

  connect(): void {
    this.stopped = false
    document.addEventListener('visibilitychange', this.onVisibility)
    this.open()
  }

  disconnect(): void {
    this.stopped = true
    document.removeEventListener('visibilitychange', this.onVisibility)
    this.stopPing()
    this.stopWatchdog()
    if (this.reconnectTimer != null) window.clearTimeout(this.reconnectTimer)
    this.reconnectTimer = undefined
    const ws = this.ws
    this.ws = null
    ws?.close()
  }

  private open(): void {
    if (this.stopped || this.ws) return
    const proto = location.protocol === 'https:' ? 'wss' : 'ws'
    // The upgrade carries the token in the query string: the browser WebSocket
    // API has no way to set a header on the handshake. Re-sent on every
    // reconnect, so a rotated token takes effect on the next attempt.
    const token = getToken()
    const query = token ? `?token=${encodeURIComponent(token)}` : ''
    const ws = new WebSocket(`${proto}://${location.host}/ws${query}`)
    this.ws = ws

    ws.onopen = () => {
      this.backoff = BACKOFF_START_MS
      this.lastMessageAt = Date.now()
      this.emitStatus(true)
      this.startPing()
      this.startWatchdog()
    }

    ws.onclose = () => {
      if (this.ws !== ws) return // superseded by a newer socket
      this.ws = null
      this.pending.clear()
      this.emitStatus(false)
      this.stopPing()
      this.stopWatchdog()
      this.scheduleReconnect()
    }

    ws.onerror = () => this.emitStatus(false)

    ws.onmessage = (e) => {
      this.lastMessageAt = Date.now()
      let msg: Record<string, unknown>
      try {
        msg = JSON.parse(e.data as string) as Record<string, unknown>
      } catch {
        return
      }
      if (msg.type === 'pong') {
        const token = msg.t as number
        const sentAt = this.pending.get(token)
        if (sentAt != null) {
          this.emit({ type: 'latency', ms: performance.now() - sentAt })
          this.pending.delete(token)
        }
        return
      }
      this.emit(msg)
    }
  }

  private scheduleReconnect(): void {
    if (this.stopped || this.reconnectTimer != null) return
    const delay = this.backoff
    this.backoff = Math.min(this.backoff * 2, BACKOFF_MAX_MS)
    this.reconnectTimer = window.setTimeout(() => {
      this.reconnectTimer = undefined
      this.open()
    }, delay)
  }

  /** Drop the current socket and dial again immediately. */
  private forceReconnect(): void {
    const ws = this.ws
    this.ws = null
    this.stopPing()
    this.stopWatchdog()
    try {
      ws?.close()
    } catch {
      /* already closed */
    }
    this.open()
  }

  private onVisibility = (): void => {
    if (document.visibilityState !== 'visible') return
    if (!this.ws) {
      this.backoff = BACKOFF_START_MS
      if (this.reconnectTimer != null) window.clearTimeout(this.reconnectTimer)
      this.reconnectTimer = undefined
      this.open()
      return
    }
    // Returning from a hidden tab: make sure the socket is still alive.
    if (Date.now() - this.lastMessageAt > STALE_MS) this.forceReconnect()
  }

  private emit(msg: Record<string, unknown>): void {
    for (const h of [...this.messageHandlers]) h(msg)
  }

  private emitStatus(online: boolean): void {
    for (const h of [...this.statusHandlers]) h(online)
  }

  private startPing(): void {
    this.stopPing()
    this.pingTimer = window.setInterval(() => {
      if (this.ws?.readyState !== WebSocket.OPEN) return
      const token = this.seq++
      // Drop pings whose pong never arrived so the map cannot grow unbounded.
      const cutoff = performance.now() - STALE_MS
      for (const [t, sentAt] of this.pending) {
        if (sentAt < cutoff) this.pending.delete(t)
      }
      this.pending.set(token, performance.now())
      this.ws.send(JSON.stringify({ type: 'ping', t: token }))
    }, 1000)
  }

  private stopPing(): void {
    if (this.pingTimer != null) window.clearInterval(this.pingTimer)
    this.pingTimer = undefined
  }

  private startWatchdog(): void {
    this.stopWatchdog()
    this.watchdogTimer = window.setInterval(() => {
      // Hidden tabs are throttled, so a quiet socket there is not evidence of a
      // dead connection.
      if (document.visibilityState === 'hidden') return
      if (Date.now() - this.lastMessageAt > STALE_MS) this.forceReconnect()
    }, WATCHDOG_MS)
  }

  private stopWatchdog(): void {
    if (this.watchdogTimer != null) window.clearInterval(this.watchdogTimer)
    this.watchdogTimer = undefined
  }
}