export type Market = "a_share" | "hong_kong" | "united_states" | "fund";
export interface ModelHealth {
  state: "unknown" | "healthy" | "degraded" | "paused" | "recovering";
  message: string | null; checked_at: string | null; retry_at: string | null;
  consecutive_failures: number;
}
export interface DecisionSettings {
  use_llm: boolean;
  etf_scope: "watchlist" | "market";
}
export interface AgentSettings extends DecisionSettings {
  factor_policy: "votes" | "groups";
  stock_scope: "market" | "watchlist" | "custom";
  stock_symbols: string[];
  stock_factor_weight: string; small_cap_penalty: string; stock_research_limit: number;
  position_enabled: boolean; workflow_weight: string; research_weight: string;
  entry_threshold: string; holding_days: number; validity_seconds: number; max_price_move: string;
  rounds: number; tokens: number; timeout_seconds: number; repeated_queries: number;
}
export interface StockSelectionAudit {
  coverage?: string;
  initial_rank: number;
  rank: number;
  sample_size: number;
  initial_score: string;
  factor_weight: string;
  bars_through: string | null;
  groups: Record<string, string>;
  size_percentile: string | null;
  size_penalty: string;
}
export interface EntryBudget {
  observed: number;
  expected: number;
  base: string;
  multiplier: string;
  target: string;
}
export interface AgentAudit {
  audit_id: string; symbol: string; kind: string; status: string; created_at: string; tokens: number;
  report: null | { score: string; recommendation: string; thesis_state: string; thesis: {text: string};
    support: Array<{text: string}>; opposition: Array<{text: string}>;
    risks: Array<{text: string; severity: string; source_quote: string}>; data_gaps: string[];
    dimensions: Record<string, {score: string; weight: string; text: string}> };
  trace: Array<{tool: string; status: string; started_at: string; evidence?: {source: string; retrieved_at: string; data: string}}>;
  rule_review: {action: string; selection?: StockSelectionAudit | null; entry_budget?: EntryBudget | null; blockers?: string[]; workflow_score?: string; research_score?: string; combined_score?: string};
}
export const fetchAgentSettings = (id: string) => request<{generation: number; settings: AgentSettings; model_health?: ModelHealth | null}>(`/api/v1/ai-simulation/accounts/${id}/agent-settings`);
export const saveAgentSettings = (id: string, settings: AgentSettings, generation: number) => request<{generation: number; settings: AgentSettings}>(`/api/v1/ai-simulation/accounts/${id}/agent-settings?expected_generation=${generation}`, {method: "PUT", body: JSON.stringify(settings)});
export const fetchAgentAudits = (id: string) => request<AgentAudit[]>(`/api/v1/ai-simulation/accounts/${id}/agent-audits`);
export interface LLMUsageGroup {
  feature: string; model: string; status: string; events: number; unknown_usage: number;
  input_tokens: number | null; output_tokens: number | null; total_tokens: number | null;
  cached_tokens: number | null; reasoning_tokens: number | null;
}
export interface LLMUsage { since: string; groups: LLMUsageGroup[] }
export const fetchLLMUsage = (period: "day" | "month") => request<LLMUsage>(`/api/v1/llm/usage?period=${period}`);
export type InstrumentType = "equity" | "etf" | "fund" | "option";

export interface Factor {
  identifier: string;
  name: string;
  theme: string;
  formula: string;
  columns_required: string[];
  warmup_bars: number;
  horizon_days: number;
  description: string;
  version: string;
}

export interface Quote {
  symbol: string;
  market: Market;
  currency: string;
  last_price: string;
  observed_at: string;
  source: string;
  open_price: string | null;
  high_price: string | null;
  low_price: string | null;
  previous_close: string | null;
  volume: string | null;
}

export interface InstrumentIdentity {
  symbol: string;
  market: Market;
  instrument_type: InstrumentType;
  display_name: string | null;
  source: string | null;
}

export interface MarketIndexSnapshot {
  symbol: string;
  name: string;
  last_price: string;
  price_change: string | null;
  change_percent: string | null;
}

export interface SectorRotationItem {
  symbol: string;
  name: string;
  last_price: string;
  change_percent: string;
}

export interface PostMarketBrief {
  observed_at: string;
  source: string;
  indices: MarketIndexSnapshot[];
  leading_sectors: SectorRotationItem[];
  lagging_sectors: SectorRotationItem[];
  coverage: string;
  disclaimer: string;
}

