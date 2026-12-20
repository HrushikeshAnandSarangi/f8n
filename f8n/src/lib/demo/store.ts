import type {
  ActivityLogEntry,
  AgentBehaviorSummary,
  AgentDecisionTrace,
  BacktestRun,
  BacktestTrade,
  CandleBar,
  EquityPoint,
  LeaderboardRow,
  PaperSession,
  PaperTrade,
  ReadinessReport,
  Strategy,
  StrategyGraph,
} from "@/types/agent";
import { fakeSocket } from "./fake-socket";

const STORAGE_KEY = "f8n_demo_store";
const PAPER_TICK_MS = 3000;
const BACKTEST_POINTS = 60;

interface DemoData {
  nextId: number;
  strategies: Strategy[];
  backtests: BacktestRun[];
  paperSessions: PaperSession[];
}

let data: DemoData | null = null;
const paperTimers = new Map<number, ReturnType<typeof setInterval>>();
const paperRuntime = new Map<number, { cash: number; position: number; avgCost: number; price: number }>();

function nextId(): number {
  const store = ensureLoaded();
  store.nextId += 1;
  persist();
  return store.nextId;
}

function now(): string {
  return new Date().toISOString();
}

function persist() {
  if (typeof window === "undefined" || !data) return;
  window.localStorage.setItem(STORAGE_KEY, JSON.stringify(data));
}

function ensureLoaded(): DemoData {
  if (data) return data;

  if (typeof window !== "undefined") {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (raw) {
      try {
        data = JSON.parse(raw) as DemoData;
      } catch {
        data = null;
      }
    }
  }

  if (!data) {
    data = seedData();
    persist();
  }

  // A page reload doesn't survive setInterval state - restart tickers for any
  // session that was left "running" so the demo keeps feeling alive.
  for (const session of data.paperSessions) {
    if (session.status === "running" && !paperTimers.has(session.id)) {
      startPaperTicker(session.id);
    }
  }

  return data;
}

// ---------------------------------------------------------------------------
// Seed data - so switching demo mode on shows a fully populated app immediately,
// not an empty shell the user has to build up from scratch.
// ---------------------------------------------------------------------------

function arbitrageGraph(): StrategyGraph {
  return {
    nodes: [
      { id: "n1", type: "source.exchange_ticker", config: { exchange: "binance", symbol: "BTC/USDT" }, position: { x: 60, y: 60 } },
      { id: "n2", type: "source.exchange_ticker", config: { exchange: "kraken", symbol: "BTC/USDT" }, position: { x: 60, y: 240 } },
      { id: "n3", type: "indicator.spread_pct", config: {}, position: { x: 340, y: 150 } },
      { id: "n4", type: "logic.threshold", config: { operator: ">=", threshold: 0.5 }, position: { x: 600, y: 150 } },
      { id: "n5", type: "action.paper_buy", config: { exchange: "binance", symbol: "BTC/USDT", quantity: 0.01, fee_pct: 0.001 }, position: { x: 860, y: 150 } },
    ],
    edges: [
      { source: "n1", sourceHandle: "price", target: "n3", targetHandle: "price_a" },
      { source: "n2", sourceHandle: "price", target: "n3", targetHandle: "price_b" },
      { source: "n3", sourceHandle: "spread_pct", target: "n4", targetHandle: "value" },
      { source: "n4", sourceHandle: "triggered", target: "n5", targetHandle: "trigger" },
    ],
  };
}

function sentimentGraph(): StrategyGraph {
  return {
    nodes: [
      { id: "n1", type: "source.sentiment", config: { ticker: "BTC-USD", use_reddit: true, use_rss_news: true, use_cryptopanic: false, use_yahoo_finance: false }, position: { x: 60, y: 120 } },
      { id: "n2", type: "indicator.sentiment_score", config: {}, position: { x: 380, y: 120 } },
      { id: "n3", type: "logic.threshold", config: { operator: ">=", threshold: 20 }, position: { x: 640, y: 120 } },
      { id: "n4", type: "action.paper_buy", config: { exchange: "binance", symbol: "BTC/USDT", quantity: 0.01, fee_pct: 0.001 }, position: { x: 900, y: 120 } },
    ],
    edges: [
      { source: "n1", sourceHandle: "reddit", target: "n2", targetHandle: "sentiment" },
      { source: "n2", sourceHandle: "score", target: "n3", targetHandle: "value" },
      { source: "n3", sourceHandle: "triggered", target: "n4", targetHandle: "trigger" },
    ],
  };
}

