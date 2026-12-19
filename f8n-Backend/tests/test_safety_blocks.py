from datetime import datetime, timedelta

import pandas as pd

from app.blocks.safety import (
    CooldownBlock,
    RiskGuardBlock,
    check_confidence,
    check_cooldown,
    check_drawdown_breaker,
    check_notional_cap,
    check_position_cap,
)
from app.execution.portfolio import Portfolio
from app.graph.execution_context import HistoricalContext


def test_safety_helper_functions_and_boundaries():
    assert check_confidence(0.6, 0.6) is None
    assert check_confidence(0.59, 0.6) is not None

    t0 = datetime(2025, 1, 1, 0, 0, 0)
    assert check_cooldown(None, t0, 60) is None
    assert check_cooldown(t0, t0, 0) is None
    assert check_cooldown(t0, t0, -1) is None
    assert check_cooldown(t0, t0 + timedelta(seconds=60), 60) is None
    assert check_cooldown(t0, t0 + timedelta(seconds=59), 60) is not None

    assert check_position_cap("buy", 0.05, 0.05, 0.1) is None
    assert check_position_cap("buy", 0.05, 0.06, 0.1) is not None
    assert check_position_cap("sell", 0.5, 0.5, 0.1) is None

    assert check_notional_cap("buy", 2500.0, 10000.0, 0.25) is None
    assert check_notional_cap("buy", 2501.0, 10000.0, 0.25) is not None
    assert check_notional_cap("sell", 5000.0, 10000.0, 0.25) is None

    assert check_drawdown_breaker(10000.0, 9001.0, 10.0) is None
    assert check_drawdown_breaker(10000.0, 9000.0, 10.0) is not None


def test_risk_guard_block_approves_vetoes_and_trips_circuit_breaker():
    t0 = datetime(2025, 1, 1, 0, 0, 0)
    t1 = t0 + timedelta(seconds=10)
    t2 = t0 + timedelta(seconds=120)
    times = [t0, t1, t2]

    portfolio = Portfolio(10000.0)
    ctx = HistoricalContext(
        price_frames={("binance", "BTC/USDT"): pd.Series([1000.0, 1000.0, 1000.0], index=times)},
        portfolio=portfolio,
    )
    guard = RiskGuardBlock()
    cfg = {
        "min_confidence": 0.6,
        "cooldown_seconds": 60,
        "max_position_qty": 2.0,
        "max_order_notional_pct": 0.25,
        "max_drawdown_pct": 10.0,
    }

    # Hold signal is a safe no-op.
    assert guard.execute(cfg, {"signal": {"action": "hold"}}, ctx) == {
        "buy_trigger": False,
        "sell_trigger": False,
        "vetoed": False,
    }

    # Low confidence vetoed.
    ctx.advance_to(t0)
    res_low = guard.execute(
        cfg,
        {"signal": {"node_id": "n1", "action": "buy", "exchange": "binance", "symbol": "BTC/USDT", "quantity": 1.0, "confidence": 0.4}},
        ctx,
    )
    assert res_low == {"buy_trigger": False, "sell_trigger": False, "vetoed": True}

    # Valid proposal approved ($1000 <= $2500 notional cap, qty 1.0 <= 2.0).
    res_ok = guard.execute(
        cfg,
        {"signal": {"node_id": "n1", "action": "buy", "exchange": "binance", "symbol": "BTC/USDT", "quantity": 1.0, "confidence": 0.85}},
        ctx,
    )
    assert res_ok == {"buy_trigger": True, "sell_trigger": False, "vetoed": False}

    # Cooldown vetoed at t1 (10s < 60s).
    ctx.advance_to(t1)
    res_cd = guard.execute(
        cfg,
        {"signal": {"node_id": "n1", "action": "buy", "exchange": "binance", "symbol": "BTC/USDT", "quantity": 1.0, "confidence": 0.85}},
        ctx,
    )
    assert res_cd == {"buy_trigger": False, "sell_trigger": False, "vetoed": True}

    # Drawdown circuit breaker halts session when equity drops >= 10% below peak.
    ctx.advance_to(t2)
    portfolio.cash = 8500.0
    res_dd = guard.execute(
        cfg,
        {"signal": {"node_id": "n1", "action": "buy", "exchange": "binance", "symbol": "BTC/USDT", "quantity": 1.0, "confidence": 0.9}},
        ctx,
    )
    assert res_dd["vetoed"] is True
    assert ctx.halt_reason is not None and "circuit breaker" in ctx.halt_reason.lower()


def test_cooldown_block_rate_limits_triggers():
    t0 = datetime(2025, 1, 1, 0, 0, 0)
    t1 = t0 + timedelta(seconds=30)
    t2 = t0 + timedelta(seconds=61)
    ctx = HistoricalContext(price_frames={})
    block = CooldownBlock()
    cfg = {"cooldown_seconds": 60}

    ctx.advance_to(t0)
    assert block.execute(cfg, {"trigger": False}, ctx) == {"allowed": False}
    assert block.execute(cfg, {"trigger": True}, ctx) == {"allowed": True}

    ctx.advance_to(t1)
    assert block.execute(cfg, {"trigger": True}, ctx) == {"allowed": False}

    ctx.advance_to(t2)
    assert block.execute(cfg, {"trigger": True}, ctx) == {"allowed": True}
