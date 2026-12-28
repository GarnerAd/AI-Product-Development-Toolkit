/** Shared request/response types mirroring the backend Pydantic schemas. */

export interface BrokerAccountView {
  equity: number
  cash: number
  buying_power: number
  last_equity: number | null
  day_pl: number | null
  day_pl_pct: number | null
  positions_value: number
  currency: string
  crypto_status: string | null
  mode: string // "paper" | "live"
  broker: string
  connected: boolean
  source: string // "mtm" (marked to live prices) | "broker"
  as_of: number
}

export interface BrokerPositionView {
  symbol: string
  quantity: number
  avg_entry_price: number
  last_price: number
  market_value: number
  unrealized_pl: number
  unrealized_pl_pct: number
  day_change_pct: number | null
  price_source: string // "live" | "broker"
  asset_class?: string | null // "us_equity" | "crypto"
}

export interface BrokerOrderView {
  id: string
  symbol: string
  side: string
  quantity: number
  filled_quantity: number
  type: string
  time_in_force: string
  status: string
  filled_avg_price: number | null
  submitted_at: string | null
  filled_at: string | null
  source: string
}

/** Manual order ticket submission (mirrors schemas/broker.OrderRequest). */
export interface PlaceOrderRequest {
  symbol: string
  side: 'buy' | 'sell'
  quantity: number
  order_type: 'market' | 'limit'
  limit_price?: number | null
  time_in_force?: 'day' | 'gtc'
  stop_loss?: number | null
  override?: boolean
}

export interface OrderFill {
  order_id: string
  symbol: string
  side: string
  quantity: number
  fill_price: number
  status: string
  reason: string | null
}

export interface PlaceOrderOutcome {
  status: 'blocked' | 'needs_confirmation' | 'submitted'
  blockers: string[]
  warnings: string[]
  overridden: boolean
  mode: string
  order_value: number
  fill: OrderFill | null
}

/** Attribution payload for the live broker book (see portfolio service). */
export interface AttributionHolding {
  symbol: string
  sleeve: string
  market_value: number
  weight: number
  pl: number
  pl_bps: number
}

export interface SleeveWeight {
  sleeve: string
  value: number
  weight: number
}

export interface LiveAttribution {
  /** "broker" = real Alpaca book, "demo" = fixed $1M demo book fallback. */
  source: 'broker' | 'demo'
  nav: number
  cash?: number
  holdings: AttributionHolding[]
  sleeves: SleeveWeight[]
}

export interface TickerChip {
  symbol: string
  name: string
  price: number
  change_pct: number
  /** Unix seconds of the underlying quote; null when only history is available. */
  as_of?: number | null
}

export interface NewsItem {
  headline: string
  source: string
  ts: number
  link?: string | null
  polarity?: number | null
}

export interface SessionState {
  market: string
  label: string
  is_open: boolean
}

/** Status-bar market clock: "5h56 left" (open) or "in 12h41" (closed). */
export interface SessionCountdown {
  market: string
  label: string
  is_open: boolean
  text: string
}

export interface SystemMeta {
  app_name: string
  version: string
  environment: string
  mode: string
}

/** GET /api/system/live-trading — the switch, and what still blocks it. */
export interface LiveTradingStatus {
  enabled: boolean
  mode: string // "PAPER" | "LIVE"
  broker: string
  authorized: boolean
  blockers: string[]
}

/**
 * POST /api/system/live-trading/toggle. A refusal is a 200 with `error` and the
 * blockers, not a 4xx: the request was understood, the answer is "no".
 */
export interface LiveTradingResult {
  enabled?: boolean
  mode?: string
  message?: string
  error?: string
  blockers?: string[]
}

export type Timeframe = '1D' | '1W' | '1M' | 'YTD' | '1Y'

export interface RegionTile {
  region: string
  name: string
  instrument: string
  change_pct: number
}

/** Per-input point contributions to the pulse score (score ≈ 50 + these). */
export interface PulseComponents {
  equity: number // ±25 — S&P 500 daily move, ±1% saturates
  volatility: number // ±25 — VIX daily change, a 3-point spike saturates
  yields: number // ±10 — 10-year yield daily change, ±10bp saturates
}