function multiAgentGraph(): StrategyGraph {
  return {
    nodes: [
      {
        id: "mkt",
        type: "agent.market_analyst",
        config: { provider: "openrouter", model: "openai/gpt-4o-mini", exchange: "binance", compare_exchange: "kraken", symbol: "BTC/USDT", quantity: 0.01, spread_threshold: 0.4, decision_cadence_seconds: 60 },
        position: { x: 60, y: 60 },
      },
      {
        id: "sent",
        type: "agent.sentiment_analyst",
        config: { provider: "openrouter", model: "openai/gpt-4o-mini", ticker: "BTC-USD", exchange: "binance", symbol: "BTC/USDT", quantity: 0.01, sentiment_threshold: 15, decision_cadence_seconds: 300 },
        position: { x: 60, y: 260 },
      },
      {
        id: "coord",
        type: "agent.coordinator",
        config: { provider: "openrouter", model: "anthropic/claude-3.5-sonnet", exchange: "binance", symbol: "BTC/USDT", quantity: 0.01, decision_cadence_seconds: 60, require_tool_verification: true },
        position: { x: 380, y: 150 },
      },
      {
        id: "guard",
        type: "safety.risk_guard",
        config: { min_confidence: 0.6, cooldown_seconds: 60, max_position_qty: 0.1, max_order_notional_pct: 0.25, max_drawdown_pct: 10.0 },
        position: { x: 700, y: 150 },
      },
      {
        id: "buy",
        type: "action.paper_buy",
        config: { exchange: "binance", symbol: "BTC/USDT", quantity: 0.01, fee_pct: 0.001 },
        position: { x: 1000, y: 90 },
      },
      {
        id: "sell",
        type: "action.paper_sell",
        config: { exchange: "binance", symbol: "BTC/USDT", quantity: 0.01, fee_pct: 0.001 },
        position: { x: 1000, y: 230 },
      },
    ],
    edges: [
      { source: "mkt", sourceHandle: "thesis", target: "coord", targetHandle: "thesis_a" },
      { source: "sent", sourceHandle: "thesis", target: "coord", targetHandle: "thesis_b" },
      { source: "coord", sourceHandle: "signal", target: "guard", targetHandle: "signal" },
      { source: "guard", sourceHandle: "buy_trigger", target: "buy", targetHandle: "trigger" },
      { source: "guard", sourceHandle: "sell_trigger", target: "sell", targetHandle: "trigger" },
    ],
  };
}

function seedData(): DemoData {
  const store: DemoData = { nextId: 0, strategies: [], backtests: [], paperSessions: [] };
  data = store;

  const multiAgent = createStrategy({
    name: "Demo: Autonomous Multi-Agent Desk (Guarded)",
    description: "Market + Sentiment analysts call tools, Coordinator reconciles theses, and Risk Guard enforces safety limits.",
    graph: multiAgentGraph(),
  });

  const arbStrategy = createStrategy({
    name: "Demo: BTC Binance <-> Kraken Arbitrage",
    description: "Buys on Binance whenever it trades at least 0.5% below Kraken.",
    graph: arbitrageGraph(),
  });

  createStrategy({
    name: "Demo: BTC Sentiment Agent",
    description: "Buys when combined Reddit + RSS sentiment turns strongly positive.",
    graph: sentimentGraph(),
  });

  const finishedRun = createBacktest({
    strategy_id: multiAgent.id,
    start_date: new Date(Date.now() - 7 * 24 * 60 * 60 * 1000).toISOString(),
    end_date: now(),
    starting_capital: 10000,
  });
  completeBacktest(finishedRun.id);

  const arbRun = createBacktest({
    strategy_id: arbStrategy.id,
    start_date: new Date(Date.now() - 7 * 24 * 60 * 60 * 1000).toISOString(),
    end_date: now(),
    starting_capital: 10000,
  });
  completeBacktest(arbRun.id);

  const session = createPaperSession({ strategy_id: multiAgent.id, starting_capital: 10000 });
  seedSessionHistory(session.id);

  return store;
}

// ---------------------------------------------------------------------------
// Strategies
// ---------------------------------------------------------------------------

