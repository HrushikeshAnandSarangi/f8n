"""Agent tool-calling runner shared by single LLM trader and multi-agent orchestrator blocks."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from .llm_client import LLMClient, LLMConfig, resolve_llm_config
from .observability import emit_trace_feedback, trace_span
from .tools import TOOL_SCHEMAS, AgentToolbox


@dataclass
class AgentRunResult:
    decision: dict[str, Any]
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    provider: str = "deterministic"
    model: str = "deterministic-v1"
    invalid_action: bool = False
    error: str | None = None
    latency_ms: float = 0.0
    total_tokens: int = 0
    first_pass_schema_ok: bool = True
    langsmith_run_id: str | None = None
    langsmith_url: str | None = None

    def to_trace_dict(self, node_id: str, agent_role: str) -> dict[str, Any]:
        return {
            "node_id": node_id,
            "agent_role": agent_role,
            "provider": self.provider,
            "model": self.model,
            "tool_calls": self.tool_calls,
            "decision": self.decision,
            "invalid_action": self.invalid_action,
            "error": self.error,
            "latency_ms": round(self.latency_ms, 3),
            "total_tokens": self.total_tokens,
            "first_pass_schema_ok": self.first_pass_schema_ok,
            "langsmith_run_id": self.langsmith_run_id,
            "langsmith_url": self.langsmith_url,
        }


def _default_hold_decision(exchange: str, symbol: str, rationale: str) -> dict[str, Any]:
    return {
        "action": "hold",
        "exchange": exchange,
        "symbol": symbol,
        "quantity": 0.0,
        "confidence": 0.0,
        "rationale": rationale,
    }


def _ticker_for_symbol(symbol: str) -> str:
    base = symbol.split("/")[0].split("-")[0].upper()
    return f"{base}-USD"


def _run_deterministic_agent(
    config: Mapping[str, Any],
    inputs: Mapping[str, Any],
    toolbox: AgentToolbox,
    role: str,
) -> dict[str, Any]:
    """Deterministic tool-calling agent for zero-key runs, CI, and reproducible tests."""
    exchange = str(config.get("exchange") or "binance")
    compare_exchange = str(config.get("compare_exchange") or "kraken")
    symbol = str(config.get("symbol") or "BTC/USDT")
    quantity = float(config.get("quantity") or 0.01)
    ticker = str(config.get("ticker") or _ticker_for_symbol(symbol))

    price_res = toolbox.execute_tool("get_price_quote", {"exchange": exchange, "symbol": symbol})
    portfolio_res = toolbox.execute_tool("get_portfolio_state", {})

    if role == "market_analyst":
        spread_res = toolbox.execute_tool(
            "get_spread", {"exchange_a": exchange, "exchange_b": compare_exchange, "symbol": symbol}
        )
        spread = spread_res.get("spread_pct")
        if spread is not None and spread >= float(config.get("spread_threshold", 0.4)):
            action, conf = "buy", min(0.95, 0.55 + abs(spread) * 0.2)
            rationale = f"Positive spread {spread:.3f}% between {exchange} and {compare_exchange}."
        elif spread is not None and spread <= -float(config.get("spread_threshold", 0.4)):
            action, conf = "sell", min(0.9, 0.55 + abs(spread) * 0.2)
            rationale = f"Negative spread {spread:.3f}% between {exchange} and {compare_exchange}."
        else:
            action, conf = "hold", 0.4
            rationale = f"Spread within neutral band ({spread}); holding."
    elif role == "sentiment_analyst":
        sent_res = toolbox.execute_tool("get_sentiment", {"ticker": ticker})
        sent = sent_res.get("sentiment") or {}
        news = sent.get("news") or {}
        reddit = sent.get("reddit") or {}
        score = ((news.get("positive", 0) - news.get("negative", 0)) + (reddit.get("positive", 0) - reddit.get("negative", 0))) / 2.0
        min_score = float(config.get("sentiment_threshold", 15.0))
        if score >= min_score:
            action, conf = "buy", min(0.9, 0.55 + score / 200.0)
            rationale = f"Net positive sentiment ({score:.1f}) for {ticker}."
        elif score <= -min_score:
            action, conf = "sell", min(0.9, 0.55 + abs(score) / 200.0)
            rationale = f"Net negative sentiment ({score:.1f}) for {ticker}."
        else:
            action, conf = "hold", 0.45
            rationale = f"Neutral sentiment ({score:.1f}) for {ticker}."
    elif role == "coordinator":
        thesis_a = inputs.get("thesis_a") or {}
        thesis_b = inputs.get("thesis_b") or {}
        a_act, b_act = thesis_a.get("action", "hold"), thesis_b.get("action", "hold")
        a_conf, b_conf = float(thesis_a.get("confidence", 0.0) or 0.0), float(thesis_b.get("confidence", 0.0) or 0.0)
        if a_act == b_act and a_act in ("buy", "sell"):
            action = a_act
            conf = round((a_conf + b_conf) / 2.0, 4)
            rationale = f"Consensus {action.upper()} from upstream agents ({a_conf:.2f}, {b_conf:.2f})."
        elif a_act in ("buy", "sell") and b_act == "hold" and a_conf >= 0.75:
            action = a_act
            conf = round(a_conf * 0.85, 4)
            rationale = f"High-confidence primary thesis {action.upper()} ({a_conf:.2f}) while secondary holds."
        elif b_act in ("buy", "sell") and a_act == "hold" and b_conf >= 0.75:
            action = b_act
            conf = round(b_conf * 0.85, 4)
            rationale = f"High-confidence secondary thesis {action.upper()} ({b_conf:.2f}) while primary holds."
        else:
            action = "hold"
            conf = 0.35
            rationale = f"Conflict or low conviction between agents ({a_act} vs {b_act}); holding."
    else:
        # Generic single-node deterministic trader: combines upstream numeric/sentiment hints + portfolio check.
        signal_val = inputs.get("signal_value")
        price = price_res.get("price")
        cash = portfolio_res.get("cash")
        if isinstance(signal_val, (int, float)) and signal_val >= float(config.get("buy_threshold", 0.5)):
            action, conf = "buy", 0.78
            rationale = f"Input signal {signal_val:.3f} exceeded buy threshold at price {price}."
        elif isinstance(signal_val, (int, float)) and signal_val <= -float(config.get("sell_threshold", 0.5)):
            action, conf = "sell", 0.75
            rationale = f"Input signal {signal_val:.3f} breached sell threshold at price {price}."
        elif price is None:
            action, conf = "hold", 0.1
            rationale = "Price unavailable; holding safely."
        else:
            action, conf = "hold", 0.5
            rationale = f"Observing {symbol} on {exchange} @ {price} (cash={cash}); holding."

    toolbox.execute_tool(
        "submit_decision",
        {
            "action": action,
            "exchange": exchange,
            "symbol": symbol,
            "quantity": quantity if action in ("buy", "sell") else 0.0,
            "confidence": conf,
            "rationale": rationale,
        },
    )
    return toolbox.submitted_decision or _default_hold_decision(exchange, symbol, rationale)


def build_agent_messages(config: Mapping[str, Any], inputs: Mapping[str, Any], role: str) -> list[dict[str, Any]]:
    """Build system + user messages for an LLM agent invocation."""
    default_prompts = {
        "market_analyst": "You are a crypto Market Analyst agent. Inspect market prices/spreads via tools and submit a buy, sell, or hold thesis.",
        "sentiment_analyst": "You are a crypto Sentiment Analyst agent. Inspect news/Reddit sentiment via tools and submit a buy, sell, or hold thesis.",
        "coordinator": "You are a Risk & Portfolio Coordinator agent. Synthesize upstream analyst theses and portfolio state via tools, then submit a final decision.",
        "trader": "You are an autonomous crypto trading agent. Always call observation tools before calling submit_decision.",
    }
    system_prompt = str(config.get("system_prompt") or default_prompts.get(role, default_prompts["trader"]))
    context_payload = {
        "role": role,
        "exchange": config.get("exchange", "binance"),
        "symbol": config.get("symbol", "BTC/USDT"),
        "default_quantity": config.get("quantity", 0.01),
        "inputs": inputs,
    }
    return [
        {"role": "system", "content": system_prompt},
        {
            "role": "user",
            "content": (
                "Evaluate the current tick context and call observation tools first, then call submit_decision.\n"
                f"Context: {json.dumps(context_payload, default=str)}"
            ),
        },
    ]


def run_tool_calling_agent(
    config: Mapping[str, Any] | None,
    inputs: Mapping[str, Any] | None,
    ctx: Any,
    role: str = "trader",
    client_factory: Callable[[LLMConfig], Any] | None = None,
) -> AgentRunResult:
    """Execute one agent decision cycle with tool calling, schema validation, and timing."""
    started = time.perf_counter()
    cfg_dict = dict(config or {})
    in_dict = dict(inputs or {})
    exchange = str(cfg_dict.get("exchange") or "binance")
    symbol = str(cfg_dict.get("symbol") or "BTC/USDT")

    llm_cfg = resolve_llm_config(cfg_dict)
    require_verification = bool(cfg_dict.get("require_tool_verification", True))
    max_steps = max(1, int(cfg_dict.get("max_tool_steps", 4)))
    temperature = float(cfg_dict.get("temperature", 0.2))

    toolbox = AgentToolbox(ctx=ctx, require_tool_verification=require_verification)
    span_inputs = {"role": role, "exchange": exchange, "symbol": symbol, "inputs": in_dict}
    span_meta = {"provider": llm_cfg.provider, "model": llm_cfg.model, "role": role}

    with trace_span(
        name=f"agent.{role}",
        run_type="chain",
        inputs=span_inputs,
        metadata=span_meta,
        tags=[role, llm_cfg.provider],
    ) as span:
        if llm_cfg.provider == "deterministic" and client_factory is None:
            decision = _run_deterministic_agent(cfg_dict, in_dict, toolbox, role=role)
            elapsed_ms = (time.perf_counter() - started) * 1000.0
            span.set_outputs({"decision": decision, "tool_calls": len(toolbox.called_tools)})
            emit_trace_feedback(
                span.run_id,
                {
                    "tool_grounding": 1.0 if (decision.get("action") == "hold" or toolbox.has_observed_state()) else 0.0,
                    "first_pass_schema": 1.0 if toolbox.invalid_calls == 0 else 0.0,
                },
            )
            return AgentRunResult(
                decision=decision,
                tool_calls=toolbox.called_tools,
                provider=llm_cfg.provider,
                model=llm_cfg.model,
                invalid_action=toolbox.invalid_calls > 0,
                latency_ms=elapsed_ms,
                langsmith_run_id=span.run_id,
                langsmith_url=span.url,
            )

        client = LLMClient(llm_cfg, client_factory=client_factory)
        messages = build_agent_messages(cfg_dict, in_dict, role=role)
        error_msg: str | None = None
        total_tokens = 0
        used_prose_fallback = False

        try:
            for _ in range(max_steps):
                resp = client.complete(messages, tools=TOOL_SCHEMAS, temperature=temperature)
                total_tokens += int((resp.usage or {}).get("total_tokens", 0))
                if resp.used_prose_fallback:
                    used_prose_fallback = True
                if not resp.tool_calls:
                    messages.append({"role": "assistant", "content": resp.content or ""})
                    messages.append(
                        {
                            "role": "user",
                            "content": "You must call submit_decision with your final action, confidence, and rationale.",
                        }
                    )
                    continue

                assistant_tool_calls = [
                    {
                        "id": tc["id"],
                        "type": "function",
                        "function": {"name": tc["name"], "arguments": json.dumps(tc["arguments"])},
                    }
                    for tc in resp.tool_calls
                ]
                messages.append({"role": "assistant", "content": resp.content, "tool_calls": assistant_tool_calls})

                for tc in resp.tool_calls:
                    tool_result = toolbox.execute_tool(tc["name"], tc["arguments"])
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc["id"],
                            "content": json.dumps(tool_result),
                        }
                    )

                if toolbox.submitted_decision is not None:
                    break
        except Exception as exc:  # noqa: BLE001
            error_msg = str(exc)

        elapsed_ms = (time.perf_counter() - started) * 1000.0
        if toolbox.submitted_decision is None:
            reason = error_msg or "Agent did not submit a valid decision within max_tool_steps; defaulting to HOLD."
            hold = _default_hold_decision(exchange, symbol, reason)
            span.set_outputs({"decision": hold, "invalid_action": True})
            if error_msg:
                span.set_error(error_msg)
            emit_trace_feedback(span.run_id, {"tool_grounding": 0.0, "first_pass_schema": 0.0})
            return AgentRunResult(
                decision=hold,
                tool_calls=toolbox.called_tools,
                provider=llm_cfg.provider,
                model=llm_cfg.model,
                invalid_action=True,
                error=error_msg,
                latency_ms=elapsed_ms,
                total_tokens=total_tokens,
                first_pass_schema_ok=False,
                langsmith_run_id=span.run_id,
                langsmith_url=span.url,
            )

        first_pass_ok = toolbox.invalid_calls == 0 and not used_prose_fallback
        span.set_outputs({"decision": toolbox.submitted_decision, "total_tokens": total_tokens})
        emit_trace_feedback(
            span.run_id,
            {
                "tool_grounding": 1.0 if (toolbox.submitted_decision["action"] == "hold" or toolbox.has_observed_state()) else 0.0,
                "first_pass_schema": 1.0 if first_pass_ok else 0.0,
            },
        )
        return AgentRunResult(
            decision=toolbox.submitted_decision,
            tool_calls=toolbox.called_tools,
            provider=llm_cfg.provider,
            model=llm_cfg.model,
            invalid_action=toolbox.invalid_calls > 0,
            error=error_msg,
            latency_ms=elapsed_ms,
            total_tokens=total_tokens,
            first_pass_schema_ok=first_pass_ok,
            langsmith_run_id=span.run_id,
            langsmith_url=span.url,
        )
