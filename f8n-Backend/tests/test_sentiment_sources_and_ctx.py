from types import SimpleNamespace

from app.graph.execution_context import LiveContext
from app.sentiment_engine.pipeline import (
    fetch_cryptopanic_news,
    fetch_rss_news,
    fetch_sentiment,
    fetch_yahoo_finance_headlines,
)


def test_fetch_rss_news_matches_aliases_and_pads(monkeypatch):
    fake_parsed = SimpleNamespace(
        entries=[
            SimpleNamespace(title="Bitcoin rallies past resistance", summary="BTC demand rises"),
            SimpleNamespace(title="Ethereum staking update", summary="ETH validators grow"),
            SimpleNamespace(title="Macro markets steady", summary="Rates unchanged"),
        ]
    )
    monkeypatch.setattr("feedparser.parse", lambda _url: fake_parsed)
    items = fetch_rss_news("BTC-USD", feed_urls=["https://feed.test/rss"], limit=5)
    assert len(items) == 3
    assert "Bitcoin" in items[0]


def test_fetch_cryptopanic_and_yahoo_handle_missing_keys_and_errors(monkeypatch):
    monkeypatch.delenv("CRYPTOPANIC_API_KEY", raising=False)
    assert fetch_cryptopanic_news("BTC-USD") == []

    monkeypatch.setenv("CRYPTOPANIC_API_KEY", "placeholder")
    fake_resp = SimpleNamespace(
        raise_for_status=lambda: None,
        json=lambda: {"results": [{"title": "BTC breaks out"}, {"title": ""}]},
    )
    monkeypatch.setattr("app.sentiment_engine.pipeline.requests.get", lambda *a, **kw: fake_resp)
    assert fetch_cryptopanic_news("BTC-USD") == ["BTC breaks out"]

    monkeypatch.setattr("yfinance.Ticker", lambda _t: SimpleNamespace(news=[{"title": "Bitcoin ETF inflows"}]))
    assert fetch_yahoo_finance_headlines("BTC-USD") == ["Bitcoin ETF inflows"]


def test_fetch_sentiment_aggregates_enabled_sources(monkeypatch):
    monkeypatch.setattr("app.sentiment_engine.pipeline.fetch_reddit_posts", lambda *a, **kw: [{"title": "Bullish BTC", "selftext": "rallying"}])
    monkeypatch.setattr("app.sentiment_engine.pipeline.fetch_rss_news", lambda *a, **kw: ["Bitcoin is bullish and rallying to a new all-time high"])
    monkeypatch.setattr("app.sentiment_engine.pipeline.fetch_cryptopanic_news", lambda *a, **kw: [])
    monkeypatch.setattr("app.sentiment_engine.pipeline.fetch_yahoo_finance_headlines", lambda *a, **kw: [])

    res = fetch_sentiment("BTC-USD", sources={"reddit": True, "rss_news": True, "cryptopanic": True, "yahoo_finance": True})
    assert res["reddit"]["positive"] == 100.0
    assert res["news"]["positive"] == 100.0


def test_live_context_caches_prices_sentiment_and_records_traces(app, monkeypatch):
    LiveContext._sentiment_cache.clear()
    price_calls = []
    monkeypatch.setattr("app.marketdata.ccxt_client.fetch_ticker_price", lambda ex, sym: price_calls.append((ex, sym)) or 50000.0)
    monkeypatch.setattr(
        "app.sentiment_engine.pipeline.fetch_sentiment",
        lambda ticker, sources=None: {"reddit": {"positive": 60.0, "negative": 10.0, "neutral": 30.0}, "news": {"positive": 50.0, "negative": 20.0, "neutral": 30.0}},
    )

    guard_events = []
    ctx = LiveContext(
        session_id=1,
        sentiment_ttl_seconds=600,
        on_guard_event=lambda ev, sig: guard_events.append((ev, sig)),
    )
    assert ctx.get_price("binance", "BTC/USDT") == 50000.0
    assert ctx.get_price("binance", "BTC/USDT") == 50000.0
    assert len(price_calls) == 1

    s1 = ctx.get_sentiment("BTC-USD")
    s2 = ctx.get_sentiment("BTC-USD")
    assert s1 == s2

    ctx.record_trace({"node_id": "n1", "agent_role": "trader", "provider": "deterministic", "model": "v1", "decision": {"action": "buy"}})
    ctx.record_guard_event("guard", "vetoed", "Cooldown active", {"node_id": "n1"})
    assert ctx.traces[0]["guard_status"] == "vetoed"
    assert len(guard_events) == 1
