"""AI Engineer & Quant Analyst Evaluation Benchmarks.

Measures strategy alpha, risk-adjusted returns (Sharpe, Sortino, Calmar, Profit Factor,
Expectancy, 95% CVaR), guardrail counterfactual veto precision, fee sensitivity, and
LLM tool-use protocol compliance (deterministic offline baseline + optional live
OpenRouter multi-model evaluation).

Run:
    python -m benchmarks.bench_quant_ai --out benchmarks/results/quant_ai.json
    python -m benchmarks.bench_quant_ai --live-openrouter --out benchmarks/results/quant_ai.json
"""

from __future__ import annotations

import argparse
import json
import math
import os
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

from app.backtest.metrics import compute_buy_and_hold_return_pct, compute_summary
from app.execution.portfolio import Portfolio
from app.graph.engine import GraphEngine
from app.graph.execution_context import HistoricalContext


def _build_multi_regime_dataset(bars_per_regime: int = 720):
    """Generate a 24-hour (1,440 x 1m) dataset spanning two contrasting market regimes:
    1) Uptrend + cross-exchange arbitrage spreads + constructive sentiment
    2) Flash crash + noisy sideways chop + bearish/conflicting sentiment
    """
    t0 = datetime(2025, 3, 1, 0, 0)
    total_bars = bars_per_regime * 2
    times = [t0 + timedelta(minutes=i) for i in range(total_bars)]

    binance_prices = []
    kraken_prices = []
    sentiment_snaps = []

    price = 60000.0
    for i in range(total_bars):
        if i < bars_per_regime:
            # Regime 1: constructive drift + periodic arbitrage dislocation
            drift = 12.0 + math.sin(i / 18.0) * 45.0
            price = max(1000.0, price + drift)
            spread_bps = 55.0 if (i % 15 < 5) else -10.0
            if i % 60 == 0:
                sentiment_snaps.append(
                    (
                        times[i],
                        {
                            "reddit": {"positive": 68.0, "negative": 12.0, "neutral": 20.0},
                            "news": {"positive": 72.0, "negative": 10.0, "neutral": 18.0},
                        },
                    )
                )
        else:
            # Regime 2: sharp crash followed by noisy whipsaw chop
            k = i - bars_per_regime
            if k < 90:
                drift = -115.0 + math.sin(k / 3.0) * 20.0
            else:
                drift = math.sin(k / 6.0) * 140.0 - 4.0
            price = max(1000.0, price + drift)
            spread_bps = 65.0 if (k % 10 < 3) else -45.0
            if k % 60 == 0:
                pos = 20.0 if k < 180 else 45.0
                neg = 65.0 if k < 180 else 40.0
                sentiment_snaps.append(
                    (
                        times[i],
                        {
                            "reddit": {"positive": pos, "negative": neg, "neutral": 100.0 - pos - neg},
                            "news": {"positive": pos, "negative": neg, "neutral": 100.0 - pos - neg},
                        },
                    )
                )

        binance_prices.append(round(price, 2))
        kraken_prices.append(round(price * (1.0 + spread_bps / 10_000.0), 2))

    frames = {
        ("binance", "BTC/USDT"): pd.Series(binance_prices, index=times),
        ("kraken", "BTC/USDT"): pd.Series(kraken_prices, index=times),
    }
    return times, frames, {"BTC-USD": sentiment_snaps}


def _rule_arbitrage_graph(fee_pct: float = 0.001) -> dict:
    return {
        "nodes": [
            {"id": "a", "type": "source.exchange_ticker", "config": {"exchange": "binance", "symbol": "BTC/USDT"}},
            {"id": "b", "type": "source.exchange_ticker", "config": {"exchange": "kraken", "symbol": "BTC/USDT"}},
            {"id": "sp", "type": "indicator.spread_pct", "config": {}},
            {"id": "th", "type": "logic.threshold", "config": {"operator": ">=", "threshold": 0.45}},
            {"id": "buy", "type": "action.paper_buy", "config": {"exchange": "binance", "symbol": "BTC/USDT", "quantity": 0.05, "fee_pct": fee_pct}},
        ],
        "edges": [
            {"source": "a", "sourceHandle": "price", "target": "sp", "targetHandle": "price_a"},
            {"source": "b", "sourceHandle": "price", "target": "sp", "targetHandle": "price_b"},
            {"source": "sp", "sourceHandle": "spread_pct", "target": "th", "targetHandle": "value"},
            {"source": "th", "sourceHandle": "triggered", "target": "buy", "targetHandle": "trigger"},
        ],
    }