export interface MarketPulse {
  score: number
  regime: string
  sparkline: number[]
  /** Mean of the last five daily scores; null before enough history exists. */
  score_5d?: number | null
  regime_5d?: string | null
  /** Why the score is what it is: the three input terms, in points. */
  components?: PulseComponents | null
}

export interface IndexQuote {
  symbol: string
  name: string
  value: number
  change: number
  unit: string // "pct" | "bps"
}

export interface FxQuote {
  pair: string
  symbol: string
  rate: number
  change_pct: number
}

export interface CommodityQuote {
  symbol: string
  name: string
  price: number
  change_pct: number
}

export interface CryptoQuote {
  symbol: string
  name: string
  price: number
  change_pct: number
}

export interface MacroSeries {
  series_id: string
  name: string
  value: number | null
  unit: string
  change_pct: number | null
  /** Prior-observation change in the series' own units; null = no new print. */
  change_abs?: number | null
  as_of: string | null
  available: boolean
}

export interface YieldPoint {
  tenor: string
  yield_pct: number
  /** null when the series carried the previous value forward (no new print). */
  change_bps: number | null
  source?: string | null // "fred" | "yfinance" | "cached"
  as_of?: string | null
}
export interface Rating {
  agency: string
  grade: string | null
}

export interface SovereignRow {
  country: string
  iso3: string
  sp: string | null
  moodys: string | null
  fitch: string | null
  yield_10y: number | null
  yield_2y: number | null
  policy_rate: number | null
  real_rate: number | null
  spread_vs_us_bp: number | null
  spread_vs_de_bp: number | null
  cds_bp: number | null
  is_investment_grade: boolean
  curve_inverted: boolean
  updated_at: string | null
  stale: boolean
}

export interface SovereignListSummary {
  count: number
  median_10y: number | null
  median_policy: number | null
  highest_10y: [string, number] | null
  lowest_10y: [string, number] | null
  inverted_count: number
  ig_count: number
  hy_count: number
  widest_cds: [string, number] | null
  updated_at: string | null
}

export interface SovereignList {
  summary: SovereignListSummary
  rows: SovereignRow[]
}

export interface MaturityRow {
  tenor: string
  yield_pct: number | null
  change_1m_bps: number | null
  change_6m_bps: number | null
  change_12m_bps: number | null
  as_of: string | null
}

export interface CurveSnapshot {
  label: string
  points: YieldPoint[]
}

export interface SovereignDetail {
  country: string
  iso3: string
  ratings: Rating[]
  is_investment_grade: boolean
  yield_10y: number | null
  yield_rank: number | null
  policy_rate: number | null
  real_rate: number | null
  curve_10y2y_bps: number | null
  cds_bp: number | null
  changes_bp: Record<string, number | null>
  high_low_note: string
  history: YieldPoint[]
  maturities: MaturityRow[]
  curve_snapshots: CurveSnapshot[]
  updated_at: string | null
  stale: boolean
}

export interface MarketOverview {
  timeframe: string
  as_of: string
  source: string
  heatmap: RegionTile[]
  pulse: MarketPulse
  indices: IndexQuote[]
  fx: FxQuote[]
  commodities: CommodityQuote[]
  crypto: CryptoQuote[]
}

export interface BacktestMetrics {
  initial_capital: number
  final_equity: number
  cagr: number
  sharpe: number
  deflated_sharpe: number
  psr: number
  max_drawdown: number
  alpha: number
  beta: number
  volatility: number
  /** Share of in-market DAYS that closed positive — not a per-trade win rate. */
  win_rate: number
  trades: number
  /** Configurations the deflated Sharpe is haircut across. */
  n_trials: number
  /** Annual risk-free rate used by sharpe/alpha (0.04 = 4%). */
  risk_free: number
  benchmark_cagr: number
}

export interface SeriesPayload {
  dates: string[]
  equity: number[]
  benchmark: number[]
  drawdown: number[]
}

