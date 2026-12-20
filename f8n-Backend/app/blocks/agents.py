from __future__ import annotations

from datetime import datetime

from app.agents.runner import run_tool_calling_agent

from .base import BaseBlock, BlockSpec, Port
from .registry import register_block

PROVIDER_ENUM = ["auto", "openrouter", "openai_compatible", "deterministic"]


def _cadence_allows(ctx, node_id: str | None, cadence_seconds: float) -> tuple[bool, dict | None]:
    """Check whether enough simulated/wall time elapsed since this node's last LLM call."""
    if not ctx or not node_id or cadence_seconds <= 0:
        return True, None
    get_state = getattr(ctx, "get_runtime_state", None)
    if not callable(get_state):
        return True, None
    state = get_state(f"agent_cadence:{node_id}")
    if not state:
        return True, None

    now_ts = getattr(ctx, "current_time", None)
    last_ts = state.get("last_time")
    if isinstance(now_ts, datetime) and isinstance(last_ts, datetime):
        elapsed = (now_ts - last_ts).total_seconds()
        if elapsed < cadence_seconds:
            return False, state.get("last_result")
    return True, None


def _save_cadence_state(ctx, node_id: str | None, result_payload: dict):
    if not ctx or not node_id:
        return
    set_state = getattr(ctx, "set_runtime_state", None)
    if callable(set_state):
        set_state(
            f"agent_cadence:{node_id}",
            {"last_time": getattr(ctx, "current_time", None), "last_result": result_payload},
        )


def _record_agent_trace(ctx, node_id: str, role: str, run_result):
    recorder = getattr(ctx, "record_trace", None)
    if callable(recorder):
        recorder(run_result.to_trace_dict(node_id=node_id, agent_role=role))


def _execute_agent_block(config: dict, inputs: dict, ctx, role: str) -> dict:
    node_id = getattr(ctx, "current_node_id", None) or role
    cadence = float(config.get("decision_cadence_seconds", 0) or 0)
    allowed, cached = _cadence_allows(ctx, node_id, cadence)
    if not allowed and cached is not None:
        # Hold outputs safely between LLM decision intervals so agents don't fire repeatedly on stale reasoning.
        hold_signal = {
            **cached["signal"],
            "action": "hold",
            "quantity": 0.0,
            "rationale": f"Cadence cooldown active ({cadence:.0f}s); holding.",
        }
        return {
            "signal": hold_signal,
            "thesis": hold_signal,
            "buy_trigger": False,
            "sell_trigger": False,
            "confidence": float(cached.get("confidence", 0.0)),
        }

    run_result = run_tool_calling_agent(config=config, inputs=inputs, ctx=ctx, role=role)
    _record_agent_trace(ctx, node_id=node_id, role=role, run_result=run_result)

    decision = run_result.decision
    action = decision.get("action", "hold")
    confidence = float(decision.get("confidence", 0.0) or 0.0)
    signal_payload = {
        **decision,
        "node_id": node_id,
        "role": role,
        "provider": run_result.provider,
        "model": run_result.model,
        "tool_calls": run_result.tool_calls,
        "invalid_action": run_result.invalid_action,
        "latency_ms": round(run_result.latency_ms, 3),
        "langsmith_run_id": run_result.langsmith_run_id,
        "langsmith_url": run_result.langsmith_url,
    }
    output = {
        "signal": signal_payload,
        "thesis": signal_payload,
        "buy_trigger": action == "buy",
        "sell_trigger": action == "sell",
        "confidence": confidence,
    }
    _save_cadence_state(ctx, node_id, output)
    return output


@register_block
class LLMTraderBlock(BaseBlock):
    spec = BlockSpec(
        type="agent.llm_trader",
        category="agent",
        label="LLM Trader Agent",
        description="Tool-calling LLM agent (OpenRouter / OpenAI-compatible / deterministic) that inspects market & portfolio state before proposing a trade.",
        config_schema={
            "type": "object",
            "properties": {
                "provider": {"type": "string", "enum": PROVIDER_ENUM, "default": "auto"},
                "model": {"type": "string", "default": "openai/gpt-4o-mini"},
                "exchange": {"type": "string", "default": "binance"},
                "symbol": {"type": "string", "default": "BTC/USDT"},
                "quantity": {"type": "number", "default": 0.01},
                "decision_cadence_seconds": {"type": "number", "default": 60},
                "require_tool_verification": {"type": "boolean", "default": True},
                "system_prompt": {
                    "type": "string",
                    "default": "Inspect prices and portfolio state using tools before submitting a buy, sell, or hold decision.",
                },
            },
            "required": ["exchange", "symbol", "quantity"],
        },
        inputs=[Port("signal_value", "Signal Value", "number")],
        outputs=[
            Port("signal", "Proposal", "object"),
            Port("buy_trigger", "Buy Trigger", "boolean"),
            Port("sell_trigger", "Sell Trigger", "boolean"),
            Port("confidence", "Confidence", "number"),
        ],
    )

    def execute(self, config, inputs, ctx):
        out = _execute_agent_block(config, inputs, ctx, role="trader")
        return {
            "signal": out["signal"],
            "buy_trigger": out["buy_trigger"],
            "sell_trigger": out["sell_trigger"],
            "confidence": out["confidence"],
        }


