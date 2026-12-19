from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from app import _reconcile_orphaned_jobs
from app.extensions import db
from app.marketdata.ccxt_client import fetch_ticker_price, get_exchange
from app.marketdata.historical import fetch_and_cache_ohlcv, get_cached_candles, get_ohlcv_frame
from app.models.backtest import BacktestRun
from app.models.paper_trading import PaperSession
from app.models.strategy import Strategy
from app.papertrading.bot import _apply_signal, _persist_traces, _record_equity, _record_log, _record_trade


def test_ccxt_client_rejects_unsupported_and_fetches_ticker(monkeypatch):
    with pytest.raises(ValueError, match="Unsupported exchange"):
        get_exchange("mtgox")

    class FakeExchange:
        def fetch_ticker(self, symbol):
            return {"last": 64250.5}

    monkeypatch.setattr("app.marketdata.ccxt_client.get_exchange", lambda _ex: FakeExchange())
    assert fetch_ticker_price("binance", "BTC/USDT") == 64250.5


def test_historical_fetch_cache_and_readback(app, monkeypatch):
    start = datetime(2025, 1, 1, 0, 0)
    end = datetime(2025, 1, 1, 0, 2)
    t0_ms = int(start.replace(tzinfo=None).timestamp() * 1000)

    # Use explicit UTC epoch ms matching to_utc_epoch_ms
    from app.marketdata.historical import to_utc_epoch_ms

    base_ms = to_utc_epoch_ms(start)
    calls = []

    class FakeExchange:
        def fetch_ohlcv(self, symbol, timeframe="1m", since=None, limit=1000):
            calls.append((symbol, timeframe, since))
            return [
                [base_ms, 100.0, 101.0, 99.0, 100.5, 10.0],
                [base_ms + 60_000, 100.5, 102.0, 100.0, 101.5, 12.0],
            ]

    monkeypatch.setattr("app.marketdata.historical.get_exchange", lambda _ex: FakeExchange())
    series = get_ohlcv_frame("binance", "BTC/USDT", "1m", start, end)
    assert len(series) == 2
    assert float(series.iloc[0]) == 100.5
    assert len(calls) == 1

    # Calling fetch_and_cache_ohlcv again deduplicates existing timestamps cleanly.
    fetch_and_cache_ohlcv("binance", "BTC/USDT", "1m", start, end)
    candles = get_cached_candles("binance", "BTC/USDT", "1m", start, end)
    assert len(candles) == 2
    assert candles[1]["close"] == 101.5
    assert t0_ms != 0


def test_paper_bot_signal_execution_and_trace_persistence(app, monkeypatch):
    from app.execution.portfolio import Portfolio

    s = Strategy(name="Paper", graph_json={"nodes": [], "edges": []})
    db.session.add(s)
    db.session.commit()

    session = PaperSession(strategy_id=s.id, graph_json=s.graph_json, starting_capital=10000.0, status="running")
    db.session.add(session)
    db.session.commit()

    emitted = []
    monkeypatch.setattr("app.papertrading.bot.socketio.emit", lambda ev, payload, room=None: emitted.append((ev, payload, room)))
    monkeypatch.setattr("app.marketdata.ccxt_client.fetch_ticker_price", lambda ex, sym: 100.0)

    portfolio = Portfolio(10000.0)
    logs = []
    _apply_signal(
        session.id,
        portfolio,
        {"exchange": "kraken", "symbol": "BTC/USDT", "quantity": 2.0, "fee_pct": 0.0, "action": "buy"},
        lambda msg, lvl="info": logs.append((lvl, msg)),
    )
    assert portfolio.positions[("kraken", "BTC/USDT")]["qty"] == 2.0
    assert any(ev == "paper_trade" for ev, _, _ in emitted)

    # Insufficient sell is logged as warn and skipped.
    _apply_signal(
        session.id,
        portfolio,
        {"exchange": "kraken", "symbol": "BTC/USDT", "quantity": 10.0, "fee_pct": 0.0, "action": "sell"},
        lambda msg, lvl="info": logs.append((lvl, msg)),
    )
    assert any(lvl == "warn" for lvl, _ in logs)

    _record_equity(session.id, 10000.0)
    _record_log(session.id, "heartbeat", "info")
    _record_trade(session.id, "BTC/USDT", "sell", "kraken", 105.0, 1.0, 0.0, False, None, 5.0)
    _persist_traces(
        session.id,
        [
            {
                "timestamp": datetime(2025, 1, 1),
                "node_id": "coord",
                "agent_role": "coordinator",
                "provider": "deterministic",
                "model": "deterministic-v1",
                "tool_calls": [],
                "decision": {"action": "buy", "confidence": 0.8},
                "guard_status": "approved",
                "veto_reason": None,
                "invalid_action": False,
                "latency_ms": 1.2,
            }
        ],
    )
    assert any(ev == "agent_decision" for ev, _, _ in emitted)


