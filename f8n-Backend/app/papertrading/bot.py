"""The live counterpart to app/backtest/runner.py - same graph, same Portfolio
accounting, fed by LiveContext (live polls) instead of HistoricalContext (replay).

Binance is the only leg that can ever place a real order, and only ever against the
Binance **Testnet** (fake money). Every other exchange leg - and Binance itself if no
testnet keys are configured - is a simulated fill against the real live price. No code
path here can place a real-money order.
"""

import logging
import os
import threading
from datetime import datetime, timezone

from app.agents.observability import emit_trace_feedback
from app.execution.portfolio import Portfolio
from app.extensions import db, socketio
from app.graph.engine import GraphEngine
from app.graph.execution_context import LiveContext
from app.models.agent_trace import AgentDecisionTrace
from app.models.paper_trading import ActivityLogEntry, PaperEquityPoint, PaperSession, PaperTrade

logger = logging.getLogger(__name__)

POLL_INTERVAL_SECONDS = 5

_testnet_clients = {}
_testnet_lock = threading.Lock()


def _utc_now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def run_paper_session(app, session_id, stop_event):
    with app.app_context():
        session = db.session.get(PaperSession, session_id)
        if not session:
            return

        portfolio = Portfolio(session.starting_capital)
        engine = GraphEngine()
        runtime_state = {}

        def on_log(message, level="info"):
            _record_log(session_id, message, level)

        def on_guard_event(event, signal):
            socketio.emit(
                "guard_event",
                {
                    "timestamp": event["timestamp"].isoformat(),
                    "node_id": event["node_id"],
                    "status": event["status"],
                    "reason": event["reason"],
                    "action": signal.get("action") if isinstance(signal, dict) else None,
                },
                room=f"session_{session_id}",
            )

        try:
            while not stop_event.is_set():
                ctx = LiveContext(
                    session_id=session_id,
                    on_log=on_log,
                    portfolio=portfolio,
                    runtime_state=runtime_state,
                    on_guard_event=on_guard_event,
                )
                try:
                    signals = engine.run_tick(session.graph_json, ctx)
                    _persist_traces(session_id, ctx.traces)
                    for signal in signals:
                        _apply_signal(session_id, portfolio, signal, on_log, traces=ctx.traces)
                    _record_equity(session_id, portfolio.equity(ctx.get_price))

                    if ctx.halt_reason:
                        session = db.session.get(PaperSession, session_id)
                        if session:
                            session.status = "halted_by_guard"
                            session.error = ctx.halt_reason
                            session.stopped_at = _utc_now_naive()
                            db.session.commit()
                        on_log(f"Session halted by safety guard: {ctx.halt_reason}", "error")
                        socketio.emit(
                            "session_status",
                            {"status": "halted_by_guard", "error": ctx.halt_reason},
                            room=f"session_{session_id}",
                        )
                        return
                except Exception as exc:  # noqa: BLE001 - one bad tick shouldn't kill the session
                    logger.exception("Paper session %s tick failed", session_id)
                    on_log(f"Tick failed, will retry: {exc}", "warn")
                stop_event.wait(POLL_INTERVAL_SECONDS)
        except Exception as exc:  # noqa: BLE001
            session = db.session.get(PaperSession, session_id)
            if session:
                session.status = "error"
                session.error = str(exc)
                session.stopped_at = _utc_now_naive()
                db.session.commit()
            on_log(f"Session stopped due to error: {exc}", "error")
        else:
            session = db.session.get(PaperSession, session_id)
            if session and session.status == "running":
                session.status = "stopped"
                session.stopped_at = _utc_now_naive()
                db.session.commit()
                on_log("Session stopped", "info")


def _get_binance_testnet_client():
    import ccxt

    api_key = os.environ.get("BINANCE_TESTNET_API_KEY")
    secret = os.environ.get("BINANCE_TESTNET_SECRET")
    cache_key = (api_key, secret)
    with _testnet_lock:
        if cache_key not in _testnet_clients:
            client = ccxt.binance(
                {
                    "apiKey": api_key,
                    "secret": secret,
                    "enableRateLimit": True,
                }
            )
            client.set_sandbox_mode(True)
            _testnet_clients[cache_key] = client
        return _testnet_clients[cache_key]


