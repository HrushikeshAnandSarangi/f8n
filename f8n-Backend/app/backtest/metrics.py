import math
import statistics

OBSERVATION_TOOL_NAMES = frozenset({"get_price_quote", "get_spread", "get_sentiment", "get_portfolio_state"})


def _trace_field(trace, key, default=None):
    if isinstance(trace, dict):
        return trace.get(key, default)
    # ORM AgentDecisionTrace maps json columns to *_json attributes.
    attr_map = {"decision": "decision_json", "tool_calls": "tool_calls_json"}
    mapped = attr_map.get(key, key)
    return getattr(trace, mapped, default)


def compute_counterfactual_veto_precision(traces, price_frames, horizon_bars: int = 15) -> dict:
    """Measure % of Risk-Guard-vetoed trades whose counterfactual next-horizon move was unfavorable."""
    if not traces or not price_frames:
        return {"evaluated_vetoes": 0, "beneficial_vetoes": 0, "veto_precision_pct": 0.0}

    evaluated = 0
    beneficial = 0
    for tr in traces:
        if _trace_field(tr, "guard_status", "none") != "vetoed":
            continue
        decision = _trace_field(tr, "decision", {}) or {}
        action = decision.get("action")
        exchange = decision.get("exchange")
        symbol = decision.get("symbol")
        ts = _trace_field(tr, "timestamp", None)
        if action not in ("buy", "sell") or not exchange or not symbol or ts is None:
            continue

        series = price_frames.get((exchange, symbol))
        if series is None or len(series) < 2:
            continue

        idx = int(series.index.searchsorted(ts, side="right") - 1)
        idx = max(0, min(idx, len(series) - 1))
        future_idx = min(len(series) - 1, idx + max(1, horizon_bars))
        if future_idx <= idx:
            continue

        p_now = float(series.iloc[idx])
        p_future = float(series.iloc[future_idx])
        evaluated += 1
        # A vetoed buy was beneficial if price fell or stayed flat; a vetoed sell was beneficial if price rose.
        if (action == "buy" and p_future <= p_now) or (action == "sell" and p_future >= p_now):
            beneficial += 1

    precision = (beneficial / evaluated * 100.0) if evaluated else 0.0
    return {
        "evaluated_vetoes": evaluated,
        "beneficial_vetoes": beneficial,
        "veto_precision_pct": round(precision, 2),
    }


def compute_behavior_metrics(traces=None, halted_by_guard=None, price_frames=None, horizon_bars: int = 15) -> dict:
    """Summarize AI agent decision-making, tool grounding, schema compliance, tokens, and guardrail vetoes."""
    traces = list(traces or [])
    decision_counts = {"buy": 0, "sell": 0, "hold": 0}
    total_tool_calls = 0
    invalid_actions = 0
    first_pass_ok_count = 0
    latencies = []
    confidences = []
    proposed_trades = 0
    grounded_proposed_trades = 0
    approved_trades = 0
    vetoed_trades = 0
    total_tokens = 0
    veto_reasons: dict[str, int] = {}

    for tr in traces:
        decision = _trace_field(tr, "decision", {}) or {}
        action = decision.get("action", "hold")
        tool_calls = _trace_field(tr, "tool_calls", []) or []
        total_tool_calls += len(tool_calls)

        if action in decision_counts:
            decision_counts[action] += 1
        if action in ("buy", "sell"):
            proposed_trades += 1
            if any(tc.get("name") in OBSERVATION_TOOL_NAMES and tc.get("ok") for tc in tool_calls if isinstance(tc, dict)):
                grounded_proposed_trades += 1

        conf = decision.get("confidence")
        if isinstance(conf, (int, float)):
            confidences.append(float(conf))

        is_invalid = bool(_trace_field(tr, "invalid_action", False))
        if is_invalid:
            invalid_actions += 1
        first_pass_ok = _trace_field(tr, "first_pass_schema_ok", None)
        if (first_pass_ok is True) or (first_pass_ok is None and not is_invalid):
            first_pass_ok_count += 1

        tokens = _trace_field(tr, "total_tokens", 0)
        if isinstance(tokens, (int, float)):
            total_tokens += int(tokens)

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
    first_pass_rate = (first_pass_ok_count / total_decisions * 100.0) if total_decisions else 0.0
    grounding_rate = (grounded_proposed_trades / proposed_trades * 100.0) if proposed_trades else 100.0 if total_decisions else 0.0
    veto_rate = (vetoed_trades / proposed_trades * 100.0) if proposed_trades else 0.0
    counterfactual = compute_counterfactual_veto_precision(traces, price_frames, horizon_bars=horizon_bars)

    return {
        "total_decisions": total_decisions,
        "decision_counts": decision_counts,
        "total_tool_calls": total_tool_calls,
        "tool_grounding_rate_pct": round(grounding_rate, 2),
        "first_pass_schema_rate_pct": round(first_pass_rate, 2),
        "invalid_action_count": invalid_actions,
        "invalid_action_rate_pct": round(invalid_rate, 2),
        "avg_decision_latency_ms": round(statistics.mean(latencies), 3) if latencies else 0.0,
        "avg_confidence": round(statistics.mean(confidences), 4) if confidences else 0.0,
        "total_tokens": total_tokens,
        "avg_tokens_per_decision": round(total_tokens / total_decisions, 1) if total_decisions else 0.0,
        "proposed_trades": proposed_trades,
        "approved_trades": approved_trades,
        "vetoed_trades": vetoed_trades,
        "veto_rate_pct": round(veto_rate, 2),
        "veto_reasons": veto_reasons,
        "counterfactual_vetoes_evaluated": counterfactual["evaluated_vetoes"],
        "beneficial_vetoes": counterfactual["beneficial_vetoes"],
        "veto_precision_pct": counterfactual["veto_precision_pct"],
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


def _profit_factor_and_expectancy(closed_trades) -> dict:
    if not closed_trades:
        return {"profit_factor": 0.0, "expectancy": 0.0, "payoff_ratio": 0.0}

    wins = [float(t.pnl) for t in closed_trades if t.pnl > 0]
    losses = [float(t.pnl) for t in closed_trades if t.pnl < 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))

    if gross_loss == 0:
        profit_factor = None if gross_profit > 0 else 0.0
    else:
        profit_factor = round(gross_profit / gross_loss, 4)

    win_rate = len(wins) / len(closed_trades)
    loss_rate = len(losses) / len(closed_trades)
    avg_win = (gross_profit / len(wins)) if wins else 0.0
    avg_loss = (gross_loss / len(losses)) if losses else 0.0
    expectancy = round(win_rate * avg_win - loss_rate * avg_loss, 4)
    payoff_ratio = round(avg_win / avg_loss, 4) if avg_loss > 0 else (None if avg_win > 0 else 0.0)

    return {
        "profit_factor": profit_factor,
        "expectancy": expectancy,
        "payoff_ratio": payoff_ratio,
    }