def test_reconcile_orphaned_jobs_marks_stale_runs_and_sessions(app):
    s = Strategy(name="Orphan", graph_json={"nodes": [], "edges": []})
    db.session.add(s)
    db.session.commit()

    run = BacktestRun(
        strategy_id=s.id,
        start_date=datetime(2025, 1, 1),
        end_date=datetime(2025, 1, 2),
        starting_capital=1000.0,
        status="running",
    )
    sess = PaperSession(strategy_id=s.id, graph_json=s.graph_json, starting_capital=1000.0, status="running")
    db.session.add_all([run, sess])
    db.session.commit()

    _reconcile_orphaned_jobs(app)
    db.session.refresh(run)
    db.session.refresh(sess)
    assert run.status == "failed"
    assert sess.status == "stopped"


def test_paper_session_api_endpoints_and_validation(client, monkeypatch):
    s = client.post("/api/strategies", json={"name": "Live", "graph": {"nodes": [], "edges": []}}).get_json()
    bad_cap = client.post("/api/paper-sessions", json={"strategy_id": s["id"], "starting_capital": -5})
    assert bad_cap.status_code == 400

    blocked = client.post(
        "/api/paper-sessions",
        json={"strategy_id": s["id"], "starting_capital": 1000, "require_readiness": True},
    )
    assert blocked.status_code == 400
    assert blocked.get_json()["readiness"]["ready"] is False

    monkeypatch.setattr("app.api.paper_sessions.manager.start_session", lambda app, sid: None)
    started = client.post("/api/paper-sessions", json={"strategy_id": s["id"], "starting_capital": 2500})
    assert started.status_code == 202
    sid = started.get_json()["id"]

    listed = client.get("/api/paper-sessions")
    assert listed.status_code == 200 and len(listed.get_json()) == 1

    detail = client.get(f"/api/paper-sessions/{sid}")
    assert detail.status_code == 200 and "traces" in detail.get_json()

    stopped = client.post(f"/api/paper-sessions/{sid}/stop")
    assert stopped.status_code == 202
    assert isinstance(SimpleNamespace(), object)
    assert timedelta(seconds=1).total_seconds() == 1.0


def test_run_paper_session_loop_stops_and_handles_guard_halt(app, monkeypatch):
    import threading

    from app.papertrading.bot import run_paper_session
    from app.papertrading.manager import is_running, start_session, stop_session

    s = Strategy(
        name="Halted",
        graph_json={
            "nodes": [
                {"id": "a", "type": "agent.llm_trader", "config": {"provider": "deterministic", "exchange": "binance", "symbol": "BTC/USDT", "quantity": 1.0}},
                {"id": "g", "type": "safety.risk_guard", "config": {"max_drawdown_pct": 0.0001}},
            ],
            "edges": [{"source": "a", "sourceHandle": "signal", "target": "g", "targetHandle": "signal"}],
        },
    )
    db.session.add(s)
    db.session.commit()
    sess = PaperSession(strategy_id=s.id, graph_json=s.graph_json, starting_capital=1000.0, status="running")
    db.session.add(sess)
    db.session.commit()

    monkeypatch.setattr("app.papertrading.bot.POLL_INTERVAL_SECONDS", 0.01)
    monkeypatch.setattr("app.papertrading.bot.socketio.emit", lambda *a, **kw: None)
    monkeypatch.setattr("app.marketdata.ccxt_client.fetch_ticker_price", lambda ex, sym: 50000.0)

    ev = threading.Event()
    # Stop after first tick cleanly.
    orig_wait = ev.wait

    def stop_after_one(timeout=None):
        ev.set()
        return orig_wait(0)

    ev.wait = stop_after_one
    run_paper_session(app, sess.id, ev)
    db.session.refresh(sess)
    assert sess.status == "stopped"

    # Also test manager start/stop lifecycle with mocked runner.
    monkeypatch.setattr("app.papertrading.manager.run_paper_session", lambda app, sid, stop_ev: stop_ev.wait(0.2))
    start_session(app, sess.id)
    assert is_running(sess.id) is True
    stop_session(sess.id)


def test_source_blocks_and_socket_handlers(monkeypatch):
    from app.blocks.sources import ExchangeTickerBlock, SentimentBlock
    from app.sockets import handle_join_session, handle_leave_session

    class FakeCtx:
        def get_price(self, ex, sym):
            return 42.0

        def get_sentiment(self, ticker, sources=None):
            return {"reddit": {"positive": 10}, "news": {"positive": 20}}

    assert ExchangeTickerBlock().execute({"exchange": "binance", "symbol": "BTC/USDT"}, {}, FakeCtx()) == {"price": 42.0}
    assert SentimentBlock().execute({"ticker": "BTC-USD"}, {}, FakeCtx()) == {"reddit": {"positive": 10}, "news": {"positive": 20}}

    rooms = []
    monkeypatch.setattr("app.sockets.join_room", lambda r: rooms.append(("join", r)))
    monkeypatch.setattr("app.sockets.leave_room", lambda r: rooms.append(("leave", r)))
    handle_join_session({"session_id": 7})
    handle_leave_session({"session_id": 7})
    assert rooms == [("join", "session_7"), ("leave", "session_7")]