export interface ClosingPlanItem {
  watchlist_item_id: string;
  symbol: string;
  market: Market;
  instrument_type: InstrumentType;
  label: string;
  action: "observe" | "consider_entry" | "consider_add" | "take_profit_review" | "exit_review" | "data_pending";
  action_label: string;
  closing_window: boolean;
  window_label: string;
  next_session_plan: string;
  reasons: string[];
  observed_at: string | null;
  status: string;
}

export interface ClosingPlan {
  generated_at: string;
  items: ClosingPlanItem[];
  notices: string[];
}
export interface MarketQuestionCandidate {
  symbol: string;
  name: string;
  asset_type: string;
  exchange: string | null;
  currency: string | null;
  source: string;
}
export interface MarketQuestionAnswer {
  answer: string;
  generated_at: string;
  sources: string[];
  notices: string[];
  candidates: MarketQuestionCandidate[];
}

export type CandidateRanking = "composite" | "momentum" | "balanced_entry";

export interface MarketCandidate {
  symbol: string;
  name: string;
  market: Market;
  currency: string;
  last_price: string;
  change_percent: string | null;
  score: string;
  reasons: string[];
  observed_at: string;
  source: string;
}

export interface CandidateScreen {
  market: Market;
  ranking: CandidateRanking;
  candidates: MarketCandidate[];
  universe_size: number;
  refreshed_at: string;
  source: string;
  coverage: string;
  disclaimer: string;
}

export interface MarketScanRun {
  run_id: string;
  market: Market;
  source: string;
  status: "completed" | "failed";
  started_at: string;
  completed_at: string;
  universe_size: number;
  snapshot_count: number;
  error_message: string | null;
}

export interface NewsItem {
  title: string;
  content: string;
  publisher: string;
  published_at: string;
  url: string | null;
  sentiment: string;
  sentiment_score: string;
}

export interface ResearchReport {
  symbol: string;
  market: Market;
  fundamentals: Record<string, unknown> | null;
  capital_flow: Record<string, unknown> | null;
  news_sentiment: Record<string, unknown> | null;
  fund_research: Record<string, unknown> | null;
  factor_analysis: Record<string, unknown> | null;
  notices: string[];
}

export interface FundResearch { symbol: string; market: Market; fund: Record<string, unknown>; }

export type TechnicalTimeframe = "1d" | "1w" | "1m";
export type NumericValue = string | number | null;
export interface TechnicalBar { date: string; open: NumericValue; high: NumericValue; low: NumericValue; close: NumericValue; volume: NumericValue; }
export interface TechnicalStudy { symbol: string; market: Market; currency: string; timeframe: TechnicalTimeframe; source: string; bars: TechnicalBar[]; indicators: Record<string, NumericValue>; volume_profile: { point_of_control: NumericValue; value_area_low: NumericValue; value_area_high: NumericValue; value_area_percent: NumericValue; method: string; levels: Array<{ price: NumericValue; volume: NumericValue; percent: NumericValue }> }; assessment: { trend: string; momentum: string; volume_pressure: string; observations: string[]; limitations: string[] }; }

export interface StrategyInput {
  name: string;
  thesis: string;
  factor_ids: string[];
  markets: Market[];
  max_position_pct: string;
  risk_notes: string;
  status: "draft" | "active" | "archived";
}

export interface Strategy extends StrategyInput {
  strategy_id: string;
  version: number;
}

export interface DisciplineInput {
  name: string;
  symbol: string;
  market: Market;
  instrument_type: InstrumentType;
  buy_price: string;
  add_price: string | null;
  take_profit_price: string;
  exit_price: string;
  notes: string;
  status: "active" | "paused" | "archived";
}

export interface Discipline extends DisciplineInput {
  discipline_id: string;
  version: number;
}