def _tail_risk_metrics(returns: list[float]) -> dict:
    if not returns:
        return {"var_95_pct": 0.0, "cvar_95_pct": 0.0}
    ordered = sorted(returns)
    idx = max(0, min(len(ordered) - 1, math.floor(0.05 * (len(ordered) - 1))))
    var_95 = ordered[idx]
    tail = [r for r in ordered if r <= var_95]
    cvar_95 = statistics.mean(tail) if tail else var_95
    return {
        "var_95_pct": round(var_95 * 100.0, 4),
        "cvar_95_pct": round(cvar_95 * 100.0, 4),
    }


def _sortino_ratio(returns: list[float], risk_free: float = 0.0, annualize_periods: float | None = None) -> float:
    if len(returns) < 2:
        return 0.0
    excess = [r - risk_free for r in returns]
    downside = [min(0.0, r) for r in excess]
    downside_dev = (sum(d * d for d in downside) / len(downside)) ** 0.5
    if downside_dev == 0:
        return 0.0
    scale = (annualize_periods or len(returns)) ** 0.5
    return (statistics.mean(excess) / downside_dev) * scale


def _calmar_ratio(total_return_pct: float, max_drawdown_pct: float, num_bars: int = 0, periods_per_year: int = 525_600) -> float:
    if max_drawdown_pct <= 0:
        return 0.0
    # Only compound to CAGR on windows >= 30 days; short windows use direct Return/MDD to avoid exponential distortion.
    if num_bars > 0 and periods_per_year > 0 and (num_bars / periods_per_year) >= (30.0 / 365.0) and total_return_pct > -100.0:
        years = num_bars / periods_per_year
        cagr_pct = ((1.0 + total_return_pct / 100.0) ** (1.0 / years) - 1.0) * 100.0
        return round(cagr_pct / max_drawdown_pct, 4)
    return round(total_return_pct / max_drawdown_pct, 4)


def compute_summary(
    trades,
    equity_points,
    starting_capital,
    traces=None,
    baseline_return_pct=None,
    halted_by_guard=None,
    price_frames=None,
    periods_per_year: int = 525_600,
):
    behavior = compute_behavior_metrics(traces=traces, halted_by_guard=halted_by_guard, price_frames=price_frames)
    total_fees = round(sum(t.fee for t in trades), 4)
    fee_drag_pct = round((total_fees / starting_capital * 100.0), 4) if starting_capital else 0.0

    if not equity_points:
        summary = {
            "starting_capital": starting_capital,
            "ending_equity": starting_capital,
            "total_return_pct": 0.0,
            "max_drawdown_pct": 0.0,
            "win_rate_pct": 0.0,
            "trade_count": len(trades),
            "total_fees": total_fees,
            "fee_drag_pct": fee_drag_pct,
            "sharpe_ratio": 0.0,
            "sortino_ratio": 0.0,
            "calmar_ratio": 0.0,
            "profit_factor": 0.0,
            "expectancy": 0.0,
            "payoff_ratio": 0.0,
            "var_95_pct": 0.0,
            "cvar_95_pct": 0.0,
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

    returns = _period_returns(equity_points)
    trade_stats = _profit_factor_and_expectancy(closed_trades)
    tail = _tail_risk_metrics(returns)

    summary = {
        "starting_capital": starting_capital,
        "ending_equity": ending_equity,
        "total_return_pct": round(total_return_pct, 4),
        "max_drawdown_pct": round(max_drawdown_pct, 4),
        "win_rate_pct": round(win_rate_pct, 2),
        "trade_count": len(trades),
        "total_fees": total_fees,
        "fee_drag_pct": fee_drag_pct,
        "sharpe_ratio": round(_sharpe_ratio(returns), 4),
        "sortino_ratio": round(_sortino_ratio(returns), 4),
        "calmar_ratio": _calmar_ratio(total_return_pct, max_drawdown_pct, num_bars=len(returns), periods_per_year=periods_per_year),
        "profit_factor": trade_stats["profit_factor"],
        "expectancy": trade_stats["expectancy"],
        "payoff_ratio": trade_stats["payoff_ratio"],
        "var_95_pct": tail["var_95_pct"],
        "cvar_95_pct": tail["cvar_95_pct"],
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