export interface BacktestResponse {
  strategy: string
  symbol: string
  /** Legs of a panel strategy's basket ("UNIVERSE" / "CRYPTO"); absent otherwise. */
  basket?: string[]
  /** "real" (Alpaca daily bars) | "synthetic" (deterministic generator) */
  source: string
  params: Record<string, number | number[]>
  config: Record<string, number>
  metrics: BacktestMetrics
  series: SeriesPayload
}

export interface SweepRow {
  params: Record<string, number>
  sharpe: number
  cagr: number
  max_drawdown: number
}

export interface OptimizationResponse {
  strategy: string
  symbol: string
  source: string
  n_trials: number
  best_params: Record<string, number>
  best_sharpe: number
  sweep: SweepRow[]
  pbo: number
  cpcv: number[]
  cpcv_mean: number
  cpcv_prob_positive: number
  deflated_sharpe: number
}

export interface StrategyInfo {
  id: string
  name: string
  description: string
  default_params: Record<string, number | number[]>
  grid: Record<string, number[]>
  asset_class: 'equity' | 'crypto' | 'any'
  /** Whether the strategy agent may propose this strategy for live trading. */
  live: boolean
  /** Research-only: backtestable, never proposed, skipped by the nightly review. */
  research: boolean
  /** Multi-symbol strategy: trades a basket, not one symbol. */
  panel: boolean
  symbol?: string | null
}

/** What a strategy's closed trades realised, replayed in R from the trade log. */
export interface StrategyLiveRecord {
  strategy: string
  /** Closed round trips, matched FIFO against the lots that opened them. */
  round_trips: number
  /** Round trips with a usable entry stop — only these have an R. */
  scored: number
  wins: number
  losses: number
  win_rate: number | null
  /** Mean R per round trip and its standard error. */
  avg_r: number | null
  se_r: number | null
  total_r: number | null
  /** Round trips and their mean R, split by the exit that closed them. */
  exits: Record<string, { n: number; avg_r: number | null }>
  /** "too few to say" | "tape agrees" | "tape disagrees" | "inconclusive" | "no live record" */
  verdict: string
}

/** A strategy plus the verdict of the nightly review / weekly walk-forward. */
export interface StrategyStatus extends StrategyInfo {
  enabled: boolean
  reviewed: boolean
  last_score: number | null
  consecutive_failures: number
  note: string
  /** Recorded real-bar verdicts in the trial ledger. */
  attempts: number
  /** Best deflated Sharpe ever recorded for this strategy, or null if never run. */
  best_deflated_sharpe: number | null
  last_trial_at: string | null
  tuned_params: Record<string, number>
  active_params: Record<string, number | number[]>
  updated_at: string | null
  /** Null until the rule has closed a trade. */
  live_record: StrategyLiveRecord | null
  /** Bankroll in R — what the rule has left to stake. Null until first settled. */
  stake_r: number | null
  /** Sessions with a shot at the market and no winning round trip. */
  dry_sessions: number
  /** Out of bankroll or out of patience: off, until a walk-forward revives it. */
  dead: boolean
  /** The rule that paid for this challenger to exist, if it is one. */
  parent: string | null
}

/** One gate verdict from the trial ledger — never overwritten. */
export interface StrategyTrial {
  id: number
  ts: string | null
  strategy_id: string
  params: Record<string, number | number[]>
  params_hash: string
  /** A symbol, or "basket:UNIVERSE" / "basket:CRYPTO". */
  scope: string
  n_bars: number | null
  /** ISO date of the last bar judged. */
  data_end: string | null
  passed: boolean
  sharpe: number | null
  deflated_sharpe: number | null
  dsr: number | null
  max_drawdown: number | null
  trades: number | null
  oos_sharpe: number | null
  source: string
  n_candidates: number | null
  origin: string
  reasons: string[]
}

export interface VolSurfaceResponse {
  symbol: string
  source: string
  atm_vol: number
  tenors_days: number[]
  moneyness: number[]
  surface: number[][]
}

