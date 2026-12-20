export type BlockCategory = "source" | "indicator" | "agent" | "logic" | "safety" | "action";

export interface BlockPort {
  name: string;
  label: string;
  data_type: "number" | "boolean" | "object";
}

export interface BlockSpec {
  type: string;
  category: BlockCategory;
  label: string;
  description: string;
  config_schema: {
    type: "object";
    properties: Record<string, { type: string; enum?: string[]; default?: unknown }>;
    required?: string[];
  };
  inputs: BlockPort[];
  outputs: BlockPort[];
  poll_interval_seconds: number | null;
}

export interface GraphNodeData {
  id: string;
  type: string;
  config: Record<string, unknown>;
  // Canvas layout only - the backend stores and round-trips it but never reads it.
  position?: { x: number; y: number };
}

export interface GraphEdgeData {
  source: string;
  sourceHandle: string;
  target: string;
  targetHandle: string;
}

export interface StrategyGraph {
  nodes: GraphNodeData[];
  edges: GraphEdgeData[];
}

export interface Strategy {
  id: number;
  name: string;
  description: string | null;
  graph?: StrategyGraph;
  created_at: string;
  updated_at: string;
}

export interface EquityPoint {
  timestamp: string;
  equity: number;
}

export interface BacktestTrade {
  id: number;
  timestamp: string;
  symbol: string;
  side: "buy" | "sell";
  exchange: string;
  price: number;
  quantity: number;
  fee: number;
  pnl: number | null;
}

export interface AgentToolCall {
  name: string;
  arguments: Record<string, unknown>;
  ok: boolean;
  result: Record<string, unknown>;
}

export interface AgentDecisionTrace {
  id: number;
  run_id?: number | null;
  session_id?: number | null;
  timestamp: string;
  node_id: string;
  agent_role: string;
  provider: string;
  model: string;
  tool_calls: AgentToolCall[];
  decision: {
    action: "buy" | "sell" | "hold";
    exchange?: string;
    symbol?: string;
    quantity?: number;
    confidence?: number;
    rationale?: string;
  };
  guard_status: "none" | "approved" | "vetoed";
  veto_reason: string | null;
  invalid_action: boolean;
  latency_ms: number;
  langsmith_run_id?: string | null;
  langsmith_url?: string | null;
}

export interface AgentBehaviorSummary {
  total_decisions: number;
  decision_counts: { buy: number; sell: number; hold: number };
  total_tool_calls: number;
  tool_grounding_rate_pct?: number;
  first_pass_schema_rate_pct?: number;
  invalid_action_count: number;
  invalid_action_rate_pct: number;
  avg_decision_latency_ms: number;
  avg_confidence: number;
  total_tokens?: number;
  avg_tokens_per_decision?: number;
  proposed_trades: number;
  approved_trades: number;
  vetoed_trades: number;
  veto_rate_pct: number;
  veto_reasons: Record<string, number>;
  counterfactual_vetoes_evaluated?: number;
  beneficial_vetoes?: number;
  veto_precision_pct?: number;
  halted_by_guard: string | null;
}

export interface BacktestSummary {
  starting_capital: number;
  ending_equity: number;
  total_return_pct: number;
  max_drawdown_pct: number;
  win_rate_pct: number;
  trade_count: number;
  total_fees: number;
  fee_drag_pct?: number;
  sharpe_ratio: number;
  sortino_ratio?: number;
  calmar_ratio?: number;
  profit_factor?: number | null;
  expectancy?: number;
  payoff_ratio?: number | null;
  var_95_pct?: number;
  cvar_95_pct?: number;
  buy_and_hold_return_pct?: number;
  excess_return_pct?: number;
  agent_behavior?: AgentBehaviorSummary;
}

export interface BacktestRun {
  id: number;
  strategy_id: number;
  start_date: string;
  end_date: string;
  starting_capital: number;
  status: "pending" | "running" | "done" | "failed";
  error: string | null;
  summary: BacktestSummary | null;
  created_at: string;
  finished_at: string | null;
  trades?: BacktestTrade[];
  equity_curve?: EquityPoint[];
  traces?: AgentDecisionTrace[];
  /** Demo-mode only - the real API serves this from GET /backtests/:id/candles instead. */
  candles?: Record<string, CandleBar[]>;
}

export interface CandleBar {
  timestamp: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
}

export interface LeaderboardBacktestSummary {
  id: number;
  total_return_pct: number;
  sharpe_ratio: number;
  max_drawdown_pct: number;
  win_rate_pct: number;
  trade_count: number;
}

export interface LeaderboardLiveSummary {
  session_id: number;
  equity: number;
  pnl: number;
  pnl_pct: number;
}

export interface LeaderboardRow {
  strategy_id: number;
  strategy_name: string;
  backtests_run: number;
  best_backtest: LeaderboardBacktestSummary;
  live: LeaderboardLiveSummary | null;
}

export interface PaperTrade {
  id: number;
  timestamp: string;
  symbol: string;
  side: "buy" | "sell";
  exchange: string;
  price: number;
  quantity: number;
  fee: number;
  is_testnet_order: boolean;
  order_id: string | null;
  pnl: number | null;
}

export interface ActivityLogEntry {
  timestamp: string;
  level: "info" | "warn" | "error" | "trade";
  message: string;
}

export interface ReadinessCheck {
  name: string;
  label: string;
  passed: boolean;
  detail: string;
}

export interface ReadinessReport {
  strategy_id: number;
  ready: boolean;
  checks: ReadinessCheck[];
}

export interface PaperSession {
  id: number;
  strategy_id: number;
  starting_capital: number;
  status: "running" | "stopped" | "error" | "halted_by_guard";
  error: string | null;
  created_at: string;
  stopped_at: string | null;
  trades?: PaperTrade[];
  equity_curve?: EquityPoint[];
  activity_log?: ActivityLogEntry[];
  traces?: AgentDecisionTrace[];
}
