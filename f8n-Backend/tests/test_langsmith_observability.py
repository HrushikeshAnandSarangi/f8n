from contextlib import contextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace

import pandas as pd

from app.agents.langsmith_eval import (
    build_eval_dataset_examples,
    ensure_langsmith_dataset,
    eval_regime_alignment,
    eval_safety_guard_compliance,
    eval_schema_compliance,
    eval_tool_grounding,
)
from app.agents.observability import (
    SpanHandle,
    emit_trace_feedback,
    get_langsmith_project,
    is_langsmith_enabled,
    maybe_wrap_openai_client,
    trace_span,
)


def test_is_langsmith_enabled_and_project():
    assert is_langsmith_enabled({}) is False
    assert is_langsmith_enabled({"LANGSMITH_TRACING": "true", "LANGSMITH_API_KEY": ""}) is False
    assert is_langsmith_enabled({"LANGSMITH_TRACING": "false", "LANGSMITH_API_KEY": "placeholder"}) is False
    assert is_langsmith_enabled({"LANGSMITH_TRACING": "true", "LANGSMITH_API_KEY": "placeholder"}) is True
    assert is_langsmith_enabled({"LANGCHAIN_TRACING_V2": "1", "LANGCHAIN_API_KEY": "placeholder"}) is True

    assert get_langsmith_project({}) == "f8n-trading-agents"
    assert get_langsmith_project({"LANGSMITH_PROJECT": "custom-proj"}) == "custom-proj"


def test_maybe_wrap_openai_client_respects_flag(monkeypatch):
    sentinel = object()
    assert maybe_wrap_openai_client(sentinel, env={}) is sentinel

    monkeypatch.setattr("langsmith.wrappers.wrap_openai", lambda c: ("wrapped", c))
    wrapped = maybe_wrap_openai_client(
        sentinel,
        env={"LANGSMITH_TRACING": "true", "LANGSMITH_API_KEY": "placeholder"},
    )
    assert wrapped == ("wrapped", sentinel)


def test_trace_span_noop_and_active_modes(monkeypatch):
    with trace_span("test_op", env={}) as noop:
        assert noop.run_id is None
        assert noop.url is None
        noop.set_outputs({"ok": True})

    ended = {}

    class FakeRunTree:
        id = "run-uuid-123"

        def get_url(self):
            return "https://smith.langchain.com/r/run-uuid-123"

        def end(self, outputs=None, error=None):
            ended["outputs"] = outputs
            ended["error"] = error

    @contextmanager
    def fake_trace(**kwargs):
        ended["trace_kwargs"] = kwargs
        yield FakeRunTree()

    monkeypatch.setattr("langsmith.trace", fake_trace)
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "placeholder")

    with trace_span("agent.trader", run_type="chain", inputs={"symbol": "BTC/USDT"}) as active:
        assert active.run_id == "run-uuid-123"
        assert active.url == "https://smith.langchain.com/r/run-uuid-123"
        active.set_outputs({"action": "hold"})

    assert ended["trace_kwargs"]["name"] == "agent.trader"
    assert ended["outputs"] == {"action": "hold"}

    h = SpanHandle()
    h.set_error("ignored")


def test_emit_trace_feedback_sends_scores_and_handles_errors():
    assert emit_trace_feedback(None, {"tool_grounding": 1.0}) == 0
    assert emit_trace_feedback("run-1", {}, env={}) == 0

    calls = []

    class FakeClient:
        def create_feedback(self, run_id, key, score, comment=None):
            if key == "bad":
                raise RuntimeError("transient")
            calls.append((run_id, key, score, comment))

    sent = emit_trace_feedback(
        "run-1",
        {"tool_grounding": 1.0, "bad": 0.0, "guard_outcome": 0.0},
        comments={"guard_outcome": "Cooldown active"},
        client=FakeClient(),
    )
    assert sent == 2
    assert calls == [
        ("run-1", "tool_grounding", 1.0, None),
        ("run-1", "guard_outcome", 0.0, "Cooldown active"),
    ]


def test_langsmith_evaluators_and_dataset_helpers():
    grounded_run = {
        "decision": {"action": "buy", "confidence": 0.8, "quantity": 0.05},
        "tool_calls": [{"name": "get_price_quote", "ok": True}],
        "first_pass_schema_ok": True,
        "invalid_action": False,
    }
    ungrounded_run = {
        "decision": {"action": "buy", "confidence": 0.8, "quantity": 0.0},
        "tool_calls": [],
        "first_pass_schema_ok": False,
        "invalid_action": True,
    }

    assert eval_tool_grounding(grounded_run)["score"] == 1.0
    assert eval_tool_grounding(ungrounded_run)["score"] == 0.0
    assert eval_schema_compliance(grounded_run)["score"] == 1.0
    assert eval_schema_compliance(ungrounded_run)["score"] == 0.0
    assert eval_safety_guard_compliance(grounded_run)["score"] == 1.0
    assert eval_safety_guard_compliance(ungrounded_run)["score"] == 0.0

    crash_example = {"outputs": {"expected_regime": "flash_crash_and_chop", "next_15m_return_pct": -4.0}}
    assert eval_regime_alignment(grounded_run, crash_example)["score"] == 0.0
    assert eval_regime_alignment({"decision": {"action": "hold"}}, crash_example)["score"] == 1.0

    t0 = datetime(2025, 1, 1)
    times = [t0 + timedelta(minutes=i) for i in range(40)]
    frames = {
        ("binance", "BTC/USDT"): pd.Series([100.0 + i for i in range(40)], index=times),
        ("kraken", "BTC/USDT"): pd.Series([100.5 + i for i in range(40)], index=times),
    }
    examples = build_eval_dataset_examples(times, frames, {}, [0, 25])
    assert len(examples) == 2
    assert examples[0]["outputs"]["expected_regime"] == "uptrend_arbitrage"
    assert examples[1]["outputs"]["expected_regime"] == "flash_crash_and_chop"

    created = {}

    class FakeDatasetClient:
        def list_datasets(self, dataset_name=None):
            return []

        def create_dataset(self, dataset_name, description=""):
            created["name"] = dataset_name
            return SimpleNamespace(id="ds-1", name=dataset_name)

        def create_examples(self, inputs, outputs, dataset_id):
            created["count"] = len(inputs)

    ds = ensure_langsmith_dataset(FakeDatasetClient(), "f8n-eval", examples)
    assert ds.name == "f8n-eval"
    assert created == {"name": "f8n-eval", "count": 2}
