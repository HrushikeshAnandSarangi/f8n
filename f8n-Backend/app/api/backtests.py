from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from flask import Blueprint, current_app, jsonify, request

from app.backtest.runner import exchange_symbol_pairs, run_backtest
from app.extensions import db
from app.marketdata.historical import get_cached_candles, to_utc_naive
from app.models.backtest import BacktestRun

from .strategies import get_strategy_or_404

backtests_bp = Blueprint("backtests", __name__)

# Small, in-process pool so a backtest doesn't block the request that started it.
# See app/papertrading/manager.py for why this stays thread-based rather than Celery.
_executor = ThreadPoolExecutor(max_workers=2)


def parse_iso_utc_naive(value: str) -> datetime:
    """Parse an ISO-8601 string (including trailing 'Z') into a UTC naive datetime."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Timestamp must be a non-empty ISO-8601 string")
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    parsed = datetime.fromisoformat(raw)
    if parsed.tzinfo is not None:
        return parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


@backtests_bp.post("")
def start_backtest():
    data = request.get_json(silent=True) or {}
    strategy = get_strategy_or_404(data.get("strategy_id"))

    try:
        start_date = to_utc_naive(parse_iso_utc_naive(data.get("start_date")))
        end_date = to_utc_naive(parse_iso_utc_naive(data.get("end_date")))
    except (ValueError, TypeError) as exc:
        return jsonify({"error": f"Invalid start_date or end_date: {exc}"}), 400

    if start_date >= end_date:
        return jsonify({"error": "start_date must be strictly before end_date"}), 400

    try:
        starting_capital = float(data.get("starting_capital", 10000.0))
    except (TypeError, ValueError):
        return jsonify({"error": "starting_capital must be a positive number"}), 400

    if starting_capital <= 0:
        return jsonify({"error": "starting_capital must be greater than 0"}), 400

    run = BacktestRun(
        strategy_id=strategy.id,
        start_date=start_date,
        end_date=end_date,
        starting_capital=starting_capital,
        status="pending",
    )
    db.session.add(run)
    db.session.commit()

    _executor.submit(run_backtest, current_app._get_current_object(), run.id)
    return jsonify(run.to_dict()), 202


@backtests_bp.get("")
def list_backtests():
    runs = BacktestRun.query.order_by(BacktestRun.created_at.desc()).all()
    return jsonify([r.to_dict() for r in runs])


@backtests_bp.get("/<int:run_id>")
def get_backtest(run_id):
    run = db.get_or_404(BacktestRun, run_id)
    return jsonify(run.to_dict(include_details=True))


@backtests_bp.get("/<int:run_id>/candles")
def get_backtest_candles(run_id):
    """OHLC bars for every exchange price source in the strategy, over the run's
    date range - the same 1m timeframe _execute() cached them at. Charts the
    price the strategy actually saw alongside its trades on the backtest page."""
    run = db.get_or_404(BacktestRun, run_id)
    pairs = exchange_symbol_pairs(run.strategy.graph_json)

    candles = {
        f"{exchange}:{symbol}": get_cached_candles(exchange, symbol, "1m", run.start_date, run.end_date)
        for exchange, symbol in pairs
    }
    return jsonify({"candles": candles})
