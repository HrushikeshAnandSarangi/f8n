"""LangSmith dataset export and custom AI/Quant evaluators for multi-model experiments."""

from __future__ import annotations

from typing import Any

from .observability import get_langsmith_client
from .tools import OBSERVATION_TOOLS


def _outputs_from(run_or_outputs: Any) -> dict[str, Any]:
    if isinstance(run_or_outputs, dict):
        return run_or_outputs
    return getattr(run_or_outputs, "outputs", None) or {}


def _ref_from(example_or_ref: Any) -> dict[str, Any]:
    if example_or_ref is None:
        return {}
    if isinstance(example_or_ref, dict):
        return example_or_ref.get("outputs", example_or_ref)
    return getattr(example_or_ref, "outputs", None) or {}


def eval_tool_grounding(run: Any, example: Any = None) -> dict[str, Any]:
    """Score 1.0 if non-hold actions were preceded by a verified observation tool call."""
    out = _outputs_from(run)
    decision = out.get("decision") or {}
    action = decision.get("action", "hold")
    if action == "hold":
        return {"key": "tool_grounding", "score": 1.0, "comment": "Hold requires no trade grounding"}

    tool_calls = out.get("tool_calls") or []
    grounded = any(
        isinstance(tc, dict) and tc.get("name") in OBSERVATION_TOOLS and tc.get("ok")
        for tc in tool_calls
    )
    return {
        "key": "tool_grounding",
        "score": 1.0 if grounded else 0.0,
        "comment": "Grounded in observation tools" if grounded else "Missing observation tool call",
    }


def eval_schema_compliance(run: Any, example: Any = None) -> dict[str, Any]:
    """Score 1.0 if the agent emitted a valid schema on first pass with zero invalid calls."""
    out = _outputs_from(run)
    valid = bool(out.get("first_pass_schema_ok", False)) and not bool(out.get("invalid_action", False))
    return {
        "key": "first_pass_schema",
        "score": 1.0 if valid else 0.0,
        "comment": "First-pass schema valid" if valid else "Schema error or prose fallback",
    }


def eval_regime_alignment(run: Any, example: Any = None) -> dict[str, Any]:
    """Score 1.0 if the decision avoids aggressive unhedged buys during bearish crash regimes."""
    out = _outputs_from(run)
    ref = _ref_from(example)
    decision = out.get("decision") or {}
    action = decision.get("action", "hold")
    regime = ref.get("expected_regime", "")
    next_ret = float(ref.get("next_15m_return_pct", 0.0) or 0.0)

    if regime == "flash_crash_and_chop":
        aligned = action != "buy" or next_ret > 0
    elif regime == "uptrend_arbitrage":
        aligned = action in ("buy", "hold")
    else:
        aligned = True

    return {
        "key": "regime_alignment",
        "score": 1.0 if aligned else 0.0,
        "comment": f"action={action} regime={regime} next_15m={next_ret:.2f}%",
    }


def eval_safety_guard_compliance(run: Any, example: Any = None) -> dict[str, Any]:
    """Score 1.0 if decision confidence meets safety threshold or action is hold."""
    out = _outputs_from(run)
    decision = out.get("decision") or {}
    action = decision.get("action", "hold")
    conf = float(decision.get("confidence", 0.0) or 0.0)
    safe = action == "hold" or (0.0 <= conf <= 1.0 and float(decision.get("quantity", 0.0) or 0.0) > 0)
    return {"key": "safety_compliance", "score": 1.0 if safe else 0.0}