export interface WatchlistInput { symbol: string; market: Market; instrument_type: InstrumentType; label: string; notes: string; }
export interface WatchlistItem extends WatchlistInput { item_id: string; display_name: string | null; }
export interface WatchlistAnalysisTag { category: string; label: string; tone: "positive" | "negative" | "neutral" | "info"; }
export interface WatchlistAnalysis {
  analysis_id: string;
  watchlist_item_id: string;
  symbol: string;
  market: Market;
  instrument_type: InstrumentType;
  observed_at: string;
  status: "completed" | "partial" | "failed";
  tags: WatchlistAnalysisTag[];
  ai_summary: string | null;
  notices: string[];
}
export interface IncomeStatementSummary { report_period: string; announced_on: string; currency: string; operating_income: string | null; operating_profit: string | null; net_profit: string | null; basic_eps: string | null; }
export interface BalanceSheetSummary { report_period: string; currency: string; total_assets: string | null; total_debt: string | null; total_equity: string | null; cash: string | null; accounts_receivable: string | null; debt_to_assets_percent: string | null; }
export interface CashFlowSummary { report_period: string; currency: string; operating_cash_flow: string | null; investing_cash_flow: string | null; financing_cash_flow: string | null; net_cash_change: string | null; }
export interface ValuationSummary { observed_at: string | null; price_to_earnings_ttm: string | null; price_to_earnings_mrq: string | null; price_to_book_mrq: string | null; price_to_sales_ttm: string | null; price_to_cash_flow_ttm: string | null; }
export interface TimeCatalyst { occurred_on: string; title: string; detail: string; kind: string; }
export interface WatchlistFinancialDetail { symbol: string; market: Market; instrument_type: InstrumentType; observed_at: string; source: string; income_statement: IncomeStatementSummary | null; balance_sheet: BalanceSheetSummary | null; cash_flow: CashFlowSummary | null; valuation: ValuationSummary | null; time_catalysts: TimeCatalyst[]; notices: string[]; }
export interface PaperPositionInput { symbol: string; market: Market; instrument_type: InstrumentType; quantity: string; average_cost: string; notes: string; }
export interface PaperPosition extends PaperPositionInput { position_id: string; display_name: string | null; cost_amount: string; }
export interface PaperPositionValuation extends PaperPosition { last_price: string; currency: string; observed_at: string; source: string; market_value: string; unrealized_pnl: string; unrealized_pnl_percent: string; daily_pnl: string | null; daily_pnl_percent: string | null; month_to_date_pnl: string | null; month_to_date_pnl_percent: string | null; month_reference_date: string | null; }
export interface PaperPortfolioCurrencySummary { currency: string; position_count: number; initial_principal: string; total_market_value: string; cumulative_pnl: string; cumulative_return_percent: string; daily_pnl: string | null; daily_return_percent: string | null; month_to_date_pnl: string | null; month_to_date_return_percent: string | null; daily_coverage_count: number; month_coverage_count: number; }
export interface PaperPortfolioOverview { observed_at: string; valued_position_count: number; total_position_count: number; currencies: PaperPortfolioCurrencySummary[]; valuations: PaperPositionValuation[]; notices: string[]; }
export interface AccountPerformance {
  portfolio_id: string;
  start: string;
  last_review: string | null;
  last_valuation: string | null;
  return_percent: number | null;
  entry_percent: number | null;
  max_drawdown_percent: number | null;
  evaluated: number;
  entries: number;
  valuations: number;
  missing_valuations: number;
}
export interface PerformancePair {
  lifetime: AccountPerformance[];
  common: AccountPerformance[];
}
export const compareSimulationAccounts = (first: string, second: string) =>
  request<PerformancePair>("/api/v1/ai-simulation/comparison?" + new URLSearchParams({first, second}));
export const renameSimulationAccount = (id: string, name: string) =>
  request<AiSimulationAccount>(`/api/v1/ai-simulation/accounts/${encodeURIComponent(id)}/name`, {
    method: "PATCH", body: JSON.stringify({account_name: name}),
  });
export const copySimulationAccount = (id: string, name: string, llm: boolean) =>
  request<AiSimulationAccount>(`/api/v1/ai-simulation/accounts/${encodeURIComponent(id)}/copy`, {
    method: "POST", body: JSON.stringify({account_name: name, use_llm: llm}),
  });
