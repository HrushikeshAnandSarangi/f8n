"""Unified LLM client supporting OpenRouter, general OpenAI-compatible APIs,
and a deterministic zero-key mode for offline testing and CI.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_OPENROUTER_MODEL = "openai/gpt-4o-mini"
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
VALID_PROVIDERS = ("auto", "openrouter", "openai_compatible", "deterministic")


@dataclass(frozen=True)
class LLMConfig:
    provider: str
    api_key: str = ""
    base_url: str = ""
    model: str = DEFAULT_OPENAI_MODEL
    site_url: str = ""
    app_name: str = "f8n"
    fallback_models: tuple[str, ...] = ()
    timeout_seconds: float = 30.0
    max_tokens: int = 512


@dataclass
class LLMResponse:
    content: str | None
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    raw_model: str = ""
    usage: dict[str, int] = field(default_factory=dict)
    used_prose_fallback: bool = False


def _clean_str(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _parse_fallback_models(raw: Any) -> tuple[str, ...]:
    if not raw:
        return ()
    if isinstance(raw, (list, tuple)):
        return tuple(str(m).strip() for m in raw if str(m).strip())
    if isinstance(raw, str):
        return tuple(part.strip() for part in raw.split(",") if part.strip())
    return ()


def resolve_llm_config(config: Mapping[str, Any] | None = None, env: Mapping[str, str] | None = None) -> LLMConfig:
    """Resolve effective LLM provider/endpoint settings from node config + environment."""
    cfg = config or {}
    environ = env if env is not None else os.environ

    requested = _clean_str(cfg.get("provider") or environ.get("LLM_PROVIDER") or "auto").lower()
    if requested not in VALID_PROVIDERS:
        raise ValueError(f"Unsupported LLM provider: {requested}")

    openrouter_key = _clean_str(cfg.get("openrouter_api_key") or environ.get("OPENROUTER_API_KEY"))
    generic_key = _clean_str(cfg.get("api_key") or environ.get("LLM_API_KEY") or environ.get("OPENAI_API_KEY"))
    generic_base_url = _clean_str(cfg.get("base_url") or environ.get("LLM_BASE_URL"))

    if requested == "auto":
        if openrouter_key:
            provider = "openrouter"
        elif generic_key or generic_base_url:
            provider = "openai_compatible"
        else:
            provider = "deterministic"
    else:
        provider = requested

    if provider == "openrouter":
        model = _clean_str(cfg.get("model") or environ.get("OPENROUTER_MODEL") or DEFAULT_OPENROUTER_MODEL)
        return LLMConfig(
            provider="openrouter",
            api_key=openrouter_key or generic_key,
            base_url=OPENROUTER_BASE_URL,
            model=model,
            site_url=_clean_str(cfg.get("site_url") or environ.get("OPENROUTER_SITE_URL")),
            app_name=_clean_str(cfg.get("app_name") or environ.get("OPENROUTER_APP_NAME") or "f8n"),
            fallback_models=_parse_fallback_models(
                cfg.get("fallback_models") or environ.get("OPENROUTER_FALLBACK_MODELS")
            ),
            timeout_seconds=float(cfg.get("timeout_seconds", 30.0)),
            max_tokens=int(cfg.get("max_tokens", 512)),
        )

    if provider == "openai_compatible":
        model = _clean_str(cfg.get("model") or environ.get("LLM_MODEL") or DEFAULT_OPENAI_MODEL)
        return LLMConfig(
            provider="openai_compatible",
            api_key=generic_key or "not-needed",
            base_url=generic_base_url,
            model=model,
            timeout_seconds=float(cfg.get("timeout_seconds", 30.0)),
            max_tokens=int(cfg.get("max_tokens", 512)),
        )

    return LLMConfig(
        provider="deterministic",
        model=_clean_str(cfg.get("model") or "deterministic-v1"),
    )


def build_openrouter_headers(site_url: str | None = None, app_name: str | None = None) -> dict[str, str]:
    """Build optional OpenRouter attribution headers."""
    headers: dict[str, str] = {}
    if site_url and site_url.strip():
        headers["HTTP-Referer"] = site_url.strip()
    if app_name and app_name.strip():
        headers["X-Title"] = app_name.strip()
    return headers


def build_chat_completion_kwargs(
    cfg: LLMConfig,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    temperature: float = 0.2,
) -> dict[str, Any]:
    """Construct keyword arguments for an OpenAI-compatible chat.completions.create call."""
    kwargs: dict[str, Any] = {
        "model": cfg.model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": cfg.max_tokens,
    }
    if tools:
        kwargs["tools"] = tools
        kwargs["tool_choice"] = "auto"

    if cfg.provider == "openrouter" and cfg.fallback_models:
        kwargs["extra_body"] = {"models": list(cfg.fallback_models)}

    return kwargs


def extract_json_tool_calls(text: str | None) -> list[dict[str, Any]]:
    """Fallback parser for OpenRouter/local models that return a JSON tool call in prose."""
    if not text or not isinstance(text, str):
        return []

    candidates: list[str] = []
    fenced = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
    candidates.extend(fenced)
    if not candidates:
        stripped = text.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            candidates.append(stripped)

    parsed_calls: list[dict[str, Any]] = []
    for idx, raw in enumerate(candidates):
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("tool"), str):
            args = obj.get("arguments", {})
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    pass
            parsed_calls.append(
                {
                    "id": f"text_call_{idx}",
                    "name": obj["tool"],
                    "arguments": args if isinstance(args, dict) else {},
                }
            )
    return parsed_calls


def parse_assistant_message_with_meta(message: Any) -> tuple[str | None, list[dict[str, Any]], bool]:
    """Normalize an OpenAI SDK ChatCompletionMessage or dict and report if prose JSON fallback was used."""
    if isinstance(message, dict):
        content = message.get("content")
        raw_calls = message.get("tool_calls") or []
    else:
        content = getattr(message, "content", None)
        raw_calls = getattr(message, "tool_calls", None) or []

    tool_calls: list[dict[str, Any]] = []
    for idx, tc in enumerate(raw_calls):
        if isinstance(tc, dict):
            fn = tc.get("function") or {}
            tc_id = tc.get("id") or f"call_{idx}"
            name = fn.get("name") or tc.get("name") or ""
            raw_args = fn.get("arguments") if "arguments" in fn else tc.get("arguments", {})
        else:
            fn = getattr(tc, "function", None)
            tc_id = getattr(tc, "id", None) or f"call_{idx}"
            name = getattr(fn, "name", "") if fn else ""
            raw_args = getattr(fn, "arguments", "{}") if fn else "{}"

        if isinstance(raw_args, str):
            try:
                args = json.loads(raw_args) if raw_args.strip() else {}
            except json.JSONDecodeError:
                args = {"_raw": raw_args}
        elif isinstance(raw_args, dict):
            args = raw_args
        else:
            args = {}

        if name:
            tool_calls.append({"id": tc_id, "name": name, "arguments": args})

    used_prose_fallback = False
    if not tool_calls and content:
        tool_calls = extract_json_tool_calls(content)
        used_prose_fallback = bool(tool_calls)

    return content, tool_calls, used_prose_fallback


def parse_assistant_message(message: Any) -> tuple[str | None, list[dict[str, Any]]]:
    """Normalize either an OpenAI SDK ChatCompletionMessage or a plain dict."""
    content, tool_calls, _ = parse_assistant_message_with_meta(message)
    return content, tool_calls


class LLMClient:
    """Client wrapper for OpenRouter and OpenAI-compatible chat completion endpoints."""

    def __init__(self, config: LLMConfig, client_factory: Callable[[LLMConfig], Any] | None = None):
        self.config = config
        self._client_factory = client_factory
        self._sdk_client: Any = None

    def _get_sdk_client(self) -> Any:
        if self._sdk_client is not None:
            return self._sdk_client

        if self._client_factory is not None:
            self._sdk_client = self._client_factory(self.config)
            return self._sdk_client

        from openai import OpenAI

        from .observability import maybe_wrap_openai_client

        kwargs: dict[str, Any] = {
            "api_key": self.config.api_key or "not-needed",
            "timeout": self.config.timeout_seconds,
        }
        if self.config.base_url:
            kwargs["base_url"] = self.config.base_url
        if self.config.provider == "openrouter":
            headers = build_openrouter_headers(self.config.site_url, self.config.app_name)
            if headers:
                kwargs["default_headers"] = headers

        self._sdk_client = maybe_wrap_openai_client(OpenAI(**kwargs))
        return self._sdk_client

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.2,
    ) -> LLMResponse:
        if self.config.provider == "deterministic":
            raise RuntimeError("Deterministic provider does not invoke remote LLM completions")
        if self.config.provider == "openrouter" and not self.config.api_key:
            raise ValueError("OPENROUTER_API_KEY is required when provider is 'openrouter'")

        client = self._get_sdk_client()
        kwargs = build_chat_completion_kwargs(self.config, messages, tools=tools, temperature=temperature)
        resp = client.chat.completions.create(**kwargs)

        choice = resp.choices[0] if not isinstance(resp, dict) else resp["choices"][0]
        message = choice.message if not isinstance(choice, dict) else choice["message"]
        content, tool_calls, used_prose_fallback = parse_assistant_message_with_meta(message)

        usage_obj = getattr(resp, "usage", None) if not isinstance(resp, dict) else resp.get("usage")
        usage: dict[str, int] = {}
        if usage_obj is not None:
            if isinstance(usage_obj, dict):
                usage = {k: int(v) for k, v in usage_obj.items() if isinstance(v, (int, float))}
            else:
                for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                    val = getattr(usage_obj, key, None)
                    if isinstance(val, (int, float)):
                        usage[key] = int(val)

        raw_model = getattr(resp, "model", None) if not isinstance(resp, dict) else resp.get("model")
        return LLMResponse(
            content=content,
            tool_calls=tool_calls,
            raw_model=str(raw_model or self.config.model),
            usage=usage,
            used_prose_fallback=used_prose_fallback,
        )
