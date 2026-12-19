from datetime import datetime, timedelta
from types import SimpleNamespace

import pandas as pd

from app.agents.runner import run_tool_calling_agent
from app.execution.portfolio import Portfolio
from app.graph.engine import GraphEngine, validate_graph
from app.graph.execution_context import HistoricalContext


class FakeSDKFactory:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0

    def __call__(self, _cfg):
        factory = self

        class FakeCompletions:
            def create(self, **kwargs):
                idx = min(factory.calls, len(factory._responses) - 1)
                factory.calls += 1
                return factory._responses[idx]

        return SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))


def _sdk_tool_response(calls):
    return SimpleNamespace(
        model="anthropic/claude-3.5-sonnet",
        usage=None,
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content=None,
                    tool_calls=[
                        SimpleNamespace(
                            id=f"c_{i}",
                            function=SimpleNamespace(name=name, arguments=args),
                        )
                        for i, (name, args) in enumerate(calls)
                    ],
                )
            )
        ],
    )


def test_run_tool_calling_agent_with_mocked_openrouter_loop():
    start = datetime(2025, 1, 1)
    ctx = HistoricalContext(
        price_frames={
            ("binance", "BTC/USDT"): pd.Series([100.0], index=[start]),
            ("kraken", "BTC/USDT"): pd.Series([102.0], index=[start]),
        },
        portfolio=Portfolio(10000.0),
    )
    ctx.advance_to(start)

    factory = FakeSDKFactory(
        [
            _sdk_tool_response([("get_spread", '{"exchange_a": "binance", "exchange_b": "kraken", "symbol": "BTC/USDT"}')]),
            _sdk_tool_response(
                [
                    (
                        "submit_decision",
                        '{"action": "buy", "exchange": "binance", "symbol": "BTC/USDT", "quantity": 0.05, "confidence": 0.88, "rationale": "2% arbitrage spread observed"}',
                    )
                ]
            ),
        ]
    )

    result = run_tool_calling_agent(
        config={"provider": "openrouter", "openrouter_api_key": "placeholder", "model": "anthropic/claude-3.5-sonnet"},
        inputs={},
        ctx=ctx,
        role="trader",
        client_factory=factory,
    )
    assert result.invalid_action is False
    assert result.decision["action"] == "buy"
    assert result.decision["confidence"] == 0.88
    assert len(result.tool_calls) == 2


def test_run_tool_calling_agent_handles_exhausted_steps_safely():
    start = datetime(2025, 1, 1)
    ctx = HistoricalContext(price_frames={("binance", "BTC/USDT"): pd.Series([100.0], index=[start])})
    ctx.advance_to(start)

    no_tool_resp = SimpleNamespace(
        model="gpt-4o-mini",
        usage=None,
        choices=[SimpleNamespace(message=SimpleNamespace(content="Just chatting", tool_calls=[]))],
    )
    factory = FakeSDKFactory([no_tool_resp, no_tool_resp])

    result = run_tool_calling_agent(
        config={"provider": "openai_compatible", "api_key": "k", "max_tool_steps": 2},
        inputs={},
        ctx=ctx,
        client_factory=factory,
    )
    assert result.invalid_action is True
    assert result.decision["action"] == "hold"


def test_multi_agent_orchestration_with_risk_guard_and_cadence():
    start = datetime(2025, 1, 1)
    t1 = start + timedelta(seconds=30)
    t2 = start + timedelta(seconds=90)
    times = [start, t1, t2]

    portfolio = Portfolio(10000.0)
    ctx = HistoricalContext(
        price_frames={
            ("binance", "BTC/USDT"): pd.Series([100.0, 100.0, 100.0], index=times),
            ("kraken", "BTC/USDT"): pd.Series([102.0, 102.0, 102.0], index=times),
        },
        sentiment_snapshots={
            "BTC-USD": [(start, {"reddit": {"positive": 80, "negative": 5, "neutral": 15}, "news": {"positive": 80, "negative": 5, "neutral": 15}})]
        },
        portfolio=portfolio,
    )

    graph = {
        "nodes": [
            {
                "id": "mkt",
                "type": "agent.market_analyst",
                "config": {"provider": "deterministic", "exchange": "binance", "compare_exchange": "kraken", "symbol": "BTC/USDT", "quantity": 1.0, "decision_cadence_seconds": 60},
            },
            {
                "id": "sent",
                "type": "agent.sentiment_analyst",
                "config": {"provider": "deterministic", "ticker": "BTC-USD", "exchange": "binance", "symbol": "BTC/USDT", "quantity": 1.0, "decision_cadence_seconds": 60},
            },
            {
                "id": "coord",
                "type": "agent.coordinator",
                "config": {"provider": "deterministic", "exchange": "binance", "symbol": "BTC/USDT", "quantity": 1.0, "decision_cadence_seconds": 60},
            },
            {
                "id": "guard",
                "type": "safety.risk_guard",
                "config": {"min_confidence": 0.5, "cooldown_seconds": 60, "max_position_qty": 5.0, "max_order_notional_pct": 0.5, "max_drawdown_pct": 20.0},
            },
            {
                "id": "buy",
                "type": "action.paper_buy",
                "config": {"exchange": "binance", "symbol": "BTC/USDT", "quantity": 1.0, "fee_pct": 0.001},
            },
        ],
        "edges": [
            {"source": "mkt", "sourceHandle": "thesis", "target": "coord", "targetHandle": "thesis_a"},
            {"source": "sent", "sourceHandle": "thesis", "target": "coord", "targetHandle": "thesis_b"},
            {"source": "coord", "sourceHandle": "signal", "target": "guard", "targetHandle": "signal"},
            {"source": "guard", "sourceHandle": "buy_trigger", "target": "buy", "targetHandle": "trigger"},
        ],
    }

    assert validate_graph(graph) == []
    engine = GraphEngine()

    ctx.advance_to(start)
    signals_t0 = engine.run_tick(graph, ctx)
    assert len(signals_t0) == 1
    assert signals_t0[0]["action"] == "buy"
    assert len(ctx.traces) == 3  # mkt + sent + coord
    assert ctx.traces[-1]["guard_status"] == "approved"

    # t1 is 30s later (< 60s cadence): agents hold without burning extra decisions.
    ctx.advance_to(t1)
    signals_t1 = engine.run_tick(graph, ctx)
    assert signals_t1 == []

    # t2 is 90s after start (>= 60s cadence): agents re-evaluate and fire again.
    ctx.advance_to(t2)
    signals_t2 = engine.run_tick(graph, ctx)
    assert len(signals_t2) == 1
