"""Opt-in LangSmith observability, OpenAI/OpenRouter span wrapping, and feedback emission.

Disabled by default so offline tests, deterministic mode, and zero-key setups incur
zero network overhead or failures.
"""

from __future__ import annotations

import logging
import os
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterator, Mapping

logger = logging.getLogger(__name__)

_TRUTHY = frozenset({"1", "true", "yes", "on"})


def is_langsmith_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Return True only when LangSmith tracing is explicitly enabled AND an API key is set."""
    environ = env if env is not None else os.environ
    tracing_flag = str(
        environ.get("LANGSMITH_TRACING") or environ.get("LANGCHAIN_TRACING_V2") or ""
    ).strip().lower()
    api_key = str(environ.get("LANGSMITH_API_KEY") or environ.get("LANGCHAIN_API_KEY") or "").strip()
    return tracing_flag in _TRUTHY and bool(api_key)


def get_langsmith_project(env: Mapping[str, str] | None = None) -> str:
    environ = env if env is not None else os.environ
    return str(
        environ.get("LANGSMITH_PROJECT") or environ.get("LANGCHAIN_PROJECT") or "f8n-trading-agents"
    ).strip()


def get_langsmith_client(env: Mapping[str, str] | None = None) -> Any | None:
    if not is_langsmith_enabled(env):
        return None
    environ = env if env is not None else os.environ
    from langsmith import Client

    api_key = str(environ.get("LANGSMITH_API_KEY") or environ.get("LANGCHAIN_API_KEY") or "").strip()
    endpoint = str(environ.get("LANGSMITH_ENDPOINT") or "https://api.smith.langchain.com").strip()
    return Client(api_url=endpoint, api_key=api_key)


def maybe_wrap_openai_client(sdk_client: Any, env: Mapping[str, str] | None = None) -> Any:
    """Wrap an OpenAI-compatible SDK client with LangSmith tracing when enabled."""
    if not is_langsmith_enabled(env):
        return sdk_client
    from langsmith.wrappers import wrap_openai

    return wrap_openai(sdk_client)


@dataclass
class SpanHandle:
    run_id: str | None = None
    url: str | None = None
    _run_tree: Any = None

    def set_outputs(self, outputs: dict[str, Any]) -> None:
        if self._run_tree is not None:
            try:
                self._run_tree.end(outputs=outputs)
            except Exception as exc:  # noqa: BLE001
                logger.debug("LangSmith set_outputs ignored: %s", exc)

    def set_error(self, error: str) -> None:
        if self._run_tree is not None:
            try:
                self._run_tree.end(error=error)
            except Exception as exc:  # noqa: BLE001
                logger.debug("LangSmith set_error ignored: %s", exc)


@contextmanager
def trace_span(
    name: str,
    run_type: str = "chain",
    inputs: dict[str, Any] | None = None,
    metadata: dict[str, Any] | None = None,
    tags: list[str] | None = None,
    env: Mapping[str, str] | None = None,
    client: Any = None,
) -> Iterator[SpanHandle]:
    """Context manager creating a LangSmith child span when enabled, else a zero-cost no-op."""
    if not is_langsmith_enabled(env):
        yield SpanHandle()
        return

    from langsmith import trace

    project = get_langsmith_project(env)
    with trace(
        name=name,
        run_type=run_type,
        inputs=inputs or {},
        project_name=project,
        metadata=metadata or {},
        tags=tags or [],
        client=client,
    ) as run_tree:
        run_id = str(getattr(run_tree, "id", "")) or None
        url = None
        get_url = getattr(run_tree, "get_url", None)
        if callable(get_url):
            try:
                url = get_url()
            except Exception:  # noqa: BLE001
                url = None
        yield SpanHandle(run_id=run_id, url=url, _run_tree=run_tree)


def emit_trace_feedback(
    run_id: str | None,
    scores: Mapping[str, float],
    comments: Mapping[str, str] | None = None,
    client: Any = None,
    env: Mapping[str, str] | None = None,
) -> int:
    """Attach automated quant/safety evaluation scores to a LangSmith run."""
    if not run_id or not scores:
        return 0
    if client is None and not is_langsmith_enabled(env):
        return 0

    ls_client = client if client is not None else get_langsmith_client(env)
    if ls_client is None:
        return 0

    sent = 0
    comments = comments or {}
    for key, score in scores.items():
        try:
            ls_client.create_feedback(
                run_id=run_id,
                key=key,
                score=float(score),
                comment=comments.get(key),
            )
            sent += 1
        except Exception as exc:  # noqa: BLE001
            logger.warning("Failed to emit LangSmith feedback %s for run %s: %s", key, run_id, exc)
    return sent
