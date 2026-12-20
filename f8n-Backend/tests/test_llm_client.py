from types import SimpleNamespace

import pytest

from app.agents.llm_client import (
    OPENROUTER_BASE_URL,
    LLMClient,
    LLMConfig,
    build_chat_completion_kwargs,
    build_openrouter_headers,
    extract_json_tool_calls,
    parse_assistant_message,
    resolve_llm_config,
)


def test_resolve_llm_config_auto_prefers_openrouter_over_generic():
    cfg = resolve_llm_config(
        config=None,
        env={
            "OPENROUTER_API_KEY": "placeholder",
            "OPENROUTER_MODEL": "anthropic/claude-3.5-sonnet",
            "OPENROUTER_SITE_URL": "https://f8n.example",
            "OPENROUTER_APP_NAME": "f8n-app",
            "OPENROUTER_FALLBACK_MODELS": "openai/gpt-4o-mini, meta-llama/llama-3.3-70b-instruct",
            "LLM_API_KEY": "placeholder_2",
        },
    )
    assert cfg.provider == "openrouter"
    assert cfg.api_key == "placeholder"
    assert cfg.base_url == OPENROUTER_BASE_URL
    assert cfg.model == "anthropic/claude-3.5-sonnet"
    assert cfg.site_url == "https://f8n.example"
    assert cfg.app_name == "f8n-app"
    assert cfg.fallback_models == ("openai/gpt-4o-mini", "meta-llama/llama-3.3-70b-instruct")


def test_resolve_llm_config_auto_uses_openai_compatible_when_base_url_or_key_present():
    cfg = resolve_llm_config(
        config=None,
        env={
            "LLM_BASE_URL": "http://localhost:11434/v1",
            "LLM_MODEL": "llama3.2",
        },
    )
    assert cfg.provider == "openai_compatible"
    assert cfg.base_url == "http://localhost:11434/v1"
    assert cfg.api_key == "not-needed"
    assert cfg.model == "llama3.2"


def test_resolve_llm_config_auto_falls_back_to_deterministic():
    cfg = resolve_llm_config(config={}, env={})
    assert cfg.provider == "deterministic"
    assert cfg.model == "deterministic-v1"


def test_resolve_llm_config_rejects_unknown_provider():
    with pytest.raises(ValueError, match="Unsupported LLM provider"):
        resolve_llm_config({"provider": "unknown_vendor"}, env={})


def test_build_openrouter_headers():
    assert build_openrouter_headers(" https://app.test ", " my-app ") == {
        "HTTP-Referer": "https://app.test",
        "X-Title": "my-app",
    }
    assert build_openrouter_headers("", None) == {}


def test_build_chat_completion_kwargs_includes_openrouter_fallbacks():
    cfg = LLMConfig(
        provider="openrouter",
        api_key="k",
        base_url=OPENROUTER_BASE_URL,
        model="anthropic/claude-3.5-sonnet",
        fallback_models=("openai/gpt-4o-mini",),
        max_tokens=256,
    )
    kwargs = build_chat_completion_kwargs(cfg, [{"role": "user", "content": "hi"}], tools=[{"type": "function"}], temperature=0.1)
    assert kwargs["model"] == "anthropic/claude-3.5-sonnet"
    assert kwargs["tool_choice"] == "auto"
    assert kwargs["extra_body"] == {"models": ["openai/gpt-4o-mini"]}

    generic_cfg = LLMConfig(provider="openai_compatible", api_key="k", base_url="http://localhost:8000/v1", model="local")
    generic_kwargs = build_chat_completion_kwargs(generic_cfg, [{"role": "user", "content": "hi"}], tools=None)
    assert "extra_body" not in generic_kwargs
    assert "tools" not in generic_kwargs


def test_extract_json_tool_calls_parses_fenced_and_raw_json():
    fenced = 'Sure, checking price:\n```json\n{"tool": "get_price_quote", "arguments": {"exchange": "binance", "symbol": "BTC/USDT"}}\n```'
    calls = extract_json_tool_calls(fenced)
    assert len(calls) == 1
    assert calls[0]["name"] == "get_price_quote"
    assert calls[0]["arguments"] == {"exchange": "binance", "symbol": "BTC/USDT"}

    bare = '{"tool": "get_portfolio_state", "arguments": "{}"}'
    assert extract_json_tool_calls(bare)[0]["name"] == "get_portfolio_state"
    assert extract_json_tool_calls("not json at all") == []


def test_parse_assistant_message_handles_sdk_objects_and_dicts():
    sdk_msg = SimpleNamespace(
        content=None,
        tool_calls=[
            SimpleNamespace(
                id="tc_1",
                function=SimpleNamespace(name="get_spread", arguments='{"exchange_a": "binance", "exchange_b": "kraken", "symbol": "BTC/USDT"}'),
            )
        ],
    )
    content, calls = parse_assistant_message(sdk_msg)
    assert content is None
    assert calls == [
        {
            "id": "tc_1",
            "name": "get_spread",
            "arguments": {"exchange_a": "binance", "exchange_b": "kraken", "symbol": "BTC/USDT"},
        }
    ]

    from app.agents.llm_client import parse_assistant_message_with_meta

    prose_msg = {"content": '```json\n{"tool": "get_portfolio_state", "arguments": {}}\n```', "tool_calls": []}
    _, prose_calls, used_fallback = parse_assistant_message_with_meta(prose_msg)
    assert len(prose_calls) == 1
    assert used_fallback is True

    dict_msg = {"content": "hello", "tool_calls": [{"id": "c2", "function": {"name": "x", "arguments": "bad-json"}}]}
    _, bad_calls = parse_assistant_message(dict_msg)
    assert bad_calls[0]["arguments"] == {"_raw": "bad-json"}


def test_llm_client_complete_and_error_guards():
    det_client = LLMClient(LLMConfig(provider="deterministic"))
    with pytest.raises(RuntimeError):
        det_client.complete([{"role": "user", "content": "hi"}])

    or_no_key = LLMClient(LLMConfig(provider="openrouter", api_key=""))
    with pytest.raises(ValueError, match="OPENROUTER_API_KEY"):
        or_no_key.complete([{"role": "user", "content": "hi"}])

    captured = {}

    class FakeCompletions:
        def create(self, **kwargs):
            captured["kwargs"] = kwargs
            return SimpleNamespace(
                model="openai/gpt-4o-mini",
                usage=SimpleNamespace(prompt_tokens=12, completion_tokens=8, total_tokens=20),
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content="done",
                            tool_calls=[],
                        )
                    )
                ],
            )

    fake_sdk = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    client = LLMClient(
        LLMConfig(provider="openrouter", api_key="placeholder", base_url=OPENROUTER_BASE_URL, model="openai/gpt-4o-mini"),
        client_factory=lambda _cfg: fake_sdk,
    )
    resp = client.complete([{"role": "user", "content": "ping"}], tools=[])
    assert resp.content == "done"
    assert resp.raw_model == "openai/gpt-4o-mini"
    assert resp.usage == {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20}
    assert captured["kwargs"]["model"] == "openai/gpt-4o-mini"