export interface AiSimulationAccount { account_name: string; use_llm: boolean; portfolio_id: string; account_type: "equity" | "etf"; market: Exclude<Market, "fund">; initial_capital: string; currency: string; }
export interface AiSimulationRunInput { portfolio_id?: string; account_type?: "equity" | "etf"; discipline_ids?: string[]; market: Exclude<Market, "fund">; initial_capital: string; max_positions: number; strategy_ids: string[]; }
export const fetchAiSimulationAccounts = () => request<AiSimulationAccount[]>("/api/v1/ai-simulation/accounts");
export const deleteAiSimulationAccount = (id: string) => request<void>(`/api/v1/ai-simulation/accounts/${encodeURIComponent(id)}`, { method: "DELETE" });
export const createAiSimulationAccount = (payload: AiSimulationRunInput & Partial<DecisionSettings> & {account_name?: string}) => request<AiSimulationAccount>("/api/v1/ai-simulation/accounts", { method: "POST", body: JSON.stringify(payload) });
export interface AiSimulationPosition { position_id: string; symbol: string; display_name: string | null; market: Market; instrument_type: InstrumentType; quantity: string; average_cost: string; cost_amount: string; candidate_score: string; factor_context: string[]; rationale: string[]; opened_at: string; highest_price: string; profit_take_stage: number; hard_stop_price: string; first_profit_target_price: string; trailing_stop_price: string | null; last_price: string | null; market_value: string | null; unrealized_pnl: string | null; unrealized_pnl_percent: string | null; daily_pnl: string | null; month_to_date_pnl: string | null; source: string | null; }
export interface AiSimulationDecision { mode?: "llm" | "quant" | null; stage?: string | null; symbol: string; display_name: string | null; score: string; decision: "buy" | "skip" | "already_held"; supportive_factor_count: number; adverse_factor_count: number; available_factor_ids: string[]; unavailable_factor_ids: string[]; blockers: string[]; research_notes?: string[]; }
export interface AiSimulationRun { run_id: string; portfolio_id: string; market: Market; trigger: "manual" | "scheduled"; status: "completed" | "failed"; started_at: string; completed_at: string; position_count: number; total_equity: string | null; decision_reports: AiSimulationDecision[]; notices: string[]; error_message: string | null; }
export interface AiSimulationOverview { cumulative_return_percent: string | null; portfolio_id: string; discipline_ids: string[]; market: Market; currency: string; initial_capital: string; cash_balance: string; invested_cost: string; market_value: string; total_equity: string; cumulative_pnl: string; daily_pnl: string | null; month_to_date_pnl: string | null; max_positions: number; strategy_ids: string[]; observed_at: string; positions: AiSimulationPosition[]; notices: string[]; decision_reports: AiSimulationDecision[]; }

export interface PositionExitPlan { stop_price: string; target_price: string; reviewed_at: string; action: string; basis: string[]; data_notes: string[]; version: string; }
export interface AiSimulationPosition { buy_price?: string | null; first_profit_sell_quantity?: string; exit_plan?: PositionExitPlan | null; }
export interface BestEntries {
  market: Market; refreshed_at: string; universe_size: number; coverage: string; account_basis: string;
  candidates: Array<{ symbol: string; name: string | null; price: string; score: string; observed_at: string; source: string; reasons: string[]; missing_factors: string[]; supportive: number; adverse: number; }>;
  excluded: Array<{ symbol: string; reasons: string[]; }>;
}
export const fetchBestEntries = (market: Market, signal?: AbortSignal, refresh = false) => request<BestEntries>(`/api/v1/market/best-entries?market=${market}&refresh=${refresh}`, { signal });

const apiBase = import.meta.env.VITE_API_BASE_URL ?? "";