export function listStrategies(): Strategy[] {
  return [...ensureLoaded().strategies].sort((a, b) => b.updated_at.localeCompare(a.updated_at));
}

export function getStrategy(id: number): Strategy | undefined {
  return ensureLoaded().strategies.find((s) => s.id === id);
}

export function createStrategy(input: { name?: string; description?: string | null; graph?: StrategyGraph }): Strategy {
  const store = ensureLoaded();
  const timestamp = now();
  const strategy: Strategy = {
    id: nextId(),
    name: input.name || "Untitled Agent",
    description: input.description ?? null,
    graph: input.graph || { nodes: [], edges: [] },
    created_at: timestamp,
    updated_at: timestamp,
  };
  store.strategies.push(strategy);
  persist();
  return strategy;
}

export function updateStrategy(id: number, input: { name?: string; description?: string | null; graph?: StrategyGraph }): Strategy | undefined {
  const strategy = getStrategy(id);
  if (!strategy) return undefined;
  if (input.name !== undefined) strategy.name = input.name;
  if (input.description !== undefined) strategy.description = input.description;
  if (input.graph !== undefined) strategy.graph = input.graph;
  strategy.updated_at = now();
  persist();
  return strategy;
}

export function deleteStrategy(id: number): boolean {
  const store = ensureLoaded();
  const index = store.strategies.findIndex((s) => s.id === id);
  if (index === -1) return false;
  store.strategies.splice(index, 1);
  persist();
  return true;
}

// ---------------------------------------------------------------------------
// Backtests
// ---------------------------------------------------------------------------

export function listBacktests(): BacktestRun[] {
  return [...ensureLoaded().backtests].sort((a, b) => b.created_at.localeCompare(a.created_at));
}

export function getBacktest(id: number): BacktestRun | undefined {
  return ensureLoaded().backtests.find((b) => b.id === id);
}

export function createBacktest(input: { strategy_id: number; start_date: string; end_date: string; starting_capital?: number }): BacktestRun {
  const store = ensureLoaded();
  const run: BacktestRun = {
    id: nextId(),
    strategy_id: input.strategy_id,
    start_date: input.start_date,
    end_date: input.end_date,
    starting_capital: input.starting_capital ?? 10000,
    status: "pending",
    error: null,
    summary: null,
    created_at: now(),
    finished_at: null,
  };
  store.backtests.push(run);
  persist();

  setTimeout(() => {
    run.status = "running";
    persist();
    setTimeout(() => completeBacktest(run.id), 1800);
  }, 600);

  return run;
}

function completeBacktest(id: number) {
  const run = getBacktest(id);
  if (!run) return;

  const { equityCurve, trades, traces } = generateSyntheticSeries(run.start_date, run.end_date, run.starting_capital);
  run.equity_curve = equityCurve;
  run.trades = trades;
  run.traces = traces;
  run.summary = summarize(run.starting_capital, equityCurve, trades, traces);
  run.candles = generateSyntheticCandles(run.start_date, run.end_date, run.strategy_id);
  run.status = "done";
  run.finished_at = now();
  persist();
}

export function getBacktestCandles(id: number): Record<string, CandleBar[]> | undefined {
  return getBacktest(id)?.candles;
}

/** Mirrors `exchange_symbol_pairs()` in f8n-Backend/app/backtest/runner.py - one
 * OHLC series per exchange price source block in the strategy's graph, keyed the
 * same way the real /backtests/:id/candles endpoint keys them. */
function generateSyntheticCandles(startIso: string, endIso: string, strategyId: number): Record<string, CandleBar[]> {
  const strategy = getStrategy(strategyId);
  const pairs = new Set<string>();
  for (const node of strategy?.graph?.nodes ?? []) {
    if (node.type === "source.exchange_ticker" || node.type.startsWith("agent.")) {
      const exchange = node.config?.exchange as string | undefined;
      const compareExchange = node.config?.compare_exchange as string | undefined;
      const symbol = node.config?.symbol as string | undefined;
      if (exchange && symbol) pairs.add(`${exchange}:${symbol}`);
      if (compareExchange && symbol) pairs.add(`${compareExchange}:${symbol}`);
    }
  }

  const start = new Date(startIso).getTime();
  const end = new Date(endIso).getTime();
  const span = Math.max(end - start, 60_000);
  const stepMs = span / BACKTEST_POINTS;

  const result: Record<string, CandleBar[]> = {};
  for (const pair of pairs) {
    let price = 62000 + Math.random() * 8000;
    const bars: CandleBar[] = [];
    for (let i = 0; i <= BACKTEST_POINTS; i++) {
      const open = price;
      price = Math.max(1000, price * (1 + (Math.random() - 0.47) * 0.01));
      const close = price;
      const high = Math.max(open, close) * (1 + Math.random() * 0.003);
      const low = Math.min(open, close) * (1 - Math.random() * 0.003);
      bars.push({
        timestamp: new Date(start + i * stepMs).toISOString(),
        open: Number(open.toFixed(2)),
        high: Number(high.toFixed(2)),
        low: Number(low.toFixed(2)),
        close: Number(close.toFixed(2)),
        volume: Number((Math.random() * 5).toFixed(4)),
      });
    }
    result[pair] = bars;
  }
  return result;
}

