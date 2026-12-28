import type {
  AgentDashboard,
  BacktestResponse,
  BrokerAccountView,
  BrokerOrderView,
  BrokerPositionView,
  MacroSeries,
  LiveAttribution,
  LiveRisk,
  LiveTradingResult,
  LiveTradingStatus,
  MarketOverview,
  NewsItem,
  NodeLibraryItem,
  NodeStreamEvent,
  OrderTicket,
  OperatorBlock,
  OptimizationResponse,
  OptionsChainResponse,
  PlaceOrderOutcome,
  PlaceOrderRequest,
  PortfolioOverview,
  QlibModelResponse,
  PortfolioListItem,
  PortfolioManagerOverview,
  TradePnlResult,
  TaxLotView,
  PortfolioTransactionView,
  SessionState,
  SessionCountdown,
  SovereignDetail,
  SovereignList,
  ResearchData,
  ResearchFilings,
  ResearchNews,
  ExitPlanView,
  PortfolioInsights,
  ResearchRelationships,
  ResearchTechnicals,
  Candle,
  EconomyIndicators,
  EconomyTrade,
  StrategyInfo,
  StrategyStatus,
  StrategyTrial,
  SystemMeta,
  TickerChip,
  Timeframe,
  VolSurfaceResponse,
  WorkflowResult,
  WorkflowSummary,
  YieldPoint,
} from './types'
import { getToken, notifyUnauthorized } from './token'

/** Tiny typed REST client. All requests are same-origin: the Vite proxy in
 *  development, uvicorn itself when the API serves the built dashboard. */

/** A 401 — the API wants the token, or no longer accepts the one we hold. */
export class UnauthorizedError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'UnauthorizedError'
  }
}

/** Auth headers for a request; empty when the API has no token configured. */
function authHeaders(extra: Record<string, string> = {}): Record<string, string> {
  const token = getToken()
  return token ? { ...extra, Authorization: `Bearer ${token}` } : extra
}

/** Throw the failure a non-2xx response deserves, telling the gate on a 401. */
function fail(method: string, path: string, status: number): never {
  if (status === 401) {
    notifyUnauthorized()
    throw new UnauthorizedError(`${method} ${path} → 401`)
  }
  throw new Error(`${method} ${path} → ${status}`)
}

async function get<T>(path: string): Promise<T> {
  const res = await fetch(path, { headers: authHeaders() })
  if (!res.ok) fail('GET', path, res.status)
  return res.json() as Promise<T>
}

async function del<T>(path: string): Promise<T> {
  const res = await fetch(path, { method: 'DELETE', headers: authHeaders() })
  if (!res.ok) fail('DELETE', path, res.status)
  return res.json() as Promise<T>
}

