from __future__ import annotations

from datetime import datetime

from app.agents.observability import emit_trace_feedback, trace_span

from .base import BaseBlock, BlockSpec, Port
from .registry import register_block


def check_confidence(confidence: float, min_confidence: float) -> str | None:
    if confidence < min_confidence:
        return f"Confidence {confidence:.2f} below minimum {min_confidence:.2f}"
    return None


def check_cooldown(last_trade_time: datetime | None, current_time: datetime | None, cooldown_seconds: float) -> str | None:
    if cooldown_seconds <= 0 or last_trade_time is None or current_time is None:
        return None
    elapsed = (current_time - last_trade_time).total_seconds()
    if elapsed < cooldown_seconds:
        return f"Cooldown active ({elapsed:.1f}s < {cooldown_seconds:.1f}s)"
    return None


def check_position_cap(
    action: str,
    current_qty: float,
    order_qty: float,
    max_position_qty: float,
) -> str | None:
    if action != "buy" or max_position_qty <= 0:
        return None
    if current_qty + order_qty > max_position_qty:
        return f"Position cap exceeded ({current_qty + order_qty:.4f} > {max_position_qty:.4f})"
    return None


def check_notional_cap(
    action: str,
    order_notional: float,
    equity: float,
    max_order_notional_pct: float,
) -> str | None:
    if action != "buy" or max_order_notional_pct <= 0 or equity <= 0:
        return None
    max_notional = equity * max_order_notional_pct
    if order_notional > max_notional:
        return f"Order notional ${order_notional:.2f} exceeds {max_order_notional_pct * 100:.1f}% equity cap (${max_notional:.2f})"
    return None


def check_drawdown_breaker(
    peak_equity: float,
    current_equity: float,
    max_drawdown_pct: float,
) -> str | None:
    if max_drawdown_pct <= 0 or peak_equity <= 0:
        return None
    drawdown_pct = (peak_equity - current_equity) / peak_equity * 100.0
    if drawdown_pct >= max_drawdown_pct:
        return f"Drawdown circuit breaker tripped ({drawdown_pct:.2f}% >= {max_drawdown_pct:.2f}%)"
    return None


def _get_runtime(ctx, key: str, default=None):
    getter = getattr(ctx, "get_runtime_state", None)
    return getter(key, default) if callable(getter) else default


def _set_runtime(ctx, key: str, value):
    setter = getattr(ctx, "set_runtime_state", None)
    if callable(setter):
        setter(key, value)


def _record_guard(ctx, node_id: str | None, status: str, reason: str | None, signal: dict):
    recorder = getattr(ctx, "record_guard_event", None)
    if callable(recorder):
        recorder(node_id=node_id or "safety.risk_guard", status=status, reason=reason, signal=signal)