function generateSyntheticSeries(startIso: string, endIso: string, startingCapital: number) {
  const start = new Date(startIso).getTime();
  const end = new Date(endIso).getTime();
  const span = Math.max(end - start, 60_000);
  const stepMs = span / BACKTEST_POINTS;

  const equityCurve: EquityPoint[] = [];
  const trades: BacktestTrade[] = [];
  const traces: AgentDecisionTrace[] = [];
  let equity = startingCapital;
  let price = 62000 + Math.random() * 8000;

  for (let i = 0; i <= BACKTEST_POINTS; i++) {
    const timestamp = new Date(start + i * stepMs).toISOString();
    price = Math.max(1000, price * (1 + (Math.random() - 0.47) * 0.01));

    if (i > 0 && Math.random() < 0.35) {
      const side: "buy" | "sell" = Math.random() < 0.65 ? "buy" : "sell";
      const vetoed = Math.random() < 0.25;
      const confidence = vetoed ? Number((0.42 + Math.random() * 0.15).toFixed(2)) : Number((0.68 + Math.random() * 0.26).toFixed(2));
      const quantity = Number((0.005 + Math.random() * 0.02).toFixed(4));

      traces.push({
        id: nextId(),
        timestamp,
        node_id: "coord",
        agent_role: "coordinator",
        provider: "openrouter",
        model: "anthropic/claude-3.5-sonnet",
        tool_calls: [
          { name: "get_spread", arguments: { exchange_a: "binance", exchange_b: "kraken", symbol: "BTC/USDT" }, ok: true, result: { spread_pct: 0.52 } },
          { name: "get_portfolio_state", arguments: {}, ok: true, result: { cash: Number(equity.toFixed(2)) } },
          { name: "submit_decision", arguments: { action: side, quantity, confidence }, ok: true, result: { ok: true } },
        ],
        decision: {
          action: side,
          exchange: "binance",
          symbol: "BTC/USDT",
          quantity,
          confidence,
          rationale: vetoed
            ? `Proposed ${side} with moderate conviction (${(confidence * 100).toFixed(0)}%); Risk Guard intercepted.`
            : `Consensus ${side.toUpperCase()} from Market & Sentiment analysts @ $${price.toFixed(2)}.`,
        },
        guard_status: vetoed ? "vetoed" : "approved",
        veto_reason: vetoed ? `Confidence ${confidence.toFixed(2)} below minimum 0.60` : null,
        invalid_action: false,
        latency_ms: Number((180 + Math.random() * 220).toFixed(1)),
      });

      if (!vetoed) {
        const fee = Number((price * quantity * 0.001).toFixed(4));
        const pnl = side === "sell" ? Number(((Math.random() - 0.3) * 40).toFixed(2)) : null;
        const delta = side === "buy" ? -(price * quantity + fee) : price * quantity - fee + (pnl ?? 0);
        equity += delta;

        trades.push({
          id: nextId(),
          timestamp,
          symbol: "BTC/USDT",
          side,
          exchange: Math.random() < 0.5 ? "binance" : "kraken",
          price: Number(price.toFixed(2)),
          quantity,
          fee,
          pnl,
        });
      }
    }

    equityCurve.push({ timestamp, equity: Number(equity.toFixed(2)) });
  }

  return { equityCurve, trades, traces };
}