async function post<T>(path: string, body: unknown = {}): Promise<T> {
  const res = await fetch(path, {
    method: 'POST',
    headers: authHeaders({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(body ?? {}),
  })
  if (!res.ok) fail('POST', path, res.status)
  return res.json() as Promise<T>
}

export const api = {
  meta: () => get<SystemMeta>('/api/system/meta'),
  liveTrading: () => get<LiveTradingStatus>('/api/system/live-trading'),
  setLiveTrading: (enabled: boolean) =>
    post<LiveTradingResult>('/api/system/live-trading/toggle', { confirm: true, enabled }),
  tickerChips: () => get<{ chips: TickerChip[] }>('/api/markets/ticker-chips'),
  newsWire: (params: { count?: number; sentiment?: boolean } = {}) => {
    const qs = new URLSearchParams()
    if (params.count) qs.set('count', String(params.count))
    if (params.sentiment) qs.set('sentiment', 'true')
    const suffix = qs.toString() ? `?${qs.toString()}` : ''
    return get<{ items: NewsItem[] }>(`/api/markets/news-wire${suffix}`)
  },
  sessions: () => get<{ sessions: SessionState[] }>('/api/system/sessions'),
  research: (symbol: string) => get<ResearchData>(`/api/markets/research/${encodeURIComponent(symbol)}`),
  candles: (symbol: string, period: string, interval: string = '1d') =>
    get<{ symbol: string; candles: Candle[] }>(
      `/api/markets/candles/${encodeURIComponent(symbol)}?period=${period}&interval=${interval}`,
    ),
  technicals: (symbol: string) =>
    get<ResearchTechnicals>(`/api/markets/technicals/${encodeURIComponent(symbol)}`),
  relationships: (symbol: string) =>
    get<ResearchRelationships>(`/api/markets/relationships/${encodeURIComponent(symbol)}`),
  filings: (symbol: string) =>
    get<ResearchFilings>(`/api/markets/filings/${encodeURIComponent(symbol)}`),
  news: (symbol: string) =>
    get<ResearchNews>(`/api/markets/news/${encodeURIComponent(symbol)}`),
  /** Read-only option chain (expiry → calls/puts with live quotes). */
  optionsChain: (symbol: string) =>
    get<OptionsChainResponse>(`/api/markets/options/chain/${encodeURIComponent(symbol)}`),
  sessionCountdowns: () => get<{ countdowns: SessionCountdown[] }>('/api/system/session-countdowns'),
  overview: (timeframe: Timeframe) =>
    get<MarketOverview>(`/api/markets/overview?timeframe=${timeframe}`),
  sovereign: () =>
    get<{
      curve: YieldPoint[]
      source: string
      fred_available: boolean
      as_of: string | null
      mixed_sources: boolean
      sources: string[]
    }>('/api/markets/sovereign'),
  sovereigns: () => get<SovereignList>('/api/markets/sovereigns'),
  sovereignDetail: (country: string) =>
    get<SovereignDetail>(`/api/markets/sovereigns/${encodeURIComponent(country)}`),
  macro: () => get<{ series: MacroSeries[]; fred_available: boolean }>('/api/markets/macro'),
  /** Global Economy: IMF WEO indicators for every country and year at once. */
  economyIndicators: () => get<EconomyIndicators>('/api/economy/indicators'),
  /** UN Comtrade goods exports; `year` omitted → latest year that has rows. */
  economyTrade: (year?: number) =>
    get<EconomyTrade>(`/api/economy/trade${year == null ? '' : `?year=${year}`}`),

  strategies: () => get<{ strategies: StrategyInfo[] }>('/api/backtest/strategies'),
  strategyStatus: () => get<{ strategies: StrategyStatus[] }>('/api/backtest/strategies/status'),
  strategyHistory: (strategy?: string, limit?: number) =>
    get<{ trials: StrategyTrial[] }>(
      `/api/backtest/strategies/history?limit=${limit ?? 50}${strategy ? `&strategy=${encodeURIComponent(strategy)}` : ''}`,
    ),
  runBacktest: (b: { strategy: string; params?: Record<string, number | number[]>; symbol?: string; days?: number }) =>
    post<BacktestResponse>('/api/backtest/run', b),
  optimize: (b: { strategy: string; symbol?: string; days?: number }) =>
    post<OptimizationResponse>('/api/backtest/optimize', b),
  volSurface: (symbol: string, days?: number) =>
    get<VolSurfaceResponse>(
      `/api/backtest/vol-surface?symbol=${encodeURIComponent(symbol)}&days=${days ?? 756}`,
    ),
  /** Last qlib model run. Never trains — `ready: false` until one is asked for. */
  qlibModel: () => get<QlibModelResponse>('/api/backtest/qlib'),
  /** Train the qlib model now. Minutes, synchronous, research only. */
  runQlibModel: () => post<QlibModelResponse>('/api/backtest/qlib/run', {}),

  portfolio: () => get<PortfolioOverview>('/api/portfolio/overview'),
  portfolioAttribution: () => get<LiveAttribution>('/api/portfolio/attribution'),
  portfolioRisk: () => get<LiveRisk>('/api/portfolio/risk'),
  portfolioList: () => get<{ portfolios: PortfolioListItem[] }>('/api/portfolio/portfolios'),
  portfolioCreate: (name: string) => post<Record<string, unknown>>('/api/portfolio/portfolios', { name }),
  portfolioDelete: (name: string) => del<Record<string, unknown>>(`/api/portfolio/portfolios/${encodeURIComponent(name)}`),
  portfolioImport: (name: string, csv: string) =>
    post<Record<string, unknown>>(`/api/portfolio/portfolios/${encodeURIComponent(name)}/import`, { csv }),
  portfolioManagerOverview: (key: string) =>
    get<PortfolioManagerOverview>(`/api/portfolio/portfolios/${encodeURIComponent(key)}/overview`),
  portfolioRecordTransaction: (name: string, tx: { side: string; symbol: string; quantity: number; price: number }) =>
    post<Record<string, unknown>>(`/api/portfolio/portfolios/${encodeURIComponent(name)}/transactions`, tx),
  portfolioLots: (name: string) =>
    get<{ portfolio: string; lots: TaxLotView[] }>(`/api/portfolio/portfolios/${encodeURIComponent(name)}/lots`),
  portfolioTransactions: (name: string) =>
    get<{ portfolio: string; transactions: PortfolioTransactionView[] }>(
      `/api/portfolio/portfolios/${encodeURIComponent(name)}/transactions`,
    ),
  /** Per-trade profit and loss (FIFO-matched closed trades + open positions). */
  portfolioTradePnl: (key: string) =>
    get<TradePnlResult>(`/api/portfolio/portfolios/${encodeURIComponent(key)}/trade-pnl`),
  /** Stop-loss / take-profit levels for every open position (exit plans). */
  exitPlans: () => get<{ plans: ExitPlanView[] }>('/api/portfolio/exit-plans'),
  /** AI read of one portfolio: exposure, P&L and the nearest exit level. */
  portfolioInsights: (key: string) =>
    get<PortfolioInsights>(`/api/portfolio/portfolios/${encodeURIComponent(key)}/insights`),

  // Live broker book (Alpaca paper account, marked to streamed prices).
  brokerAccount: () => get<BrokerAccountView>('/api/broker/account'),
  brokerPositions: () => get<BrokerPositionView[]>('/api/broker/positions'),
  brokerOrders: (status: 'all' | 'open' | 'closed' = 'all', limit = 50) =>
    get<BrokerOrderView[]>(`/api/broker/orders?status=${status}&limit=${limit}`),
  placeOrder: (body: PlaceOrderRequest) => post<PlaceOrderOutcome>('/api/broker/orders', body),
  cancelOrder: (orderId: string) =>
    del<{ cancelled: boolean; order_id: string }>(
      `/api/broker/orders/${encodeURIComponent(orderId)}`,
    ),
  /**
   * Sell (or buy back) the whole position at the market — the operator
   * overruling the bot. The backend stands down from the symbol afterwards so
   * the next cycle does not buy it straight back.
   */
  closePosition: (symbol: string) =>
    post<PlaceOrderOutcome>('/api/broker/positions/close', { symbol }),
  /** Symbols closed by hand that the bot is currently standing down from. */
  operatorBlocks: () => get<{ blocks: OperatorBlock[] }>('/api/broker/blocks'),
  /** Let the bot trade the symbol again before its stand-down expires. */
  releaseBlock: (symbol: string) =>
    del<{ released: boolean; symbol: string }>(
      `/api/broker/blocks/${encodeURIComponent(symbol)}`,
    ),

  dashboard: () => get<AgentDashboard>('/api/agents/dashboard'),
  killSwitch: () => post<{ active: boolean; cancelled_orders: number; flattened_positions: number }>('/api/agents/kill-switch'),
  killSwitchReset: () => post<{ active: boolean }>('/api/agents/kill-switch/reset'),

  nodeLibrary: () => get<{ library: NodeLibraryItem[] }>('/api/nodes/library'),
  nodeMonitor: () => get<WorkflowResult>('/api/nodes/monitor'),
  executeWorkflow: (b: { symbol: string; nodes: { id: string; type: string; params: Record<string, unknown>; position: { x: number; y: number } }[]; edges: { source: string; target: string }[] }) =>
    post<WorkflowResult>('/api/nodes/execute', b),
  deployWorkflow: (b: { symbol: string; nodes: unknown[]; edges: unknown[] }) =>
    post<{ deployed: boolean; nodes: number; edges: number; name: string }>('/api/nodes/deploy', b),
  activeWorkflow: () => get<{ workflow: WorkflowSummary | null }>('/api/nodes/workflows/active'),

  /**
   * Run the graph and receive per-node events as they happen (SSE over fetch).
   *
   * `onEvent` fires for run_started / node_started / node_finished /
   * run_finished, so the canvas can highlight the node actually executing
   * instead of animating a guess.
   */
  streamWorkflow: async (
    b: { symbol: string; nodes: { id: string; type: string; params: Record<string, unknown>; position: { x: number; y: number } }[]; edges: { source: string; target: string }[] },
    onEvent: (e: NodeStreamEvent) => void,
  ): Promise<void> => {
    const res = await fetch('/api/nodes/execute/stream', {
      method: 'POST',
      headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify(b),
    })
    if (res.status === 401) fail('POST', '/api/nodes/execute/stream', 401)
    if (!res.ok || !res.body) throw new Error(`POST /api/nodes/execute/stream → ${res.status}`)

    const reader = res.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''
    for (;;) {
      const { value, done } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      // SSE frames are separated by a blank line.
      let cut = buffer.indexOf('\n\n')
      while (cut >= 0) {
        const frame = buffer.slice(0, cut)
        buffer = buffer.slice(cut + 2)
        const line = frame.split('\n').find((l) => l.startsWith('data:'))
        if (line) {
          try {
            onEvent(JSON.parse(line.slice(5).trim()) as NodeStreamEvent)
          } catch {
            /* a malformed frame must not abort the stream */
          }
        }
        cut = buffer.indexOf('\n\n')
      }
    }
  },
}