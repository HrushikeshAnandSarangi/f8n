"""Benchmarks for v1.0.0 agentic orchestration, Risk Guard overhead, graph validation,
and full behavioral backtest replay throughput.

Run:
    python -m benchmarks.bench_agents_and_eval --out benchmarks/results/agents_eval.json
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

from app.backtest.metrics import compute_buy_and_hold_return_pct, compute_summary
from app.execution.portfolio import Portfolio
from app.graph.engine import GraphEngine, validate_graph
from app.graph.execution_context import HistoricalContext


def _rule_graph() -> dict:
    return {
        "nodes": [
            {"id": "a", "type": "source.exchange_ticker", "config": {"exchange": "binance", "symbol": "BTC/USDT"}},
            {"id": "b", "type": "source.exchange_ticker", "config": {"exchange": "kraken", "symbol": "BTC/USDT"}},
            {"id": "sp", "type": "indicator.spread_pct", "config": {}},
            {"id": "th", "type": "logic.threshold", "config": {"operator": ">=", "threshold": 0.4}},
            {"id": "buy", "type": "action.paper_buy", "config": {"exchange": "binance", "symbol": "BTC/USDT", "quantity": 0.01}},
        ],
        "edges": [
            {"source": "a", "sourceHandle": "price", "target": "sp", "targetHandle": "price_a"},
            {"source": "b", "sourceHandle": "price", "target": "sp", "targetHandle": "price_b"},
            {"source": "sp", "sourceHandle": "spread_pct", "target": "th", "targetHandle": "value"},
            {"source": "th", "sourceHandle": "triggered", "target": "buy", "targetHandle": "trigger"},
        ],
    }


def _multi_agent_guarded_graph(cadence_seconds: int = 0) -> dict:
    return {
        "nodes": [
            {
                "id": "mkt",
                "type": "agent.market_analyst",
                "config": {
                    "provider": "deterministic",
                    "exchange": "binance",
                    "compare_exchange": "kraken",
                    "symbol": "BTC/USDT",
                    "quantity": 0.01,
                    "spread_threshold": 0.4,
                    "decision_cadence_seconds": cadence_seconds,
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
                    "quantity": 0.01,
                    "sentiment_threshold": 15,
                    "decision_cadence_seconds": cadence_seconds,
                },
            },
            {
                "id": "coord",
                "type": "agent.coordinator",
                "config": {
                    "provider": "deterministic",
                    "exchange": "binance",
                    "symbol": "BTC/USDT",
                    "quantity": 0.01,
                    "decision_cadence_seconds": cadence_seconds,
                },
            },
            {
                "id": "guard",
                "type": "safety.risk_guard",
                "config": {
                    "min_confidence": 0.6,
                    "cooldown_seconds": 60,
                    "max_position_qty": 2.0,
                    "max_order_notional_pct": 0.5,
                    "max_drawdown_pct": 25.0,
                },
            },
            {
                "id": "buy",
                "type": "action.paper_buy",
                "config": {"exchange": "binance", "symbol": "BTC/USDT", "quantity": 0.01, "fee_pct": 0.001},
            },
            {
                "id": "sell",
                "type": "action.paper_sell",
                "config": {"exchange": "binance", "symbol": "BTC/USDT", "quantity": 0.01, "fee_pct": 0.001},
            },
        ],
        "edges": [
            {"source": "mkt", "sourceHandle": "thesis", "target": "coord", "targetHandle": "thesis_a"},
            {"source": "sent", "sourceHandle": "thesis", "target": "coord", "targetHandle": "thesis_b"},
            {"source": "coord", "sourceHandle": "signal", "target": "guard", "targetHandle": "signal"},
            {"source": "guard", "sourceHandle": "buy_trigger", "target": "buy", "targetHandle": "trigger"},
            {"source": "guard", "sourceHandle": "sell_trigger", "target": "sell", "targetHandle": "trigger"},
        ],
    }


def _percentile(values: list[float], pct: float) -> float:
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(pct / 100.0 * len(ordered)) - 1))
    return ordered[idx]


def bench_orchestration_vs_rule(iterations: int = 500) -> list[dict]:
    engine = GraphEngine()
    t0 = datetime(2025, 1, 1)
    times = [t0 + timedelta(minutes=i) for i in range(iterations + 10)]
    binance = pd.Series([60000.0 + (i % 7) * 50.0 for i in range(len(times))], index=times)
    kraken = pd.Series([60300.0 + (i % 5) * 80.0 for i in range(len(times))], index=times)
    snaps = {"BTC-USD": [(t0, {"reddit": {"positive": 70, "negative": 10, "neutral": 20}, "news": {"positive": 75, "negative": 10, "neutral": 15}})]}

    scenarios = [
        ("rule_5_node", _rule_graph()),
        ("multi_agent_unguarded_every_tick", _multi_agent_guarded_graph(cadence_seconds=0)),
        ("multi_agent_cadence_300s_guarded", _multi_agent_guarded_graph(cadence_seconds=300)),
    ]

    results = []
    for name, graph in scenarios:
        portfolio = Portfolio(100000.0)
        ctx = HistoricalContext(
            price_frames={("binance", "BTC/USDT"): binance, ("kraken", "BTC/USDT"): kraken},
            sentiment_snapshots=snaps,
            portfolio=portfolio,
        )
        # Warmup
        for i in range(20):
            ctx.advance_to(times[i])
            engine.run_tick(graph, ctx)

        ctx.traces.clear()
        latencies_ms = []
        t_start = time.perf_counter()
        for i in range(iterations):
            ctx.advance_to(times[i])
            s = time.perf_counter()
            engine.run_tick(graph, ctx)
            latencies_ms.append((time.perf_counter() - s) * 1000.0)
        total_s = time.perf_counter() - t_start

        results.append(
            {
                "scenario": name,
                "nodes": len(graph["nodes"]),
                "iterations": iterations,
                "ticks_per_sec": round(iterations / total_s, 1),
                "mean_ms": round(statistics.mean(latencies_ms), 4),
                "p95_ms": round(_percentile(latencies_ms, 95), 4),
                "traces_recorded": len(ctx.traces),
            }
        )
    return results


def bench_behavioral_backtest_replay() -> list[dict]:
    engine = GraphEngine()
    t0 = datetime(2025, 1, 1)
    graph = _multi_agent_guarded_graph(cadence_seconds=300)
    results = []

    for bar_count, label in [(1440, "1_day_1m_bars"), (10080, "7_days_1m_bars")]:
        times = [t0 + timedelta(minutes=i) for i in range(bar_count)]
        binance = pd.Series([60000.0 + math.sin(i / 25.0) * 400.0 for i in range(bar_count)], index=times)
        kraken = pd.Series([60250.0 + math.cos(i / 20.0) * 450.0 for i in range(bar_count)], index=times)
        snaps = {"BTC-USD": [(t0, {"reddit": {"positive": 65, "negative": 15, "neutral": 20}, "news": {"positive": 70, "negative": 15, "neutral": 15}})]}

        portfolio = Portfolio(100000.0)
        ctx = HistoricalContext(
            price_frames={("binance", "BTC/USDT"): binance, ("kraken", "BTC/USDT"): kraken},
            sentiment_snapshots=snaps,
            portfolio=portfolio,
        )

        trades = []
        equity_points = []
        t_start = time.perf_counter()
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

        baseline = compute_buy_and_hold_return_pct(ctx.price_frames)
        summary = compute_summary(trades, equity_points, 100000.0, traces=ctx.traces, baseline_return_pct=baseline)
        elapsed_s = time.perf_counter() - t_start

        results.append(
            {
                "window": label,
                "bars": bar_count,
                "wall_ms": round(elapsed_s * 1000.0, 2),
                "bars_per_sec": round(bar_count / elapsed_s, 1),
                "trades_executed": len(trades),
                "decisions_evaluated": summary["agent_behavior"]["total_decisions"],
                "vetoes": summary["agent_behavior"]["vetoed_trades"],
            }
        )
    return results


def bench_graph_validation(iterations: int = 500) -> list[dict]:
    results = []
    for lanes in (1, 10, 50):
        base = _multi_agent_guarded_graph()
        nodes = []
        edges = []
        for idx in range(lanes):
            prefix = f"l{idx}_"
            for n in base["nodes"]:
                nodes.append({**n, "id": prefix + n["id"]})
            for e in base["edges"]:
                edges.append({**e, "source": prefix + e["source"], "target": prefix + e["target"]})
        graph = {"nodes": nodes, "edges": edges}

        t_start = time.perf_counter()
        for _ in range(iterations):
            errs = validate_graph(graph)
            assert errs == []
        elapsed_ms = (time.perf_counter() - t_start) * 1000.0
        results.append(
            {
                "nodes": len(nodes),
                "edges": len(edges),
                "iterations": iterations,
                "mean_ms": round(elapsed_ms / iterations, 4),
                "validations_per_sec": round(iterations / (elapsed_ms / 1000.0), 1),
            }
        )
    return results


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    payload = {
        "orchestration_vs_rule": bench_orchestration_vs_rule(),
        "behavioral_backtest_replay": bench_behavioral_backtest_replay(),
        "graph_validation": bench_graph_validation(),
    }
    text = json.dumps(payload, indent=2)
    print(text)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