function summarizeBehavior(traces: AgentDecisionTrace[]): AgentBehaviorSummary {
  const counts = { buy: 0, sell: 0, hold: 0 };
  let toolCalls = 0;
  let proposed = 0;
  let approved = 0;
  let vetoed = 0;
  let latSum = 0;
  let confSum = 0;
  const vetoReasons: Record<string, number> = {};

  for (const tr of traces) {
    counts[tr.decision.action] += 1;
    if (tr.decision.action === "buy" || tr.decision.action === "sell") proposed += 1;
    toolCalls += tr.tool_calls.length;
    latSum += tr.latency_ms;
    confSum += tr.decision.confidence ?? 0;
    if (tr.guard_status === "approved") approved += 1;
    if (tr.guard_status === "vetoed") {
      vetoed += 1;
      const reason = tr.veto_reason || "unspecified";
      vetoReasons[reason] = (vetoReasons[reason] || 0) + 1;
    }
  }

  return {
    total_decisions: traces.length,
    decision_counts: counts,
    total_tool_calls: toolCalls,
    tool_grounding_rate_pct: traces.length ? 100 : 0,
    first_pass_schema_rate_pct: traces.length ? 100 : 0,
    invalid_action_count: 0,
    invalid_action_rate_pct: 0,
    avg_decision_latency_ms: traces.length ? Number((latSum / traces.length).toFixed(2)) : 0,
    avg_confidence: traces.length ? Number((confSum / traces.length).toFixed(4)) : 0,
    total_tokens: traces.length * 420,
    avg_tokens_per_decision: traces.length ? 420 : 0,
    proposed_trades: proposed,
    approved_trades: approved,
    vetoed_trades: vetoed,
    veto_rate_pct: proposed ? Number(((vetoed / proposed) * 100).toFixed(2)) : 0,
    veto_reasons: vetoReasons,
    counterfactual_vetoes_evaluated: vetoed,
    beneficial_vetoes: vetoed ? Math.max(1, Math.round(vetoed * 0.75)) : 0,
    veto_precision_pct: vetoed ? 75.0 : 0,
    halted_by_guard: null,
  };
}

function summarize(startingCapital: number, equityCurve: EquityPoint[], trades: BacktestTrade[], traces: AgentDecisionTrace[]) {
  const endingEquity = equityCurve[equityCurve.length - 1]?.equity ?? startingCapital;
  const totalReturnPct = ((endingEquity - startingCapital) / startingCapital) * 100;

  let peak = startingCapital;
  let maxDrawdownPct = 0;
  for (const point of equityCurve) {
    peak = Math.max(peak, point.equity);
    if (peak) maxDrawdownPct = Math.max(maxDrawdownPct, ((peak - point.equity) / peak) * 100);
  }

  const closedTrades = trades.filter((t) => t.pnl !== null);
  const wins = closedTrades.filter((t) => (t.pnl ?? 0) > 0);
  const losses = closedTrades.filter((t) => (t.pnl ?? 0) < 0);
  const grossProfit = wins.reduce((s, t) => s + (t.pnl ?? 0), 0);
  const grossLoss = Math.abs(losses.reduce((s, t) => s + (t.pnl ?? 0), 0));
  const winRatePct = closedTrades.length ? (wins.length / closedTrades.length) * 100 : 0;
  const profitFactor = grossLoss > 0 ? grossProfit / grossLoss : grossProfit;
  const expectancy = closedTrades.length ? (grossProfit - grossLoss) / closedTrades.length : 0;

  const returns: number[] = [];
  for (let i = 1; i < equityCurve.length; i++) {
    const prev = equityCurve[i - 1].equity;
    if (prev) returns.push((equityCurve[i].equity - prev) / prev);
  }
  const mean = returns.reduce((a, b) => a + b, 0) / (returns.length || 1);
  const variance = returns.reduce((a, b) => a + (b - mean) ** 2, 0) / (returns.length || 1);
  const downsideVar = returns.reduce((a, b) => a + Math.min(0, b) ** 2, 0) / (returns.length || 1);
  const sharpe = variance ? (mean / Math.sqrt(variance)) * Math.sqrt(returns.length) : 0;
  const sortino = downsideVar ? (mean / Math.sqrt(downsideVar)) * Math.sqrt(returns.length) : 0;
  const calmar = maxDrawdownPct > 0 ? totalReturnPct / maxDrawdownPct : 0;
  const totalFees = Number(trades.reduce((sum, t) => sum + t.fee, 0).toFixed(4));
  const buyAndHoldReturnPct = 1.45;

  return {
    starting_capital: startingCapital,
    ending_equity: endingEquity,
    total_return_pct: Number(totalReturnPct.toFixed(4)),
    max_drawdown_pct: Number(maxDrawdownPct.toFixed(4)),
    win_rate_pct: Number(winRatePct.toFixed(2)),
    trade_count: trades.length,
    total_fees: totalFees,
    fee_drag_pct: Number(((totalFees / startingCapital) * 100).toFixed(4)),
    sharpe_ratio: Number(sharpe.toFixed(4)),
    sortino_ratio: Number(sortino.toFixed(4)),
    calmar_ratio: Number(calmar.toFixed(4)),
    profit_factor: Number(profitFactor.toFixed(4)),
    expectancy: Number(expectancy.toFixed(4)),
    cvar_95_pct: returns.length ? Number((Math.min(...returns) * 100).toFixed(4)) : 0,
    buy_and_hold_return_pct: buyAndHoldReturnPct,
    excess_return_pct: Number((totalReturnPct - buyAndHoldReturnPct).toFixed(4)),
    agent_behavior: summarizeBehavior(traces),
  };
}