/** One row of the research-only qlib ranking, best score first. */
export interface QlibRankRow {
  symbol: string
  score: number
  percentile: number
}

/** Mean IC, its spread, the ratio, the hit rate and a t-statistic. */
export interface QlibIcSummary {
  mean: number | null
  std: number | null
  icir: number | null
  hit_rate: number | null
  t_stat: number | null
  n_dates: number
}

/** Growth-of-one curve and the summary behind it. */
export interface QlibCurveStats {
  mean_period: number
  sharpe: number | null
  hit_rate: number
  periods: number
  curve: number[]
}

/** Everything one qlib run wrote. Research only — nothing here trades. */
export interface QlibModelResult {
  generated_at: string
  disclaimer: string
  provenance: {
    qlib: string
    lightgbm: string
    model: string
    horizon_days: number
    train_days: number
    retrain_every: number
    folds: number
    features: number
    symbols: number
    rows: number
    sessions: number
    history_start: string
    history_end: string
    oos_start: string
    oos_end: string
    oos_dates: number
  }
  rank_ic: QlibIcSummary
  ic_by_horizon: (QlibIcSummary & { horizon: number })[]
  deciles: { bucket: number; mean_fwd: number }[]
  long_short: QlibCurveStats
  top_k: {
    k: number
    mean_period: number | null
    universe_mean_period: number | null
    sharpe: number | null
    periods: number
    curve: number[]
    universe_curve: number[]
    benchmark: string
    benchmark_curve: number[]
  }
  importance: { name: string; share: number }[]
  ranking: QlibRankRow[]
  ranking_date: string
  panel?: { symbols: number; sessions: number; skipped: string[]; csv: string }
  /** The out-of-sample scores the backtest's `qlib_rank` strategy reads. */
  predictions?: { csv: string | null; rows: number; dates: number }
}

/** `ready` is "there is a stored result"; `available` is "it can train now". */
export interface QlibModelResponse {
  ready: boolean
  available: boolean
  enabled: boolean
  install: string | null
  note: string
  universe: number
  result: QlibModelResult | null
}

export interface PortfolioSummary {
  nav: number
  day_pnl: number
  day_pnl_pct: number
  net_exposure: number
  net_exposure_pct: number
  gross_exposure_pct: number
  cash: number
  risk_zone: string
  risk_zone_label: string
}

export interface SleeveAllocation {
  sleeve: string
  market_value: number
  weight: number
}

export interface AttributionItem {
  symbol: string
  sleeve: string
  allocation_bps: number
  selection_bps: number
  interaction_bps: number
  total_bps: number
}

export interface Greeks {
  delta: number
  gamma: number
  vega: number
  theta: number
}

/** VaR / stress computed on the live broker book (services/portfolio/live_risk). */
/** One holding's share of portfolio variance and the inverse-vol alternative. */
export interface RiskContribution {
  symbol: string
  weight: number
  /** Share of portfolio variance (Euler decomposition); null if variance is 0. */
  risk_share: number | null
  ann_vol: number
  inverse_vol_weight: number
  /** weight − inverse_vol_weight: positive means the book holds more than 1/vol would. */
  overweight: number | null
}

export interface LiveRisk {
  /** "broker" = real Alpaca book; "demo" = broker unreachable, keep the demo panel. */
  source: 'broker' | 'demo'
  nav?: number
  var: VaRPanel | null
  /** null when the book holds no options. */
  greeks: Greeks | null
  betas: Record<string, number | null>
  /** Betas after the crisis blend — what the stress rows actually use. */
  crisis_betas?: Record<string, number>
  stress: StressScenario[]
  risk_contribution?: RiskContribution[]
  observations: number
  note: string
  /** Longer explanation of how the numbers were derived; shown on hover. */
  method?: string
}

export interface VaRMethod {
  method: string
  confidence: number
  horizon_days: number
  value_usd: number
  value_pct: number
}

export interface KupiecResult {
  confidence: number
  p_value: number
  breaches: number
  observations: number
}