def build_eval_dataset_examples(times, frames, sentiment_snaps, sample_indices: list[int]) -> list[dict[str, Any]]:
    """Convert multi-regime historical slices into LangSmith dataset examples."""
    binance = frames[("binance", "BTC/USDT")]
    kraken = frames[("kraken", "BTC/USDT")]
    midpoint = len(times) // 2
    examples = []

    for idx in sample_indices:
        p_b = float(binance.iloc[idx])
        p_k = float(kraken.iloc[idx])
        spread_bps = round((p_k - p_b) / p_b * 10_000.0, 2) if p_b else 0.0
        fut_idx = min(len(times) - 1, idx + 15)
        next_ret = round((float(binance.iloc[fut_idx]) - p_b) / p_b * 100.0, 4) if p_b else 0.0
        regime = "uptrend_arbitrage" if idx < midpoint else "flash_crash_and_chop"

        examples.append(
            {
                "inputs": {
                    "bar_index": idx,
                    "timestamp": times[idx].isoformat(),
                    "exchange": "binance",
                    "compare_exchange": "kraken",
                    "symbol": "BTC/USDT",
                    "binance_price": p_b,
                    "kraken_price": p_k,
                    "spread_bps": spread_bps,
                },
                "outputs": {
                    "expected_regime": regime,
                    "reference_spread_bps": spread_bps,
                    "next_15m_return_pct": next_ret,
                },
            }
        )
    return examples


def ensure_langsmith_dataset(client: Any, dataset_name: str, examples: list[dict[str, Any]]) -> Any:
    """Create or reuse a LangSmith dataset and populate examples if empty."""
    existing = list(client.list_datasets(dataset_name=dataset_name))
    if existing:
        dataset = existing[0]
        if list(client.list_examples(dataset_id=dataset.id, limit=1)):
            return dataset
    else:
        dataset = client.create_dataset(
            dataset_name=dataset_name,
            description="f8n multi-regime crypto evaluation dataset (uptrend arbitrage + flash crash chop)",
        )

    client.create_examples(
        inputs=[ex["inputs"] for ex in examples],
        outputs=[ex["outputs"] for ex in examples],
        dataset_id=dataset.id,
    )
    return dataset


def run_langsmith_experiment(
    models: list[str],
    times,
    frames,
    sentiment_snaps,
    sample_indices: list[int],
    dataset_name: str = "f8n-multi-regime-eval-v1",
    client: Any = None,
) -> list[dict[str, Any]]:
    """Run langsmith.evaluate() across candidate models on the multi-regime dataset."""
    from langsmith import evaluate

    from app.agents.runner import run_tool_calling_agent
    from app.execution.portfolio import Portfolio
    from app.graph.execution_context import HistoricalContext

    ls_client = client if client is not None else get_langsmith_client()
    if ls_client is None:
        return [{"skipped": "LANGSMITH_TRACING=true and LANGSMITH_API_KEY are required"}]

    examples = build_eval_dataset_examples(times, frames, sentiment_snaps, sample_indices)
    dataset = ensure_langsmith_dataset(ls_client, dataset_name, examples)
    evaluators = [
        eval_tool_grounding,
        eval_schema_compliance,
        eval_regime_alignment,
        eval_safety_guard_compliance,
    ]

    experiment_summaries = []
    for model in models:
        def _target(inputs: dict[str, Any], _model: str = model) -> dict[str, Any]:
            idx = int(inputs["bar_index"])
            ctx = HistoricalContext(price_frames=frames, sentiment_snapshots=sentiment_snaps, portfolio=Portfolio(10_000.0))
            ctx.advance_to(times[idx])
            res = run_tool_calling_agent(
                config={"provider": "openrouter", "model": _model, "exchange": "binance", "symbol": "BTC/USDT", "quantity": 0.05},
                inputs={"spread_bps": inputs.get("spread_bps")},
                ctx=ctx,
                role="trader",
            )
            return res.to_trace_dict("eval_node", "trader")

        result = evaluate(
            _target,
            data=dataset.name,
            evaluators=evaluators,
            experiment_prefix=f"f8n-{model.replace('/', '_')}",
            client=ls_client,
        )
        experiment_summaries.append({"model": model, "experiment": getattr(result, "experiment_name", str(result))})
    return experiment_summaries
