from app.agents.tools import AgentToolbox, validate_decision_payload
from app.execution.portfolio import Portfolio


class StubContext:
    def __init__(self, prices=None, sentiment=None, portfolio=None):
        self.prices = prices or {}
        self.sentiment = sentiment or {}
        self.portfolio = portfolio

    def get_price(self, exchange, symbol):
        return self.prices.get((exchange, symbol))

    def get_sentiment(self, ticker, sources=None):
        return self.sentiment.get(ticker, {"reddit": {"positive": 10, "negative": 10, "neutral": 80}, "news": {"positive": 50, "negative": 10, "neutral": 40}})


def test_validate_decision_payload_accepts_valid_and_rejects_invalid():
    ok, err = validate_decision_payload(
        {
            "action": "buy",
            "exchange": "binance",
            "symbol": "BTC/USDT",
            "quantity": 0.01,
            "confidence": 1.0,
            "rationale": "Strong spread",
        }
    )
    assert ok is True and err is None

    ok_hold, _ = validate_decision_payload(
        {"action": "hold", "exchange": "binance", "symbol": "BTC/USDT", "quantity": 0.0, "confidence": 0.0, "rationale": "Wait"}
    )
    assert ok_hold is True

    invalid_cases = [
        "not-a-dict",
        {"action": "short", "exchange": "binance", "symbol": "BTC/USDT", "quantity": 1, "confidence": 0.5, "rationale": "x"},
        {"action": "buy", "exchange": "", "symbol": "BTC/USDT", "quantity": 1, "confidence": 0.5, "rationale": "x"},
        {"action": "buy", "exchange": "binance", "symbol": "", "quantity": 1, "confidence": 0.5, "rationale": "x"},
        {"action": "buy", "exchange": "binance", "symbol": "BTC/USDT", "quantity": 0, "confidence": 0.5, "rationale": "x"},
        {"action": "hold", "exchange": "binance", "symbol": "BTC/USDT", "quantity": -1, "confidence": 0.5, "rationale": "x"},
        {"action": "buy", "exchange": "binance", "symbol": "BTC/USDT", "quantity": "bad", "confidence": 0.5, "rationale": "x"},
        {"action": "buy", "exchange": "binance", "symbol": "BTC/USDT", "quantity": 1, "confidence": 1.2, "rationale": "x"},
        {"action": "buy", "exchange": "binance", "symbol": "BTC/USDT", "quantity": 1, "confidence": -0.1, "rationale": "x"},
        {"action": "buy", "exchange": "binance", "symbol": "BTC/USDT", "quantity": 1, "confidence": 0.5, "rationale": "  "},
    ]
    for case in invalid_cases:
        valid, msg = validate_decision_payload(case)
        assert valid is False and msg


def test_toolbox_enforces_observation_before_buy_or_sell():
    ctx = StubContext(prices={("binance", "BTC/USDT"): 50000.0})
    toolbox = AgentToolbox(ctx=ctx, require_tool_verification=True)

    rejected = toolbox.execute_tool(
        "submit_decision",
        {
            "action": "buy",
            "exchange": "binance",
            "symbol": "BTC/USDT",
            "quantity": 0.01,
            "confidence": 0.8,
            "rationale": "Guessing",
        },
    )
    assert rejected["ok"] is False
    assert toolbox.submitted_decision is None
    assert toolbox.invalid_calls == 1

    quote = toolbox.execute_tool("get_price_quote", {"exchange": "binance", "symbol": "BTC/USDT"})
    assert quote["ok"] is True and quote["price"] == 50000.0

    accepted = toolbox.execute_tool(
        "submit_decision",
        {
            "action": "buy",
            "exchange": "binance",
            "symbol": "BTC/USDT",
            "quantity": 0.01,
            "confidence": 0.8,
            "rationale": "Observed 50k quote",
        },
    )
    assert accepted["ok"] is True
    assert toolbox.submitted_decision["action"] == "buy"


def test_toolbox_spread_sentiment_portfolio_and_error_paths():
    portfolio = Portfolio(starting_capital=1000.0)
    portfolio.apply_buy("binance", "BTC/USDT", price=100.0, quantity=2.0, fee_pct=0.0)
    ctx = StubContext(prices={("binance", "BTC/USDT"): 100.0, ("kraken", "BTC/USDT"): 102.0}, portfolio=portfolio)
    toolbox = AgentToolbox(ctx=ctx)

    spread = toolbox.execute_tool("get_spread", {"exchange_a": "binance", "exchange_b": "kraken", "symbol": "BTC/USDT"})
    assert spread["ok"] is True
    assert spread["spread_pct"] == 2.0

    sent = toolbox.execute_tool("get_sentiment", {"ticker": "BTC-USD"})
    assert sent["ok"] is True and "news" in sent["sentiment"]

    port_state = toolbox.execute_tool("get_portfolio_state", {})
    assert port_state["ok"] is True
    assert port_state["cash"] == 800.0
    assert port_state["positions"]["binance:BTC/USDT"]["qty"] == 2.0

    assert toolbox.execute_tool("unknown_tool", {})["ok"] is False
    assert toolbox.execute_tool("get_price_quote", "{bad json")["ok"] is False
    assert toolbox.execute_tool("get_price_quote", {"_raw": "broken"})["ok"] is False
    assert toolbox.invalid_calls == 3