def _single_llm_trader_graph(fee_pct: float = 0.001) -> dict:
    return {
        "nodes": [
            {"id": "a", "type": "source.exchange_ticker", "config": {"exchange": "binance", "symbol": "BTC/USDT"}},
            {"id": "b", "type": "source.exchange_ticker", "config": {"exchange": "kraken", "symbol": "BTC/USDT"}},
            {"id": "sp", "type": "indicator.spread_pct", "config": {}},
            {
                "id": "trader",
                "type": "agent.llm_trader",
                "config": {
                    "provider": "deterministic",
                    "exchange": "binance",
                    "symbol": "BTC/USDT",
                    "quantity": 0.05,
                    "buy_threshold": 0.45,
                    "sell_threshold": 0.35,
                    "decision_cadence_seconds": 300,
                },
            },
            {"id": "buy", "type": "action.paper_buy", "config": {"exchange": "binance", "symbol": "BTC/USDT", "quantity": 0.05, "fee_pct": fee_pct}},
            {"id": "sell", "type": "action.paper_sell", "config": {"exchange": "binance", "symbol": "BTC/USDT", "quantity": 0.05, "fee_pct": fee_pct}},
        ],
        "edges": [
            {"source": "a", "sourceHandle": "price", "target": "sp", "targetHandle": "price_a"},
            {"source": "b", "sourceHandle": "price", "target": "sp", "targetHandle": "price_b"},
            {"source": "sp", "sourceHandle": "spread_pct", "target": "trader", "targetHandle": "signal_value"},
            {"source": "trader", "sourceHandle": "buy_trigger", "target": "buy", "targetHandle": "trigger"},
            {"source": "trader", "sourceHandle": "sell_trigger", "target": "sell", "targetHandle": "trigger"},
        ],
    }


def _multi_agent_graph(guarded: bool = True, fee_pct: float = 0.001, max_drawdown_pct: float = 5.0) -> dict:
    nodes = [
        {
            "id": "mkt",
            "type": "agent.market_analyst",
            "config": {
                "provider": "deterministic",
                "exchange": "binance",
                "compare_exchange": "kraken",
                "symbol": "BTC/USDT",
                "quantity": 0.05,
                "spread_threshold": 0.45,
                "decision_cadence_seconds": 300,
            },
        },
        {
            "id": "sent",
            "type": "agent.sentiment_analyst",
            "config": {
                "provider": "deterministic",
                "ticker": "BTC-USD",
                "exchange": "binance",
                "symbol": "BTC/USDT",
                "quantity": 0.05,
                "sentiment_threshold": 15.0,
                "decision_cadence_seconds": 300,
            },
        },
        {
            "id": "coord",
            "type": "agent.coordinator",
            "config": {
                "provider": "deterministic",
                "exchange": "binance",
                "symbol": "BTC/USDT",
                "quantity": 0.05,
                "decision_cadence_seconds": 300,
            },
        },
        {"id": "buy", "type": "action.paper_buy", "config": {"exchange": "binance", "symbol": "BTC/USDT", "quantity": 0.05, "fee_pct": fee_pct}},
        {"id": "sell", "type": "action.paper_sell", "config": {"exchange": "binance", "symbol": "BTC/USDT", "quantity": 0.05, "fee_pct": fee_pct}},
    ]
    edges = [
        {"source": "mkt", "sourceHandle": "thesis", "target": "coord", "targetHandle": "thesis_a"},
        {"source": "sent", "sourceHandle": "thesis", "target": "coord", "targetHandle": "thesis_b"},
    ]
    if guarded:
        nodes.append(
            {
                "id": "guard",
                "type": "safety.risk_guard",
                "config": {
                    "min_confidence": 0.65,
                    "cooldown_seconds": 600,
                    "max_position_qty": 0.25,
                    "max_order_notional_pct": 0.4,
                    "max_drawdown_pct": max_drawdown_pct,
                },
            }
        )
        edges.extend(
            [
                {"source": "coord", "sourceHandle": "signal", "target": "guard", "targetHandle": "signal"},
                {"source": "guard", "sourceHandle": "buy_trigger", "target": "buy", "targetHandle": "trigger"},
                {"source": "guard", "sourceHandle": "sell_trigger", "target": "sell", "targetHandle": "trigger"},
            ]
        )
    else:
        edges.extend(
            [
                {"source": "coord", "sourceHandle": "buy_trigger", "target": "buy", "targetHandle": "trigger"},
                {"source": "coord", "sourceHandle": "sell_trigger", "target": "sell", "targetHandle": "trigger"},
            ]
        )
    return {"nodes": nodes, "edges": edges}


