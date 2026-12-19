from flask import Blueprint, current_app, jsonify, request

from app.extensions import db
from app.models.backtest import BacktestRun
from app.models.paper_trading import PaperSession
from app.papertrading import manager

from .strategies import get_strategy_or_404

paper_sessions_bp = Blueprint("paper_sessions", __name__)


def evaluate_readiness(strategy, max_drawdown_limit: float = 25.0, max_invalid_rate_limit: float = 10.0) -> dict:
    """Evaluate simulation-to-sandbox readiness checks before deploying an agent live."""
    nodes = (strategy.graph_json or {}).get("nodes", [])
    has_safety_guard = any(
        n.get("type") in ("safety.risk_guard", "safety.cooldown") for n in nodes
    )
    latest_done = (
        BacktestRun.query.filter_by(strategy_id=strategy.id, status="done")
        .order_by(BacktestRun.created_at.desc())
        .first()
    )
    summary = (latest_done.summary_json or {}) if latest_done else {}
    behavior = summary.get("agent_behavior") or {}

    has_backtest = latest_done is not None
    backtest_fresh = bool(latest_done and latest_done.created_at >= strategy.updated_at)
    drawdown = float(summary.get("max_drawdown_pct", 0.0)) if has_backtest else None
    drawdown_ok = has_backtest and drawdown <= max_drawdown_limit
    invalid_rate = float(behavior.get("invalid_action_rate_pct", 0.0)) if has_backtest else None
    invalid_action_ok = has_backtest and invalid_rate <= max_invalid_rate_limit

    checks = [
        {
            "name": "has_backtest",
            "label": "Simulator backtest completed",
            "passed": has_backtest,
            "detail": f"Run #{latest_done.id}" if latest_done else "No completed backtest yet",
        },
        {
            "name": "backtest_fresh",
            "label": "Backtest matches latest graph edit",
            "passed": backtest_fresh,
            "detail": "Up to date" if backtest_fresh else "Graph edited after last backtest",
        },
        {
            "name": "has_safety_guard",
            "label": "Safety guard / cooldown attached",
            "passed": has_safety_guard,
            "detail": "Risk Guard or Cooldown block present" if has_safety_guard else "No safety envelope block wired",
        },
        {
            "name": "drawdown_ok",
            "label": f"Simulated drawdown <= {max_drawdown_limit:.0f}%",
            "passed": drawdown_ok,
            "detail": f"{drawdown:.2f}%" if drawdown is not None else "N/A",
        },
        {
            "name": "invalid_action_ok",
            "label": f"Invalid tool/action rate <= {max_invalid_rate_limit:.0f}%",
            "passed": invalid_action_ok,
            "detail": f"{invalid_rate:.2f}%" if invalid_rate is not None else "N/A",
        },
    ]
    return {
        "strategy_id": strategy.id,
        "ready": all(c["passed"] for c in checks),
        "checks": checks,
    }


@paper_sessions_bp.get("/readiness/<int:strategy_id>")
def get_readiness(strategy_id):
    strategy = get_strategy_or_404(strategy_id)
    return jsonify(evaluate_readiness(strategy))


@paper_sessions_bp.post("")
def start_paper_session():
    data = request.get_json(silent=True) or {}
    strategy = get_strategy_or_404(data.get("strategy_id"))

    try:
        starting_capital = float(data.get("starting_capital", 10000.0))
    except (TypeError, ValueError):
        return jsonify({"error": "starting_capital must be a positive number"}), 400
    if starting_capital <= 0:
        return jsonify({"error": "starting_capital must be greater than 0"}), 400

    readiness = evaluate_readiness(strategy)
    if data.get("require_readiness") and not readiness["ready"]:
        return jsonify({"error": "Strategy failed simulation-to-sandbox readiness checks", "readiness": readiness}), 400

    session = PaperSession(
        strategy_id=strategy.id,
        graph_json=strategy.graph_json,
        starting_capital=starting_capital,
        status="running",
    )
    db.session.add(session)
    db.session.commit()

    manager.start_session(current_app._get_current_object(), session.id)
    payload = session.to_dict()
    payload["readiness"] = readiness
    return jsonify(payload), 202


@paper_sessions_bp.post("/<int:session_id>/stop")
def stop_paper_session(session_id):
    db.get_or_404(PaperSession, session_id)
    manager.stop_session(session_id)
    return jsonify({"status": "stopping"}), 202


@paper_sessions_bp.get("")
def list_paper_sessions():
    sessions = PaperSession.query.order_by(PaperSession.created_at.desc()).all()
    return jsonify([s.to_dict() for s in sessions])


@paper_sessions_bp.get("/<int:session_id>")
def get_paper_session(session_id):
    session = db.get_or_404(PaperSession, session_id)
    return jsonify(session.to_dict(include_details=True))