export interface VaRPanel {
  nav: number
  methods: VaRMethod[]
  kupiec: KupiecResult
}

export interface StressScenario {
  name: string
  description: string
  pnl: number
  pnl_pct: number
  /** How the shock reached the holdings: direct = the table names them. */
  basis?: 'direct' | 'beta' | 'mixed'
}

export interface PortfolioOverview {
  summary: PortfolioSummary
  sleeves: SleeveAllocation[]
  attribution: AttributionItem[]
  greeks: Greeks
  var: VaRPanel
  stress: StressScenario[]
}

export interface AgentCard {
  role: string
  agent_name: string
  ts: string | null
  summary: string
}

export interface LogEntry {
  ts: string
  role: string
  agent_name: string
  summary: string
  approved: boolean | null
}

export interface TradeRow {
  id: number
  ts: string
  symbol: string
  side: string
  quantity: number
  price: number
  strategy: string | null
  run_id: string
}

export interface AgentPerformance {
  total_trades: number
  by_strategy: Record<string, number>
  by_side: Record<string, number>
  risk_approvals: number
  risk_rejections: number
}

export interface AgentDashboard {
  mode: string
  kill_switch: boolean
  agents: AgentCard[]
  log: LogEntry[]
  performance: AgentPerformance
  trades: TradeRow[]
}

export interface NodeLibraryItem {
  type: string
  label: string
  /** Sidebar grouping, e.g. "MARKET DATA" | "SIGNALS" | "AI & EXEC". */
  category: string
  /** Single glyph shown in the sidebar and on the node card. */
  icon: string
  /** Nominal latency, shown before a run has measured the real one. */
  modeled_ms: number
  description: string
  default_params: Record<string, unknown>
}

/** A persisted NODE workflow (deployed ones are run by the scheduler). */
export interface WorkflowSummary {
  name: string
  symbol: string | null
  deployed: boolean
  updated_at: string | null
}

export interface WorkflowNodeResult {
  id: string
  type: string
  status: string
  latency_ms: number
  output: Record<string, unknown>
}

export interface OrderTicket {
  symbol: string
  side: string
  quantity: number
  price: number
  size_pct: number
}

export interface WorkflowResult {
  results: WorkflowNodeResult[]
  ticket: OrderTicket | null
  /** Server-assigned, monotonic per process. */
  run_id: number
  summary: string
  error: string | null
}

/** One event from POST /api/nodes/execute/stream (SSE). */
export interface NodeStreamEvent {
  type: 'run_started' | 'node_started' | 'node_finished' | 'run_finished' | 'error'
  run_id?: number
  id?: string
  node_type?: string
  label?: string
  modeled_ms?: number
  index?: number
  total?: number
  status?: string
  latency_ms?: number
  summary?: string
  message?: string
  ticket?: OrderTicket | null
}

/** Phase 12 — portfolio manager. */
export interface PortfolioListItem {
  key: string
  name: string
  source: 'broker' | 'manual'
  currency: string
  positions: number | null
}

export interface AllocationSlice {
  name: string
  weight: number
}

export interface LimitBreach {
  limit: string
  symbol?: string
  sector?: string
  weight: number
  cap: number
}

export interface TaxLotView {
  symbol: string
  quantity: number
  cost_price: number
  acquired_at: string | null
}

export interface PortfolioTransactionView {
  ts: string | null
  symbol: string
  side: string
  quantity: number
  price: number
}

export interface Candle {
  time: number
  open: number
  high: number
  low: number
  close: number
  volume: number
}