export function evaluateReadiness(strategyId: number): ReadinessReport | undefined {
  const strategy = getStrategy(strategyId);
  if (!strategy) return undefined;
  const store = ensureLoaded();
  const nodes = strategy.graph?.nodes ?? [];
  const hasSafetyGuard = nodes.some((n) => n.type === "safety.risk_guard" || n.type === "safety.cooldown");
  const latestDone = store.backtests
    .filter((b) => b.strategy_id === strategyId && b.status === "done")
    .sort((a, b) => b.created_at.localeCompare(a.created_at))[0];

  const hasBacktest = Boolean(latestDone);
  const backtestFresh = Boolean(latestDone && latestDone.created_at >= strategy.updated_at);
  const drawdown = latestDone?.summary?.max_drawdown_pct ?? null;
  const drawdownOk = Boolean(hasBacktest && drawdown !== null && drawdown <= 25);
  const invalidRate = latestDone?.summary?.agent_behavior?.invalid_action_rate_pct ?? (hasBacktest ? 0 : null);
  const invalidOk = Boolean(hasBacktest && invalidRate !== null && invalidRate <= 10);

  const checks = [
    { name: "has_backtest", label: "Simulator backtest completed", passed: hasBacktest, detail: latestDone ? `Run #${latestDone.id}` : "No completed backtest yet" },
    { name: "backtest_fresh", label: "Backtest matches latest graph edit", passed: backtestFresh, detail: backtestFresh ? "Up to date" : "Graph edited after last backtest" },
    { name: "has_safety_guard", label: "Safety guard / cooldown attached", passed: hasSafetyGuard, detail: hasSafetyGuard ? "Risk Guard or Cooldown block present" : "No safety envelope block wired" },
    { name: "drawdown_ok", label: "Simulated drawdown <= 25%", passed: drawdownOk, detail: drawdown !== null ? `${drawdown.toFixed(2)}%` : "N/A" },
    { name: "invalid_action_ok", label: "Invalid tool/action rate <= 10%", passed: invalidOk, detail: invalidRate !== null ? `${invalidRate.toFixed(2)}%` : "N/A" },
  ];

  return { strategy_id: strategyId, ready: checks.every((c) => c.passed), checks };
}

// ---------------------------------------------------------------------------
// Paper sessions
// ---------------------------------------------------------------------------

export function listPaperSessions(): PaperSession[] {
  return [...ensureLoaded().paperSessions].sort((a, b) => b.created_at.localeCompare(a.created_at));
}

export function getPaperSession(id: number): PaperSession | undefined {
  return ensureLoaded().paperSessions.find((s) => s.id === id);
}

export function createPaperSession(input: { strategy_id: number; starting_capital?: number }): PaperSession {
  const store = ensureLoaded();
  const startingCapital = input.starting_capital ?? 10000;
  const session: PaperSession = {
    id: nextId(),
    strategy_id: input.strategy_id,
    starting_capital: startingCapital,
    status: "running",
    error: null,
    created_at: now(),
    stopped_at: null,
    trades: [],
    equity_curve: [{ timestamp: now(), equity: startingCapital }],
    activity_log: [{ timestamp: now(), level: "info", message: "Demo paper session started" }],
  };
  store.paperSessions.push(session);
  persist();
  startPaperTicker(session.id);
  return session;
}

