from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pandas as pd
import pytest

from app.api.backtests import parse_iso_utc_naive
from app.backtest.metrics import (
    _calmar_ratio,
    _period_returns,
    _profit_factor_and_expectancy,
    _sharpe_ratio,
    _sortino_ratio,
    _tail_risk_metrics,
    compute_behavior_metrics,
    compute_buy_and_hold_return_pct,
    compute_counterfactual_veto_precision,
    compute_summary,
)
from app.backtest.runner import _execute, exchange_symbol_pairs
from app.extensions import db
from app.marketdata.historical import to_utc_epoch_ms, to_utc_naive
from app.models.agent_trace import AgentDecisionTrace
from app.models.backtest import BacktestRun
from app.models.strategy import Strategy


def test_iso_and_utc_normalization_helpers():
    parsed_z = parse_iso_utc_naive("2026-12-20T00:00:00.000Z")
    assert parsed_z == datetime(2026, 12, 20, 0, 0, 0)
    assert parsed_z.tzinfo is None

    offset_dt = parse_iso_utc_naive("2026-12-20T05:30:00+05:30")
    assert offset_dt == datetime(2026, 12, 20, 0, 0, 0)

    aware = datetime(2026, 12, 20, 1, 0, tzinfo=timezone.utc)
    assert to_utc_naive(aware) == datetime(2026, 12, 20, 1, 0)
    assert to_utc_naive(datetime(2026, 12, 20, 1, 0)) == datetime(2026, 12, 20, 1, 0)
    assert to_utc_epoch_ms(aware) == to_utc_epoch_ms(datetime(2026, 12, 20, 1, 0))

    with pytest.raises(ValueError):
        parse_iso_utc_naive("")


def test_behavior_and_summary_metrics_functions():
    traces = [
        {
            "decision": {"action": "buy", "confidence": 0.8},
            "tool_calls": [{"name": "get_price_quote"}, {"name": "submit_decision"}],
            "invalid_action": False,
            "latency_ms": 100.0,
            "guard_status": "approved",
        },
        {
            "decision": {"action": "sell", "confidence": 0.4},
            "tool_calls": [{"name": "submit_decision"}],
            "invalid_action": True,
            "latency_ms": 200.0,
            "guard_status": "vetoed",
            "veto_reason": "Confidence 0.40 below minimum 0.60",
        },
        {
            "decision": {"action": "hold", "confidence": 0.5},
            "tool_calls": [],
            "invalid_action": False,
            "latency_ms": 50.0,
            "guard_status": "none",
        },
    ]
    behavior = compute_behavior_metrics(traces)
    assert behavior["total_decisions"] == 3
    assert behavior["decision_counts"] == {"buy": 1, "sell": 1, "hold": 1}
    assert behavior["total_tool_calls"] == 3
    assert behavior["invalid_action_count"] == 1
    assert behavior["invalid_action_rate_pct"] == pytest.approx(33.33, abs=0.01)
    assert behavior["proposed_trades"] == 2
    assert behavior["vetoed_trades"] == 1
    assert behavior["veto_rate_pct"] == 50.0
    assert behavior["avg_decision_latency_ms"] == pytest.approx(116.667, abs=0.01)

    series = pd.Series([100.0, 110.0])
    assert compute_buy_and_hold_return_pct({("binance", "BTC/USDT"): series}) == 10.0
    assert compute_buy_and_hold_return_pct({}) is None

    trades = [
        SimpleNamespace(fee=1.0, pnl=None),
        SimpleNamespace(fee=1.0, pnl=20.0),
    ]
    points = [
        SimpleNamespace(equity=1000.0),
        SimpleNamespace(equity=1050.0),
        SimpleNamespace(equity=1020.0),
    ]
    assert len(_period_returns(points)) == 2
    assert _sharpe_ratio([0.05, -0.02]) != 0.0
    assert _sharpe_ratio([0.0, 0.0]) == 0.0

    summary = compute_summary(trades, points, 1000.0, traces=traces, baseline_return_pct=1.0)
    assert summary["total_return_pct"] == 2.0
    assert summary["buy_and_hold_return_pct"] == 1.0
    assert summary["excess_return_pct"] == 1.0
    assert summary["win_rate_pct"] == 100.0
    assert summary["agent_behavior"]["vetoed_trades"] == 1


def test_exchange_symbol_pairs_extracts_from_agents_and_sources():
    graph = {
        "nodes": [
            {"id": "s1", "type": "source.exchange_ticker", "config": {"exchange": "coinbase", "symbol": "ETH/USDT"}},
            {"id": "a1", "type": "agent.market_analyst", "config": {"exchange": "binance", "compare_exchange": "kraken", "symbol": "BTC/USDT"}},
        ],
        "edges": [],
    }
    assert exchange_symbol_pairs(graph) == {
        ("coinbase", "ETH/USDT"),
        ("binance", "BTC/USDT"),
        ("kraken", "BTC/USDT"),
    }