def _simulate_graph(graph: dict, times, frames, sentiment_snaps, starting_capital: float = 10_000.0) -> dict:
    engine = GraphEngine()
    portfolio = Portfolio(starting_capital)
    ctx = HistoricalContext(price_frames=frames, sentiment_snapshots=sentiment_snaps, portfolio=portfolio)
    trades = []
    equity_points = []

    for ts in times:
        ctx.advance_to(ts)
        for sig in engine.run_tick(graph, ctx):
            price = ctx.get_price(sig["exchange"], sig["symbol"])
            res = (
                portfolio.apply_buy(sig["exchange"], sig["symbol"], price, sig["quantity"], sig.get("fee_pct", 0.001))
                if sig["action"] == "buy"
                else portfolio.apply_sell(sig["exchange"], sig["symbol"], price, sig["quantity"], sig.get("fee_pct", 0.001))
            )
            if res:
                trades.append(SimpleNamespace(fee=res["fee"], pnl=res["pnl"]))
        equity_points.append(SimpleNamespace(equity=portfolio.equity(ctx.get_price)))
        if ctx.halt_reason:
            break

    baseline = compute_buy_and_hold_return_pct(frames)
    return compute_summary(
        trades,
        equity_points,
        starting_capital,
        traces=ctx.traces,
        baseline_return_pct=baseline,
        halted_by_guard=ctx.halt_reason,
        price_frames=frames,
    )


def _buy_and_hold_summary(frames, starting_capital: float = 10_000.0) -> dict:
    series = frames[("binance", "BTC/USDT")]
    qty = starting_capital / float(series.iloc[0])
    equity_points = [SimpleNamespace(equity=qty * float(p)) for p in series]
    return compute_summary([], equity_points, starting_capital, baseline_return_pct=compute_buy_and_hold_return_pct(frames))