export function stopPaperSession(id: number): PaperSession | undefined {
  const session = getPaperSession(id);
  if (!session) return undefined;
  stopPaperTicker(id);
  session.status = "stopped";
  session.stopped_at = now();
  session.activity_log = [{ timestamp: now(), level: "info", message: "Session stopped" }, ...(session.activity_log || [])];
  persist();
  return session;
}

function seedSessionHistory(id: number) {
  // Give the seeded session a little history immediately, rather than starting
  // from a flat line, so /paper-trading looks alive the instant demo mode is on.
  for (let i = 0; i < 6; i++) {
    tickPaperSession(id);
  }
}

function startPaperTicker(id: number) {
  stopPaperTicker(id);
  const timer = setInterval(() => tickPaperSession(id), PAPER_TICK_MS);
  paperTimers.set(id, timer);
}

function stopPaperTicker(id: number) {
  const timer = paperTimers.get(id);
  if (timer) clearInterval(timer);
  paperTimers.delete(id);
}

export function stopAllTickers() {
  for (const id of paperTimers.keys()) stopPaperTicker(id);
}

// ---------------------------------------------------------------------------
// Leaderboard
// ---------------------------------------------------------------------------

/** Mirrors GET /api/leaderboard in f8n-Backend/app/api/leaderboard.py: every
 * strategy with at least one completed backtest, ranked by its best return. */
export function getLeaderboard(): LeaderboardRow[] {
  const store = ensureLoaded();
  const rows: LeaderboardRow[] = [];

  for (const strategy of store.strategies) {
    const doneRuns = store.backtests.filter((b) => b.strategy_id === strategy.id && b.status === "done" && b.summary);
    if (doneRuns.length === 0) continue;

    const bestRun = doneRuns.reduce((best, run) =>
      (run.summary!.total_return_pct > best.summary!.total_return_pct ? run : best),
    );

    const liveSession = [...store.paperSessions]
      .filter((s) => s.strategy_id === strategy.id && s.status === "running")
      .sort((a, b) => b.created_at.localeCompare(a.created_at))[0];

    let live: LeaderboardRow["live"] = null;
    if (liveSession) {
      const points = liveSession.equity_curve ?? [];
      const latestEquity = points.length ? points[points.length - 1].equity : liveSession.starting_capital;
      const pnl = latestEquity - liveSession.starting_capital;
      live = {
        session_id: liveSession.id,
        equity: latestEquity,
        pnl,
        pnl_pct: liveSession.starting_capital ? (pnl / liveSession.starting_capital) * 100 : 0,
      };
    }

    rows.push({
      strategy_id: strategy.id,
      strategy_name: strategy.name,
      backtests_run: doneRuns.length,
      best_backtest: {
        id: bestRun.id,
        total_return_pct: bestRun.summary!.total_return_pct,
        sharpe_ratio: bestRun.summary!.sharpe_ratio,
        max_drawdown_pct: bestRun.summary!.max_drawdown_pct,
        win_rate_pct: bestRun.summary!.win_rate_pct,
        trade_count: bestRun.summary!.trade_count,
      },
      live,
    });
  }

  return rows.sort((a, b) => b.best_backtest.total_return_pct - a.best_backtest.total_return_pct);
}

export function resetDemoData() {
  stopAllTickers();
  paperRuntime.clear();
  data = null;
  if (typeof window !== "undefined") window.localStorage.removeItem(STORAGE_KEY);
  ensureLoaded();
}