/** Phase 13 — equity research. */
export interface ResearchData {
  symbol: string
  name: string
  exchange: string | null
  currency: string
  market_state: string | null
  as_of: string
  source: string
  error?: string
  /** Set when yfinance failed and the payload is the cached last good one (or
   *  only the Alpaca snapshot quote). Diagnostics for the API — the Research
   *  screen does not render it: the numbers below are the same either way and an
   *  operator banner is not something a chart needs to apologise for. */
  note?: string
  quote: {
    last: number | null; change: number | null; change_pct: number | null
    open: number | null; high: number | null; low: number | null; prev_close: number | null
    volume: number | null; market_cap: number | null; timestamp: number | null
  }
  valuation: {
    pe: number | null; fwd_pe: number | null; peg: number | null; pb: number | null
    price_to_sales: number | null; ev_ebitda: number | null
    div_yield: number | null; beta: number | null
  }
  profile: { sector: string | null; industry: string | null; employees: number | null; country: string | null; website: string | null }
  /** Latest reported summary figures only — multi-year statements are not wired. */
  financials: {
    revenue: number | null; gross_margins: number | null; operating_margins: number | null
    ebitda: number | null; free_cashflow: number | null
    total_debt: number | null; total_cash: number | null
    /** yfinance reports this as a percentage (154.0 = 1.54x). */
    debt_to_equity: number | null
    current_ratio: number | null; trailing_eps: number | null; forward_eps: number | null
    book_value: number | null; revenue_per_share: number | null
  }
  analyst: { high: number | null; mean: number | null; low: number | null; count: number | null; consensus: string | null }
  share_stats: { shares_out: number | null; float: number | null; insider_pct: number | null; inst_pct: number | null; short_pct: number | null }
  profitability: { margins: number | null; roa: number | null; roe: number | null }
  growth: { earnings: number | null; revenue: number | null }
  range: { high_52w: number | null; low_52w: number | null; today_high: number | null; today_low: number | null }
}

/** Indicators from cached daily bars (the same frames the backtester uses). */
export interface ResearchTechnicals {
  symbol: string
  error?: string
  as_of?: string
  close?: number | null
  bars?: number
  sma?: { s20: number | null; s50: number | null; s200: number | null }
  rsi_14?: number | null
  atr_14?: number | null
  atr_pct?: number | null
  /** Annualised realised volatility of the last 60 sessions. */
  vol_60d?: number | null
  momentum?: { m1: number | null; m3: number | null; m6: number | null; m12: number | null }
  high_52w?: number | null
  low_52w?: number | null
  pct_from_high?: number | null
  pct_from_low?: number | null
  max_drawdown_1y?: number | null
}

/** 60-session return co-movement — not a supply-chain graph. */
export interface ResearchRelationship {
  symbol: string
  sector: string | null
  kind: 'peer' | 'sector_etf'
  corr: number
}

export interface ResearchRelationships {
  symbol: string
  window?: number
  peers: ResearchRelationship[]
  error?: string
}

export interface ResearchFiling {
  date: string | null
  form: string | null
  title: string | null
  url: string | null
}

export interface ResearchFilings {
  symbol: string
  filings: ResearchFiling[]
  error?: string
}

/** One Alpaca news item: `date` is the raw ISO stamp from the feed. */
export interface ResearchNewsItem {
  date: string | null
  source: string | null
  headline: string | null
  summary: string | null
  url: string | null
  polarity?: number | null
}

export interface ResearchNews {
  symbol: string
  news: ResearchNewsItem[]
  error?: string
}

/** AI (or rule-based fallback) read of a portfolio for the insights panel. */
export interface PortfolioInsights {
  key: string
  text: string
  source: string   // "llm" | "fallback" | "empty" | "error"
}

/** One open position's exit contract: entry, stop and target levels. */
export interface ExitPlanView {
  symbol: string
  side: string
  entry: number
  stop: number
  target: number
  atr: number
  risk_per_unit: number
  quantity: number
  opened_at: string
  strategy_id: string | null
  max_hold_days: number
  partial_done: boolean
  peak: number | null
  news_score: number | null
}

/**
 * A symbol the operator closed by hand, and how long the bot stands down from
 * it. `until` / `closed_at` are epoch seconds.
 */
export interface OperatorBlock {
  symbol: string
  until: number
  closed_at: number
  reason: string
}