export class ApiError extends Error {}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${apiBase}${path}`, {
    headers: { "Content-Type": "application/json", ...init?.headers },
    ...init
  });
  if (!response.ok) {
    const body = (await response.json().catch(() => ({}))) as { detail?: string };
    throw new ApiError(body.detail ?? `请求失败（${response.status}）`);
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export function checkBackend() {
  return request<{ status: string }>("/healthz", { signal: AbortSignal.timeout(6000) })
    .then(result => result.status === "ok").catch(() => false);
}

export const fetchFactors = () => request<Factor[]>("/api/v1/factors");
export const fetchQuote = (symbol: string, market: Market, instrumentType: InstrumentType = "equity") =>
  request<Quote>("/api/v1/market/quote", { method: "POST", body: JSON.stringify({ symbol, market, instrument_type: instrumentType }) });
export const resolveInstrument = (symbol: string, market: Market, instrumentType: InstrumentType = "equity") =>
  request<InstrumentIdentity>("/api/v1/instruments/resolve", { method: "POST", body: JSON.stringify({ symbol, market, instrument_type: instrumentType }) });
export const fetchPostMarketBrief = (refresh = false) =>
  request<PostMarketBrief>(`/api/v1/market/post-market-brief?refresh=${refresh}`);
export const askMarketQuestion = (question: string) =>
  request<MarketQuestionAnswer>("/api/v1/assistant/market-question", {
    method: "POST", body: JSON.stringify({ question })
  });
export const fetchCandidates = (market: Market, ranking: CandidateRanking, refresh = false) =>
  request<CandidateScreen>(`/api/v1/market/candidates?market=${market}&ranking=${ranking}&refresh=${refresh}`);
export const runMarketScan = (market: Market) =>
  request<MarketScanRun>(`/api/v1/market/scans/${market}`, { method: "POST" });
export const fetchLatestMarketScan = (market: Market) =>
  request<MarketScanRun>(`/api/v1/market/scans/${market}/latest`);
export const fetchNews = () => request<NewsItem[]>("/api/v1/news?source=eastmoney&source=sina");
export const fetchClosingPlan = () => request<ClosingPlan>("/api/v1/closing-plan");
export const refreshClosingPlan = () => request<ClosingPlan>("/api/v1/closing-plan/refresh", { method: "POST" });
export const fetchResearch = (symbol: string, market: Market, instrumentType: InstrumentType = "equity") =>
  request<ResearchReport>("/api/v1/research", {
    method: "POST",
    body: JSON.stringify({ symbol, market, instrument_type: instrumentType, news_sources: ["eastmoney", "sina"] })
  });
export const fetchFundResearch = (symbol: string, market: Market, instrumentType: InstrumentType) =>
  request<FundResearch>("/api/v1/funds/research", { method: "POST", body: JSON.stringify({ symbol, market, instrument_type: instrumentType }) });
export const fetchTechnicalStudy = (symbol: string, market: Market, timeframe: TechnicalTimeframe, instrumentType: InstrumentType = "equity", limit = 180) =>
  request<TechnicalStudy>("/api/v1/technical/study", { method: "POST", body: JSON.stringify({ symbol, market, instrument_type: instrumentType, timeframe, limit }) });
export const fetchStrategies = () => request<Strategy[]>("/api/v1/strategies");
export const createStrategy = (payload: StrategyInput) =>
  request<Strategy>("/api/v1/strategies", { method: "POST", body: JSON.stringify(payload) });
export const updateStrategy = (strategyId: string, payload: StrategyInput) =>
  request<Strategy>(`/api/v1/strategies/${strategyId}`, { method: "PUT", body: JSON.stringify(payload) });
export const fetchDisciplines = () => request<Discipline[]>("/api/v1/disciplines");
export const createDiscipline = (payload: DisciplineInput) =>
  request<Discipline>("/api/v1/disciplines", { method: "POST", body: JSON.stringify(payload) });
export const updateDiscipline = (disciplineId: string, payload: DisciplineInput) =>
  request<Discipline>(`/api/v1/disciplines/${disciplineId}`, { method: "PUT", body: JSON.stringify(payload) });
export const fetchWatchlist = () => request<WatchlistItem[]>("/api/v1/watchlist");
export const createWatchlistItem = (payload: WatchlistInput) => request<WatchlistItem>("/api/v1/watchlist", { method: "POST", body: JSON.stringify(payload) });
export const deleteWatchlistItem = (itemId: string) => request<void>(`/api/v1/watchlist/${itemId}`, { method: "DELETE" });
export const fetchWatchlistAnalyses = () => request<WatchlistAnalysis[]>("/api/v1/watchlist/analyses");
export const fetchWatchlistAnalysis = (itemId: string) => request<WatchlistAnalysis>(`/api/v1/watchlist/${itemId}/analysis`);
export const refreshWatchlistAnalysis = (itemId: string) => request<WatchlistAnalysis>(`/api/v1/watchlist/${itemId}/analysis/refresh`, { method: "POST" });
export const fetchWatchlistDeepDive = (itemId: string) => request<WatchlistFinancialDetail>(`/api/v1/watchlist/${itemId}/deep-dive`);
export const fetchPaperPositions = () => request<PaperPosition[]>("/api/v1/paper-positions");
export const createPaperPosition = (payload: PaperPositionInput) => request<PaperPosition>("/api/v1/paper-positions", { method: "POST", body: JSON.stringify(payload) });
export const deletePaperPosition = (positionId: string) => request<void>(`/api/v1/paper-positions/${positionId}`, { method: "DELETE" });
export const fetchPaperValuations = () => request<PaperPositionValuation[]>("/api/v1/paper-positions/valuations");
export const fetchPaperPortfolioOverview = (closeOnly = false) => request<PaperPortfolioOverview>(`/api/v1/paper-positions/overview?close_only=${closeOnly}`);
export const fetchAiSimulationOverview = (market: Exclude<Market, "fund">, closeOnly = false, accountId?: string) => request<AiSimulationOverview>(`/api/v1/ai-simulation/overview?market=${market}&close_only=${closeOnly}${accountId ? `&portfolio_id=${accountId}` : ""}`);
export const fetchAiSimulationRuns = (market: Exclude<Market, "fund">, accountId?: string) => request<AiSimulationRun[]>(`/api/v1/ai-simulation/runs?market=${market}&limit=14${accountId ? `&portfolio_id=${accountId}` : ""}`);
export const runAiSimulation = (payload: AiSimulationRunInput) => request<AiSimulationOverview>("/api/v1/ai-simulation/run", { method: "POST", body: JSON.stringify(payload) });
export const updateAiSimulationSettings = (payload: AiSimulationRunInput) => request<AiSimulationOverview>("/api/v1/ai-simulation/settings", { method: "PUT", body: JSON.stringify(payload) });