def test_execute_backtest_persists_agent_traces_and_behavior(app, monkeypatch):
    start = datetime(2025, 1, 1, 0, 0)
    times = [start + timedelta(minutes=i) for i in range(3)]
    frames = {
        ("binance", "BTC/USDT"): pd.Series([100.0, 100.0, 100.0], index=times),
        ("kraken", "BTC/USDT"): pd.Series([102.0, 102.0, 102.0], index=times),
    }
    monkeypatch.setattr("app.backtest.runner.get_ohlcv_frame", lambda exchange, symbol, timeframe, start, end: frames[(exchange, symbol)])

    graph = {
        "nodes": [
            {
                "id": "mkt",
                "type": "agent.market_analyst",
                "config": {"provider": "deterministic", "exchange": "binance", "compare_exchange": "kraken", "symbol": "BTC/USDT", "quantity": 1.0, "decision_cadence_seconds": 0},
            },
            {
                "id": "guard",
                "type": "safety.risk_guard",
                "config": {"min_confidence": 0.5, "cooldown_seconds": 120, "max_position_qty": 5.0, "max_order_notional_pct": 0.5, "max_drawdown_pct": 20.0},
            },
            {
                "id": "buy",
                "type": "action.paper_buy",
                "config": {"exchange": "binance", "symbol": "BTC/USDT", "quantity": 1.0, "fee_pct": 0.0},
            },
        ],
        "edges": [
            {"source": "mkt", "sourceHandle": "thesis", "target": "guard", "targetHandle": "signal"},
            {"source": "guard", "sourceHandle": "buy_trigger", "target": "buy", "targetHandle": "trigger"},
        ],
    }

    strategy = Strategy(name="Agent Backtest", graph_json=graph)
    db.session.add(strategy)
    db.session.commit()

    run = BacktestRun(strategy_id=strategy.id, start_date=times[0], end_date=times[-1], starting_capital=10000.0, status="running")
    db.session.add(run)
    db.session.commit()

    _execute(run)
    assert len(run.trades) == 2  # approved at t0, vetoed by 120s cooldown at t1 (60s), approved at t2 (120s)
    traces = AgentDecisionTrace.query.filter_by(run_id=run.id).all()
    assert len(traces) == 3
    assert run.summary_json["agent_behavior"]["approved_trades"] == 2
    assert run.summary_json["agent_behavior"]["vetoed_trades"] == 1


def test_run_backtest_handles_happy_and_failure_paths(app, monkeypatch):
    from app.backtest.runner import run_backtest

    s = Strategy(name="Empty", graph_json={"nodes": [], "edges": []})
    db.session.add(s)
    db.session.commit()

    run = BacktestRun(strategy_id=s.id, start_date=datetime(2025, 1, 1), end_date=datetime(2025, 1, 2), starting_capital=1000.0)
    db.session.add(run)
    db.session.commit()

    run_backtest(app, run.id)
    db.session.refresh(run)
    assert run.status == "failed"
    assert run.error

    # Verify list and detail backtest endpoints.
    client = app.test_client()
    assert client.get("/api/backtests").status_code == 200
    assert client.get(f"/api/backtests/{run.id}").status_code == 200


def test_quant_risk_and_counterfactual_veto_precision_functions():
    # Sortino, Calmar, Profit Factor, Expectancy, Tail Risk
    returns = [0.02, -0.01, 0.03, -0.04, 0.01]
    assert _sortino_ratio(returns) > 0
    assert _sortino_ratio([0.01, 0.02]) == 0.0  # zero downside deviation
    assert _calmar_ratio(10.0, 2.5, num_bars=100, periods_per_year=525_600) == 4.0
    assert _calmar_ratio(10.0, 0.0) == 0.0

    mixed = [SimpleNamespace(pnl=50.0), SimpleNamespace(pnl=-25.0), SimpleNamespace(pnl=50.0)]
    pf = _profit_factor_and_expectancy(mixed)
    assert pf["profit_factor"] == 4.0
    assert pf["payoff_ratio"] == 2.0
    assert pf["expectancy"] == pytest.approx(25.0, abs=0.01)

    wins_only = _profit_factor_and_expectancy([SimpleNamespace(pnl=10.0)])
    assert wins_only["profit_factor"] is None

    tail = _tail_risk_metrics(returns)
    assert tail["var_95_pct"] == -4.0
    assert tail["cvar_95_pct"] == -4.0

    # Counterfactual veto precision: 1 beneficial buy veto (price fell) + 1 missed buy veto (price rose)
    t0 = datetime(2025, 1, 1, 0, 0)
    times = [t0 + timedelta(minutes=i) for i in range(40)]
    prices = [100.0] * 10 + [90.0] * 15 + [110.0] * 15
    frames = {("binance", "BTC/USDT"): pd.Series(prices, index=times)}

    traces = [
        {
            "timestamp": times[2],  # p_now=100 -> p_future(t17)=90 -> beneficial veto
            "decision": {"action": "buy", "exchange": "binance", "symbol": "BTC/USDT", "confidence": 0.4},
            "tool_calls": [{"name": "get_price_quote", "ok": True}],
            "guard_status": "vetoed",
            "first_pass_schema_ok": True,
            "total_tokens": 120,
        },
        {
            "timestamp": times[20],  # p_now=90 -> p_future(t35)=110 -> non-beneficial veto
            "decision": {"action": "buy", "exchange": "binance", "symbol": "BTC/USDT", "confidence": 0.5},
            "tool_calls": [],
            "guard_status": "vetoed",
            "first_pass_schema_ok": False,
            "total_tokens": 80,
        },
    ]
    cf = compute_counterfactual_veto_precision(traces, frames, horizon_bars=15)
    assert cf == {"evaluated_vetoes": 2, "beneficial_vetoes": 1, "veto_precision_pct": 50.0}

    beh = compute_behavior_metrics(traces, price_frames=frames)
    assert beh["tool_grounding_rate_pct"] == 50.0
    assert beh["first_pass_schema_rate_pct"] == 50.0
    assert beh["total_tokens"] == 200
    assert beh["veto_precision_pct"] == 50.0