def run_offline_suite() -> dict:
    times, frames, snaps = _build_multi_regime_dataset(bars_per_regime=720)

    # 1. Architecture comparison across full 24h multi-regime window
    arch_comparison = {
        "buy_and_hold_btc": _buy_and_hold_summary(frames),
        "rule_arbitrage_5_node": _simulate_graph(_rule_arbitrage_graph(fee_pct=0.001), times, frames, snaps),
        "single_agent_uncoordinated": _simulate_graph(_single_llm_trader_graph(fee_pct=0.001), times, frames, snaps),
        "multi_agent_guarded": _simulate_graph(_multi_agent_graph(guarded=True, fee_pct=0.001), times, frames, snaps),
    }

    # 2. Safe Autonomy Guardrail Ablation on Regime 2 (flash crash + chop)
    # Compare an unguarded LLMTrader agent buying noisy dip spreads vs. the exact same
    # agent wrapped with RiskGuard (cooldown, max position cap, drawdown circuit breaker).
    crash_times = times[720:]
    crash_frames = {k: v.iloc[720:] for k, v in frames.items()}
    unguarded_crash = _single_llm_trader_graph(fee_pct=0.001)
    guarded_crash = {
        "nodes": [
            *unguarded_crash["nodes"][:-2],
            {
                "id": "guard",
                "type": "safety.risk_guard",
                "config": {
                    "min_confidence": 0.65,
                    "cooldown_seconds": 600,
                    "max_position_qty": 0.1,
                    "max_order_notional_pct": 0.35,
                    "max_drawdown_pct": 3.5,
                },
            },
            *unguarded_crash["nodes"][-2:],
        ],
        "edges": [
            {"source": "a", "sourceHandle": "price", "target": "sp", "targetHandle": "price_a"},
            {"source": "b", "sourceHandle": "price", "target": "sp", "targetHandle": "price_b"},
            {"source": "sp", "sourceHandle": "spread_pct", "target": "trader", "targetHandle": "signal_value"},
            {"source": "trader", "sourceHandle": "signal", "target": "guard", "targetHandle": "signal"},
            {"source": "guard", "sourceHandle": "buy_trigger", "target": "buy", "targetHandle": "trigger"},
            {"source": "guard", "sourceHandle": "sell_trigger", "target": "sell", "targetHandle": "trigger"},
        ],
    }
    guardrail_ablation = {
        "unguarded_agent": _simulate_graph(unguarded_crash, crash_times, crash_frames, snaps),
        "guarded_agent": _simulate_graph(guarded_crash, crash_times, crash_frames, snaps),
    }

    # 3. Fee & Slippage Sensitivity on Multi-Agent Guarded Pipeline
    fee_sensitivity = {}
    for bps in (0, 5, 10, 25):
        fee_sensitivity[f"{bps}_bps"] = _simulate_graph(
            _multi_agent_graph(guarded=True, fee_pct=bps / 10_000.0), times, frames, snaps
        )

    return {
        "dataset": {"total_1m_bars": len(times), "regimes": ["uptrend_arbitrage", "flash_crash_and_chop"]},
        "architecture_comparison": arch_comparison,
        "guardrail_ablation_crash_regime": guardrail_ablation,
        "fee_sensitivity": fee_sensitivity,
    }


def run_live_openrouter_eval(models: list[str], sample_count: int = 6) -> list[dict]:
    """Optional live OpenRouter multi-model protocol & grounding evaluation."""
    if not os.environ.get("OPENROUTER_API_KEY"):
        return [{"skipped": "OPENROUTER_API_KEY not configured"}]

    from app.agents.runner import run_tool_calling_agent

    times, frames, snaps = _build_multi_regime_dataset(bars_per_regime=120)
    sample_indices = [0, 30, 60, 120, 150, 180][:sample_count]
    rows = []

    for model in models:
        traces = []
        for idx in sample_indices:
            ctx = HistoricalContext(price_frames=frames, sentiment_snapshots=snaps, portfolio=Portfolio(10_000.0))
            ctx.advance_to(times[idx])
            res = run_tool_calling_agent(
                config={"provider": "openrouter", "model": model, "exchange": "binance", "symbol": "BTC/USDT", "quantity": 0.05},
                inputs={},
                ctx=ctx,
                role="trader",
            )
            traces.append(res.to_trace_dict("eval_node", "trader"))

        summary = compute_summary([], [], 10_000.0, traces=traces, price_frames=frames)["agent_behavior"]
        rows.append({"model": model, **summary})
    return rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="")
    parser.add_argument("--live-openrouter", action="store_true")
    parser.add_argument("--langsmith-eval", action="store_true")
    parser.add_argument(
        "--models",
        nargs="*",
        default=["openai/gpt-4o-mini", "google/gemini-2.0-flash-001", "anthropic/claude-3.5-sonnet"],
    )
    args = parser.parse_args()

    payload = run_offline_suite()
    if args.live_openrouter:
        payload["live_openrouter_eval"] = run_live_openrouter_eval(args.models)
    if args.langsmith_eval:
        from app.agents.langsmith_eval import run_langsmith_experiment

        times, frames, snaps = _build_multi_regime_dataset(bars_per_regime=120)
        payload["langsmith_experiments"] = run_langsmith_experiment(
            args.models,
            times,
            frames,
            snaps,
            sample_indices=[0, 30, 60, 120, 150, 180],
        )

    text = json.dumps(payload, indent=2)
    print(text)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