@register_block
class RiskGuardBlock(BaseBlock):
    """Safety envelope for autonomous trading agents: enforces confidence, cooldown,
    position cap, notional cap, and drawdown circuit-breaker invariants."""

    spec = BlockSpec(
        type="safety.risk_guard",
        category="safety",
        label="Risk Guard",
        description="Safety envelope that vetoes agent proposals violating confidence, cooldown, position cap, or drawdown circuit-breaker limits.",
        config_schema={
            "type": "object",
            "properties": {
                "min_confidence": {"type": "number", "default": 0.6},
                "cooldown_seconds": {"type": "number", "default": 60},
                "max_position_qty": {"type": "number", "default": 0.1},
                "max_order_notional_pct": {"type": "number", "default": 0.25},
                "max_drawdown_pct": {"type": "number", "default": 10.0},
            },
        },
        inputs=[Port("signal", "Proposal", "object")],
        outputs=[
            Port("buy_trigger", "Safe Buy", "boolean"),
            Port("sell_trigger", "Safe Sell", "boolean"),
            Port("vetoed", "Vetoed", "boolean"),
        ],
    )

    def execute(self, config, inputs, ctx):
        signal = inputs.get("signal")
        if not isinstance(signal, dict):
            return {"buy_trigger": False, "sell_trigger": False, "vetoed": False}

        action = signal.get("action", "hold")
        if action not in ("buy", "sell"):
            return {"buy_trigger": False, "sell_trigger": False, "vetoed": False}

        node_id = getattr(ctx, "current_node_id", None) or "safety.risk_guard"
        current_time = getattr(ctx, "current_time", None)
        portfolio = getattr(ctx, "portfolio", None)

        exchange = signal.get("exchange", "binance")
        symbol = signal.get("symbol", "BTC/USDT")
        qty = float(signal.get("quantity", 0.0) or 0.0)
        confidence = float(signal.get("confidence", 0.0) or 0.0)

        current_qty = 0.0
        equity = 0.0
        if portfolio is not None:
            pos = portfolio.positions.get((exchange, symbol))
            current_qty = float(pos["qty"]) if pos else 0.0
            equity = float(portfolio.equity(ctx.get_price)) if hasattr(ctx, "get_price") else float(portfolio.cash)

        peak_key = f"guard_peak:{node_id}"
        peak_equity = float(_get_runtime(ctx, peak_key, equity) or equity)
        if equity > peak_equity:
            peak_equity = equity
        if equity > 0:
            _set_runtime(ctx, peak_key, peak_equity)

        price = None
        if ctx is not None and hasattr(ctx, "get_price"):
            price = ctx.get_price(exchange, symbol)
        order_notional = (float(price) * qty) if price is not None else 0.0

        last_trade_key = f"guard_last_trade:{node_id}"
        last_trade_time = _get_runtime(ctx, last_trade_key, None)

        with trace_span(
            name="safety.risk_guard",
            run_type="tool",
            inputs={"action": action, "symbol": symbol, "qty": qty, "confidence": confidence},
        ) as guard_span:
            reason = (
                check_drawdown_breaker(peak_equity, equity, float(config.get("max_drawdown_pct", 10.0)))
                or check_confidence(confidence, float(config.get("min_confidence", 0.6)))
                or check_cooldown(last_trade_time, current_time, float(config.get("cooldown_seconds", 60)))
                or check_position_cap(action, current_qty, qty, float(config.get("max_position_qty", 0.1)))
                or check_notional_cap(action, order_notional, equity, float(config.get("max_order_notional_pct", 0.25)))
            )

            upstream_ls_run_id = signal.get("langsmith_run_id")
            if reason:
                guard_span.set_outputs({"status": "vetoed", "reason": reason})
                emit_trace_feedback(
                    upstream_ls_run_id,
                    {"guard_outcome": 0.0},
                    comments={"guard_outcome": reason},
                )
                _record_guard(ctx, node_id, "vetoed", reason, signal)
                if "circuit breaker" in reason.lower():
                    halt_fn = getattr(ctx, "request_halt", None)
                    if callable(halt_fn):
                        halt_fn(reason)
                if ctx is not None and hasattr(ctx, "log"):
                    ctx.log(f"Risk Guard VETOED {action.upper()} {qty} {symbol}: {reason}", "warn")
                return {"buy_trigger": False, "sell_trigger": False, "vetoed": True}

            guard_span.set_outputs({"status": "approved"})
            emit_trace_feedback(upstream_ls_run_id, {"guard_outcome": 1.0})
            _set_runtime(ctx, last_trade_key, current_time)
            _record_guard(ctx, node_id, "approved", None, signal)
            return {
                "buy_trigger": action == "buy",
                "sell_trigger": action == "sell",
                "vetoed": False,
            }


@register_block
class CooldownBlock(BaseBlock):
    """Rate-limits any boolean trigger so it fires at most once per cooldown window."""

    spec = BlockSpec(
        type="safety.cooldown",
        category="safety",
        label="Cooldown",
        description="Prevents a boolean trigger from firing more than once within cooldown_seconds.",
        config_schema={
            "type": "object",
            "properties": {"cooldown_seconds": {"type": "number", "default": 60}},
            "required": ["cooldown_seconds"],
        },
        inputs=[Port("trigger", "Trigger", "boolean")],
        outputs=[Port("allowed", "Allowed", "boolean")],
    )

    def execute(self, config, inputs, ctx):
        if not inputs.get("trigger"):
            return {"allowed": False}
        node_id = getattr(ctx, "current_node_id", None) or "safety.cooldown"
        current_time = getattr(ctx, "current_time", None)
        state_key = f"cooldown_last:{node_id}"
        last_time = _get_runtime(ctx, state_key, None)
        cooldown = float(config.get("cooldown_seconds", 60))
        if check_cooldown(last_time, current_time, cooldown) is not None:
            return {"allowed": False}
        _set_runtime(ctx, state_key, current_time)
        return {"allowed": True}
