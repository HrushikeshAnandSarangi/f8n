"""Tool schemas and execution sandbox bound to the active ExecutionContext and Portfolio."""

from __future__ import annotations

import json
from typing import Any

from .observability import trace_span

OBSERVATION_TOOLS = frozenset({"get_price_quote", "get_spread", "get_sentiment", "get_portfolio_state"})

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_price_quote",
            "description": "Fetch the current (live or historical replay) price for a symbol on an exchange.",
            "parameters": {
                "type": "object",
                "properties": {
                    "exchange": {"type": "string", "description": "Exchange id, e.g. binance, kraken, coinbase."},
                    "symbol": {"type": "string", "description": "Trading pair, e.g. BTC/USDT."},
                },
                "required": ["exchange", "symbol"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_spread",
            "description": "Compute percentage spread (price_b - price_a) / price_a * 100 across two exchanges.",
            "parameters": {
                "type": "object",
                "properties": {
                    "exchange_a": {"type": "string"},
                    "exchange_b": {"type": "string"},
                    "symbol": {"type": "string"},
                },
                "required": ["exchange_a", "exchange_b", "symbol"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_sentiment",
            "description": "Fetch Reddit and news sentiment breakdown for a ticker (e.g. BTC-USD).",
            "parameters": {
                "type": "object",
                "properties": {
                    "ticker": {"type": "string"},
                    "use_reddit": {"type": "boolean", "default": True},
                    "use_rss_news": {"type": "boolean", "default": True},
                },
                "required": ["ticker"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_portfolio_state",
            "description": "Inspect current paper-trading cash, open positions, and realized PnL.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "submit_decision",
            "description": "Submit the final structured trading decision after observing market/portfolio data.",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {"type": "string", "enum": ["buy", "sell", "hold"]},
                    "exchange": {"type": "string"},
                    "symbol": {"type": "string"},
                    "quantity": {"type": "number"},
                    "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                    "rationale": {"type": "string"},
                },
                "required": ["action", "exchange", "symbol", "quantity", "confidence", "rationale"],
            },
        },
    },
]


def validate_decision_payload(payload: Any) -> tuple[bool, str | None]:
    """Validate structured decision emitted by an agent via submit_decision."""
    if not isinstance(payload, dict):
        return False, "Decision payload must be an object"

    action = payload.get("action")
    if action not in ("buy", "sell", "hold"):
        return False, f"Invalid action '{action}'; must be buy, sell, or hold"

    exchange = payload.get("exchange")
    symbol = payload.get("symbol")
    if not isinstance(exchange, str) or not exchange.strip():
        return False, "exchange must be a non-empty string"
    if not isinstance(symbol, str) or not symbol.strip():
        return False, "symbol must be a non-empty string"

    try:
        quantity = float(payload.get("quantity"))
    except (TypeError, ValueError):
        return False, "quantity must be numeric"
    if action in ("buy", "sell") and quantity <= 0:
        return False, "quantity must be > 0 for buy/sell actions"
    if action == "hold" and quantity < 0:
        return False, "quantity must be >= 0"

    try:
        confidence = float(payload.get("confidence"))
    except (TypeError, ValueError):
        return False, "confidence must be numeric"
    if not (0.0 <= confidence <= 1.0):
        return False, "confidence must be between 0.0 and 1.0"

    rationale = payload.get("rationale")
    if not isinstance(rationale, str) or not rationale.strip():
        return False, "rationale must be a non-empty string"

    return True, None


def _coerce_args(arguments: Any) -> tuple[dict[str, Any] | None, str | None]:
    if arguments is None:
        return {}, None
    if isinstance(arguments, dict):
        if "_raw" in arguments and len(arguments) == 1:
            return None, "Malformed JSON arguments from model"
        return arguments, None
    if isinstance(arguments, str):
        try:
            parsed = json.loads(arguments) if arguments.strip() else {}
        except json.JSONDecodeError as exc:
            return None, f"Invalid JSON arguments: {exc}"
        if not isinstance(parsed, dict):
            return None, "Tool arguments must decode to a JSON object"
        return parsed, None
    return None, "Tool arguments must be a dict or JSON string"


class AgentToolbox:
    """Executes tool calls against the current ExecutionContext and optional Portfolio."""

    def __init__(self, ctx: Any, portfolio: Any = None, require_tool_verification: bool = True):
        self.ctx = ctx
        self.portfolio = portfolio if portfolio is not None else getattr(ctx, "portfolio", None)
        self.require_tool_verification = require_tool_verification
        self.called_tools: list[dict[str, Any]] = []
        self.submitted_decision: dict[str, Any] | None = None
        self.invalid_calls: int = 0

    def has_observed_state(self) -> bool:
        return any(call["name"] in OBSERVATION_TOOLS and call.get("ok") for call in self.called_tools)

    def execute_tool(self, name: str, arguments: Any) -> dict[str, Any]:
        with trace_span(
            name=f"tool:{name}",
            run_type="tool",
            inputs={"tool": name, "arguments": arguments},
        ) as span:
            args, err = _coerce_args(arguments)
            if err:
                self.invalid_calls += 1
                result = {"ok": False, "error": err}
                self.called_tools.append({"name": name, "arguments": arguments, "ok": False, "result": result})
                span.set_outputs(result)
                return result

            assert args is not None
            if name == "get_price_quote":
                result = self._tool_get_price_quote(args)
            elif name == "get_spread":
                result = self._tool_get_spread(args)
            elif name == "get_sentiment":
                result = self._tool_get_sentiment(args)
            elif name == "get_portfolio_state":
                result = self._tool_get_portfolio_state()
            elif name == "submit_decision":
                result = self._tool_submit_decision(args)
            else:
                self.invalid_calls += 1
                result = {"ok": False, "error": f"Unknown tool: {name}"}

            self.called_tools.append(
                {
                    "name": name,
                    "arguments": args,
                    "ok": bool(result.get("ok")),
                    "result": result,
                }
            )
            span.set_outputs(result)
            return result

    def _tool_get_price_quote(self, args: dict[str, Any]) -> dict[str, Any]:
        exchange = args.get("exchange")
        symbol = args.get("symbol")
        if not isinstance(exchange, str) or not exchange.strip() or not isinstance(symbol, str) or not symbol.strip():
            self.invalid_calls += 1
            return {"ok": False, "error": "exchange and symbol are required strings"}
        try:
            price = self.ctx.get_price(exchange, symbol) if self.ctx else None
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}
        return {"ok": price is not None, "exchange": exchange, "symbol": symbol, "price": price}

    def _tool_get_spread(self, args: dict[str, Any]) -> dict[str, Any]:
        ex_a = args.get("exchange_a")
        ex_b = args.get("exchange_b")
        symbol = args.get("symbol")
        if not all(isinstance(x, str) and x.strip() for x in (ex_a, ex_b, symbol)):
            self.invalid_calls += 1
            return {"ok": False, "error": "exchange_a, exchange_b, and symbol are required strings"}
        try:
            price_a = self.ctx.get_price(ex_a, symbol) if self.ctx else None
            price_b = self.ctx.get_price(ex_b, symbol) if self.ctx else None
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}
        if not price_a or price_b is None:
            return {"ok": False, "error": "Missing price quote for spread calculation", "price_a": price_a, "price_b": price_b}
        spread_pct = (price_b - price_a) / price_a * 100.0
        return {
            "ok": True,
            "exchange_a": ex_a,
            "exchange_b": ex_b,
            "symbol": symbol,
            "price_a": price_a,
            "price_b": price_b,
            "spread_pct": round(spread_pct, 6),
        }

    def _tool_get_sentiment(self, args: dict[str, Any]) -> dict[str, Any]:
        ticker = args.get("ticker")
        if not isinstance(ticker, str) or not ticker.strip():
            self.invalid_calls += 1
            return {"ok": False, "error": "ticker is a required string"}
        sources = {
            "reddit": bool(args.get("use_reddit", True)),
            "rss_news": bool(args.get("use_rss_news", True)),
        }
        try:
            data = self.ctx.get_sentiment(ticker, sources=sources) if self.ctx else {}
        except TypeError:
            # Support test doubles that implement get_sentiment(ticker) without sources kwarg.
            data = self.ctx.get_sentiment(ticker) if self.ctx else {}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "ticker": ticker, "sentiment": data}

    def _tool_get_portfolio_state(self) -> dict[str, Any]:
        if self.portfolio is None:
            return {"ok": True, "cash": None, "realized_pnl": 0.0, "positions": {}}
        positions = {
            f"{ex}:{sym}": {"qty": pos["qty"], "avg_cost": pos["avg_cost"]}
            for (ex, sym), pos in self.portfolio.positions.items()
            if pos["qty"] > 0
        }
        return {
            "ok": True,
            "cash": round(float(self.portfolio.cash), 4),
            "realized_pnl": round(float(self.portfolio.realized_pnl), 4),
            "positions": positions,
        }

    def _tool_submit_decision(self, args: dict[str, Any]) -> dict[str, Any]:
        valid, err = validate_decision_payload(args)
        if not valid:
            self.invalid_calls += 1
            return {"ok": False, "error": err}

        if self.require_tool_verification and args["action"] in ("buy", "sell") and not self.has_observed_state():
            self.invalid_calls += 1
            return {
                "ok": False,
                "error": "Tool verification required: call at least one market/sentiment/portfolio observation tool before buying or selling.",
            }

        normalized = {
            "action": args["action"],
            "exchange": args["exchange"].strip(),
            "symbol": args["symbol"].strip(),
            "quantity": float(args["quantity"]),
            "confidence": float(args["confidence"]),
            "rationale": args["rationale"].strip(),
        }
        self.submitted_decision = normalized
        return {"ok": True, "accepted": normalized}