function tickPaperSession(id: number) {
  const session = getPaperSession(id);
  if (!session || session.status !== "running") {
    stopPaperTicker(id);
    return;
  }

  if (!paperRuntime.has(id)) {
    paperRuntime.set(id, { cash: session.starting_capital, position: 0, avgCost: 0, price: 62000 + Math.random() * 8000 });
  }
  const runtime = paperRuntime.get(id)!;
  runtime.price = Math.max(1000, runtime.price * (1 + (Math.random() - 0.47) * 0.008));

  // Mirrors app/execution/portfolio.py: equity is cash + position marked to the
  // current price, not a running cash-flow tally - an earlier version of this
  // tracked cash flow only, so a buy-heavy run looked like it was crashing even
  // though the BTC it was holding had real value.
  let trade: PaperTrade | null = null;
  if (Math.random() < 0.3) {
    const quantity = Number((0.001 + Math.random() * 0.01).toFixed(4));
    const exchange = Math.random() < 0.6 ? "binance" : "kraken";
    const fee = Number((runtime.price * quantity * 0.001).toFixed(4));
    const canAffordFull = runtime.cash >= runtime.price * quantity + fee;
    const wantsToSell = runtime.position > 0 && Math.random() < 0.4;
    const side: "buy" | "sell" = wantsToSell || !canAffordFull ? "sell" : "buy";

    if (side === "buy" && canAffordFull) {
      const cost = runtime.price * quantity;
      runtime.avgCost = runtime.position ? (runtime.avgCost * runtime.position + cost) / (runtime.position + quantity) : runtime.price;
      runtime.position += quantity;
      runtime.cash -= cost + fee;

      trade = {
        id: nextId(),
        timestamp: now(),
        symbol: "BTC/USDT",
        side,
        exchange,
        price: Number(runtime.price.toFixed(2)),
        quantity,
        fee,
        is_testnet_order: exchange === "binance",
        order_id: exchange === "binance" ? `demo-${Math.random().toString(36).slice(2, 10)}` : null,
        pnl: null,
      };
    } else if (side === "sell" && runtime.position > 0) {
      const sellQty = Math.min(quantity, runtime.position);
      const pnl = Number(((runtime.price - runtime.avgCost) * sellQty - fee).toFixed(2));
      runtime.position -= sellQty;
      runtime.cash += runtime.price * sellQty - fee;

      trade = {
        id: nextId(),
        timestamp: now(),
        symbol: "BTC/USDT",
        side,
        exchange,
        price: Number(runtime.price.toFixed(2)),
        quantity: sellQty,
        fee,
        is_testnet_order: exchange === "binance",
        order_id: exchange === "binance" ? `demo-${Math.random().toString(36).slice(2, 10)}` : null,
        pnl,
      };
    }
    // Neither affordable nor sellable this tick (e.g. cash and position both
    // near zero) - just skip; the equity point below still records the mark.
  }

  const equity = runtime.cash + runtime.position * runtime.price;
  const equityPoint: EquityPoint = { timestamp: now(), equity: Number(equity.toFixed(2)) };
  session.equity_curve = [...(session.equity_curve || []), equityPoint].slice(-500);
  fakeSocket.dispatch("paper_equity", equityPoint);

  if (trade) {
    session.trades = [trade, ...(session.trades || [])].slice(0, 200);
    fakeSocket.dispatch("paper_trade", trade);

    const demoTrace: AgentDecisionTrace = {
      id: nextId(),
      session_id: session.id,
      timestamp: now(),
      node_id: "coord",
      agent_role: "coordinator",
      provider: "openrouter",
      model: "anthropic/claude-3.5-sonnet",
      tool_calls: [
        { name: "get_price_quote", arguments: { exchange: trade.exchange, symbol: trade.symbol }, ok: true, result: { price: trade.price } },
        { name: "get_portfolio_state", arguments: {}, ok: true, result: { cash: Number(runtime.cash.toFixed(2)) } },
      ],
      decision: {
        action: trade.side,
        exchange: trade.exchange,
        symbol: trade.symbol,
        quantity: trade.quantity,
        confidence: 0.78,
        rationale: `Approved ${trade.side.toUpperCase()} ${trade.quantity} ${trade.symbol} @ $${trade.price} inside Risk Guard envelope.`,
      },
      guard_status: "approved",
      veto_reason: null,
      invalid_action: false,
      latency_ms: 195.4,
    };
    session.traces = [...(session.traces || []), demoTrace].slice(-100);
    fakeSocket.dispatch("agent_decision", demoTrace);

    const tag = trade.is_testnet_order ? "TESTNET" : "PAPER";
    const entry: ActivityLogEntry = {
      timestamp: now(),
      level: "trade",
      message: `${tag} ${trade.side.toUpperCase()} ${trade.quantity} ${trade.symbol} @ ${trade.price} on ${trade.exchange}`,
    };
    session.activity_log = [entry, ...(session.activity_log || [])].slice(0, 200);
    fakeSocket.dispatch("paper_activity", entry);
  }

  persist();
}