def _apply_signal(session_id, portfolio, signal, on_log, traces=None):
    exchange, symbol = signal["exchange"], signal["symbol"]
    quantity, fee_pct, action = signal["quantity"], signal.get("fee_pct", 0.001), signal["action"]

    order_id, price, is_testnet_order = None, None, False

    if exchange == "binance" and os.environ.get("BINANCE_TESTNET_API_KEY"):
        try:
            client = _get_binance_testnet_client()
            order = client.create_order(symbol, "market", action, quantity)
            order_id = order.get("id")
            price = float(order.get("average") or order.get("price") or 0) or None
            is_testnet_order = True
        except Exception as exc:  # noqa: BLE001
            on_log(f"Binance testnet order failed, falling back to a simulated fill: {exc}", "warn")

    if price is None:
        from app.marketdata.ccxt_client import fetch_ticker_price

        price = fetch_ticker_price(exchange, symbol)

    result = (
        portfolio.apply_buy(exchange, symbol, price, quantity, fee_pct)
        if action == "buy"
        else portfolio.apply_sell(exchange, symbol, price, quantity, fee_pct)
    )
    if result is None:
        on_log(f"Skipped {action} {quantity} {symbol} on {exchange}: insufficient paper funds/position", "warn")
        return

    if result["pnl"] is not None and traces:
        for tr in reversed(traces):
            if tr.get("langsmith_run_id"):
                emit_trace_feedback(
                    tr["langsmith_run_id"],
                    {"realized_pnl_positive": 1.0 if result["pnl"] > 0 else 0.0},
                    comments={"realized_pnl_positive": f"PnL=${result['pnl']:.4f}"},
                )
                break

    _record_trade(session_id, symbol, action, exchange, price, quantity, result["fee"], is_testnet_order, order_id, result["pnl"])
    tag = "TESTNET" if is_testnet_order else "PAPER"
    on_log(f"{tag} {action.upper()} {quantity} {symbol} @ {price} on {exchange}", "trade")


def _record_trade(session_id, symbol, side, exchange, price, quantity, fee, is_testnet_order, order_id, pnl):
    trade = PaperTrade(
        session_id=session_id,
        timestamp=_utc_now_naive(),
        symbol=symbol,
        side=side,
        exchange=exchange,
        price=price,
        quantity=quantity,
        fee=fee,
        is_testnet_order=is_testnet_order,
        order_id=order_id,
        pnl=pnl,
    )
    db.session.add(trade)
    db.session.commit()
    socketio.emit("paper_trade", trade.to_dict(), room=f"session_{session_id}")


def _record_equity(session_id, equity):
    point = PaperEquityPoint(session_id=session_id, timestamp=_utc_now_naive(), equity=equity)
    db.session.add(point)
    db.session.commit()
    socketio.emit("paper_equity", point.to_dict(), room=f"session_{session_id}")


def _record_log(session_id, message, level):
    entry = ActivityLogEntry(session_id=session_id, timestamp=_utc_now_naive(), level=level, message=message)
    db.session.add(entry)
    db.session.commit()
    socketio.emit("paper_activity", entry.to_dict(), room=f"session_{session_id}")


def _persist_traces(session_id, traces):
    if not traces:
        return
    saved = []
    for tr in traces:
        row = AgentDecisionTrace(
            session_id=session_id,
            timestamp=tr["timestamp"] or _utc_now_naive(),
            node_id=tr["node_id"],
            agent_role=tr["agent_role"],
            provider=tr["provider"],
            model=tr["model"],
            tool_calls_json=tr.get("tool_calls", []),
            decision_json=tr.get("decision", {}),
            guard_status=tr.get("guard_status", "none"),
            veto_reason=tr.get("veto_reason"),
            invalid_action=bool(tr.get("invalid_action", False)),
            latency_ms=float(tr.get("latency_ms", 0.0)),
            langsmith_run_id=tr.get("langsmith_run_id"),
            langsmith_url=tr.get("langsmith_url"),
        )
        db.session.add(row)
        saved.append(row)
    db.session.commit()
    for row in saved:
        socketio.emit("agent_decision", row.to_dict(), room=f"session_{session_id}")
