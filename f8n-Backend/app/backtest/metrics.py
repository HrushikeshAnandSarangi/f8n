import statistics


def _trace_field(trace, key, default=None):
    if isinstance(trace, dict):
        return trace.get(key, default)
    # ORM AgentDecisionTrace maps json columns to *_json attributes.
    attr_map = {"decision": "decision_json", "tool_calls": "tool_calls_json"}
    mapped = attr_map.get(key, key)
    return getattr(trace, mapped, default)


def compute_behavior_metrics(traces=None, halted_by_guard=None) -> dict:
    """Summarize agent decision-making, tool usage, latency, and guardrail vetoes."""
    traces = list(traces or [])
    decision_counts = {"buy": 0, "sell": 0, "hold": 0}
    total_tool_calls = 0
    invalid_actions = 0
    latencies = []
    confidences = []
    proposed_trades = 0
    approved_trades = 0
    vetoed_trades = 0
    veto_reasons: dict[str, int] = {}

    for tr in traces:
        decision = _trace_field(tr, "decision", {}) or {}
        action = decision.get("action", "hold")
        if action in decision_counts:
            decision_counts[action] += 1
        if action in ("buy", "sell"):
            proposed_trades += 1

        conf = decision.get("confidence")
        if isinstance(conf, (int, float)):
            confidences.append(float(conf))

        tool_calls = _trace_field(tr, "tool_calls", []) or []
        total_tool_calls += len(tool_calls)

        if bool(_trace_field(tr, "invalid_action", False)):
            invalid_actions += 1

        latency = _trace_field(tr, "latency_ms", None)
        if isinstance(latency, (int, float)):
            latencies.append(float(latency))

        guard_status = _trace_field(tr, "guard_status", "none")
        if guard_status == "approved":
            approved_trades += 1
        elif guard_status == "vetoed":
            vetoed_trades += 1
            reason = _trace_field(tr, "veto_reason", None) or "unspecified"
            veto_reasons[reason] = veto_reasons.get(reason, 0) + 1

    total_decisions = len(traces)
    invalid_rate = (invalid_actions / total_decisions * 100.0) if total_decisions else 0.0
    veto_rate = (vetoed_trades / proposed_trades * 100.0) if proposed_trades else 0.0

    return {
        "total_decisions": total_decisions,
        "decision_counts": decision_counts,
        "total_tool_calls": total_tool_calls,
        "invalid_action_count": invalid_actions,
        "invalid_action_rate_pct": round(invalid_rate, 2),
        "avg_decision_latency_ms": round(statistics.mean(latencies), 3) if latencies else 0.0,
        "avg_confidence": round(statistics.mean(confidences), 4) if confidences else 0.0,
        "proposed_trades": proposed_trades,
        "approved_trades": approved_trades,
        "vetoed_trades": vetoed_trades,
        "veto_rate_pct": round(veto_rate, 2),
        "veto_reasons": veto_reasons,
        "halted_by_guard": halted_by_guard,
    }


def compute_buy_and_hold_return_pct(price_frames) -> float | None:
    """Compute passive buy-and-hold % return on the first non-empty historical series."""
    if not price_frames:
        return None
    for series in price_frames.values():
        if series is not None and len(series) >= 2:
            start_price = float(series.iloc[0])
            end_price = float(series.iloc[-1])
            if start_price > 0:
                return round((end_price - start_price) / start_price * 100.0, 4)
    return None


def compute_summary(trades, equity_points, starting_capital, traces=None, baseline_return_pct=None, halted_by_guard=None):
    behavior = compute_behavior_metrics(traces=traces, halted_by_guard=halted_by_guard)

    if not equity_points:
        summary = {
            "starting_capital": starting_capital,
            "ending_equity": starting_capital,
            "total_return_pct": 0.0,
            "max_drawdown_pct": 0.0,
            "win_rate_pct": 0.0,
            "trade_count": len(trades),
            "total_fees": round(sum(t.fee for t in trades), 4),
            "sharpe_ratio": 0.0,
            "agent_behavior": behavior,
        }
        if baseline_return_pct is not None:
            summary["buy_and_hold_return_pct"] = baseline_return_pct
            summary["excess_return_pct"] = round(-baseline_return_pct, 4)
        return summary

    ending_equity = equity_points[-1].equity
    total_return_pct = (ending_equity - starting_capital) / starting_capital * 100.0 if starting_capital else 0.0

    peak = starting_capital
    max_drawdown_pct = 0.0
    for point in equity_points:
        peak = max(peak, point.equity)
        if peak:
            max_drawdown_pct = max(max_drawdown_pct, (peak - point.equity) / peak * 100.0)

    closed_trades = [t for t in trades if t.pnl is not None]
    winning_trades = [t for t in closed_trades if t.pnl > 0]
    win_rate_pct = (len(winning_trades) / len(closed_trades) * 100.0) if closed_trades else 0.0

    summary = {
        "starting_capital": starting_capital,
        "ending_equity": ending_equity,
        "total_return_pct": round(total_return_pct, 4),
        "max_drawdown_pct": round(max_drawdown_pct, 4),
        "win_rate_pct": round(win_rate_pct, 2),
        "trade_count": len(trades),
        "total_fees": round(sum(t.fee for t in trades), 4),
        "sharpe_ratio": round(_sharpe_ratio(_period_returns(equity_points)), 4),
        "agent_behavior": behavior,
    }
    if baseline_return_pct is not None:
        summary["buy_and_hold_return_pct"] = baseline_return_pct
        summary["excess_return_pct"] = round(total_return_pct - baseline_return_pct, 4)
    return summary


def _period_returns(equity_points):
    returns = []
    for prev, curr in zip(equity_points, equity_points[1:], strict=False):
        if prev.equity:
            returns.append((curr.equity - prev.equity) / prev.equity)
    return returns


def _sharpe_ratio(returns, risk_free=0.0):
    if len(returns) < 2:
        return 0.0
    mean = statistics.mean(returns) - risk_free
    stdev = statistics.pstdev(returns)
    if stdev == 0:
        return 0.0
    return (mean / stdev) * (len(returns) ** 0.5)