@register_block
class MarketAnalystBlock(BaseBlock):
    spec = BlockSpec(
        type="agent.market_analyst",
        category="agent",
        label="Market Analyst Agent",
        description="Specialist agent that calls price/spread tools across exchanges and emits a structured market thesis.",
        config_schema={
            "type": "object",
            "properties": {
                "provider": {"type": "string", "enum": PROVIDER_ENUM, "default": "auto"},
                "model": {"type": "string", "default": "openai/gpt-4o-mini"},
                "exchange": {"type": "string", "default": "binance"},
                "compare_exchange": {"type": "string", "default": "kraken"},
                "symbol": {"type": "string", "default": "BTC/USDT"},
                "quantity": {"type": "number", "default": 0.01},
                "spread_threshold": {"type": "number", "default": 0.4},
                "decision_cadence_seconds": {"type": "number", "default": 60},
            },
            "required": ["exchange", "compare_exchange", "symbol"],
        },
        inputs=[],
        outputs=[Port("thesis", "Market Thesis", "object"), Port("confidence", "Confidence", "number")],
    )

    def execute(self, config, inputs, ctx):
        out = _execute_agent_block(config, inputs, ctx, role="market_analyst")
        return {"thesis": out["thesis"], "confidence": out["confidence"]}


@register_block
class SentimentAnalystBlock(BaseBlock):
    spec = BlockSpec(
        type="agent.sentiment_analyst",
        category="agent",
        label="Sentiment Analyst Agent",
        description="Specialist agent that inspects Reddit & news sentiment via tools and emits a structured sentiment thesis.",
        config_schema={
            "type": "object",
            "properties": {
                "provider": {"type": "string", "enum": PROVIDER_ENUM, "default": "auto"},
                "model": {"type": "string", "default": "openai/gpt-4o-mini"},
                "ticker": {"type": "string", "default": "BTC-USD"},
                "exchange": {"type": "string", "default": "binance"},
                "symbol": {"type": "string", "default": "BTC/USDT"},
                "quantity": {"type": "number", "default": 0.01},
                "sentiment_threshold": {"type": "number", "default": 15},
                "decision_cadence_seconds": {"type": "number", "default": 300},
            },
            "required": ["ticker", "exchange", "symbol"],
        },
        inputs=[],
        outputs=[Port("thesis", "Sentiment Thesis", "object"), Port("confidence", "Confidence", "number")],
    )

    def execute(self, config, inputs, ctx):
        out = _execute_agent_block(config, inputs, ctx, role="sentiment_analyst")
        return {"thesis": out["thesis"], "confidence": out["confidence"]}


@register_block
class CoordinatorBlock(BaseBlock):
    spec = BlockSpec(
        type="agent.coordinator",
        category="agent",
        label="Coordinator Agent",
        description="Orchestrator agent that reconciles upstream Market & Sentiment theses with portfolio state before proposing an action.",
        config_schema={
            "type": "object",
            "properties": {
                "provider": {"type": "string", "enum": PROVIDER_ENUM, "default": "auto"},
                "model": {"type": "string", "default": "openai/gpt-4o-mini"},
                "exchange": {"type": "string", "default": "binance"},
                "symbol": {"type": "string", "default": "BTC/USDT"},
                "quantity": {"type": "number", "default": 0.01},
                "decision_cadence_seconds": {"type": "number", "default": 60},
                "require_tool_verification": {"type": "boolean", "default": True},
            },
            "required": ["exchange", "symbol", "quantity"],
        },
        inputs=[Port("thesis_a", "Thesis A", "object"), Port("thesis_b", "Thesis B", "object")],
        outputs=[
            Port("signal", "Proposal", "object"),
            Port("buy_trigger", "Buy Trigger", "boolean"),
            Port("sell_trigger", "Sell Trigger", "boolean"),
            Port("confidence", "Confidence", "number"),
        ],
    )

    def execute(self, config, inputs, ctx):
        out = _execute_agent_block(config, inputs, ctx, role="coordinator")
        return {
            "signal": out["signal"],
            "buy_trigger": out["buy_trigger"],
            "sell_trigger": out["sell_trigger"],
            "confidence": out["confidence"],
        }