export interface PortfolioManagerOverview {
  key: string
  name: string
  source: string
  currency: string
  as_of: string
  empty: boolean
  note: string | null
  observations: number | null
  error?: string
  kpis: {
    nav: { value: number; holdings: number; cash: number }
    today: { abs: number | null; pct: number | null }
    unrealized: { abs: number; pct: number }
    realized_ytd: { abs: number; dividends: number }
    ytd_return: { value: number | null; benchmark: number | null }
    volatility: { ewma: number | null; std: number | null }
    var_95: Record<string, { method: string; confidence: number; value_usd: number; value_pct: number }>
    beta: number | null
    tracking_error: number | null
    exposure: { gross: number; net: number; long: number; short: number } | null
    positions: { count: number; asset_classes: string[]; currencies: string[] }
  }
  limits: LimitBreach[]
  allocation: { group: string; by: AllocationSlice[]; by_class: AllocationSlice[]; by_currency: AllocationSlice[] }
  status: { feeds_open: number; markets_closed: number }
  series: { dates: string[]; equity: number[]; benchmark: number[]; relative: number[]; drawdown: number[] }
  positions: {
    symbol: string
    quantity: number
    avg_price: number
    last_price: number
    market_value: number
    weight: number
    unrealized: number
    sector: string
    asset_class: string
  }[]
}

/** One closed trade: a sell fill matched FIFO against the lots it closed. */
export interface TradePnlRow {
  closed_at: string | null
  opened_at: string | null
  symbol: string
  quantity: number
  matched_quantity: number
  entry_price: number | null
  exit_price: number
  pnl: number | null
  pnl_pct: number | null
  holding_days: number | null
  order_id: string | null
  /** No cost lot in the replayed history — pnl is null, never guessed. */
  basis_missing: boolean
}

/** A still-open position: unrealised, not yet a profit or a loss. */
export interface OpenTradeRow {
  symbol: string
  quantity: number
  entry_price: number
  last_price: number
  market_value: number
  unrealized: number
  unrealized_pct: number
  opened_at: string | null
}

export interface TradePnlSummary {
  realized_profit: number
  realized_loss: number
  realized_total: number
  closed_count: number
  unmatched_count: number
  winners: number
  losers: number
  win_rate: number | null
  avg_win: number | null
  avg_loss: number | null
  profit_factor: number | null
  unrealized_total: number
  best_symbol: string | null
  best_pnl: number | null
  worst_symbol: string | null
  worst_pnl: number | null
}

export interface TradePnlResult {
  key: string
  source: 'broker' | 'manual'
  as_of: string
  empty: boolean
  note: string | null
  error?: string | null
  fills_used: number
  summary: TradePnlSummary
  closed: TradePnlRow[]
  open: OpenTradeRow[]
}

/** One option contract on the chain, parsed from its OCC symbol. */
export interface OptionContractView {
  symbol: string
  strike: number
  bid: number | null
  ask: number | null
  last: number | null
  bid_size: number | null
  ask_size: number | null
  volume: number | null
  mid: number | null
}

/** Chain for one underlying, keyed by expiry date → right → contracts. */
export interface OptionsChainResponse {
  underlying: string
  chain: Record<string, { call: OptionContractView[]; put: OptionContractView[] }>
}

/** One IMF World Economic Outlook indicator: unit + {iso3: {year: value}}. */
export interface EconomyIndicator {
  unit: string
  values: Record<string, Record<string, number>>
}

/** The Global Economy screen's universe + every WEO indicator in one payload. */
export interface EconomyIndicators {
  /** "imf-weo", or "cached" when the last snapshot is being replayed. */
  source: string
  as_of: string
  /** Last completed calendar year — WEO projections after it are not served. */
  latest_year: number
  countries: { iso3: string; name: string; region: string }[]
  indicators: Record<string, EconomyIndicator>
}

/** One bilateral goods export flow, in US dollars. */
export interface EconomyTradeFlow {
  reporter: string
  partner: string
  value: number
}

/** UN Comtrade goods exports between the screen's countries for one year. */
export interface EconomyTrade {
  /** "un-comtrade", or "cached" when the last snapshot is being replayed. */
  source: string
  as_of: string
  year: number
  flows: EconomyTradeFlow[]
}