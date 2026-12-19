import os

from flask import Flask, jsonify

from .config import config_by_name
from .extensions import cors, db, migrate, socketio


def create_app(config_name=None, config_overrides=None):
    """`config_overrides` lets a caller (currently just the benchmarks - see
    benchmarks/bench_paper_concurrency.py) set config after the named config
    class but before db.init_app(), which is the only point a per-call override
    like a real file-based SQLALCHEMY_DATABASE_URI actually takes effect -
    mutating app.config afterwards is too late, since init_app() has already
    built the engine (and, for the default TestingConfig sqlite ":memory:" URI,
    committed to a single-connection StaticPool)."""
    config_name = config_name or os.environ.get("FLASK_ENV", "development")
    app = Flask(__name__)
    app.config.from_object(config_by_name[config_name])
    if config_overrides:
        app.config.update(config_overrides)

    db_uri = app.config.get("SQLALCHEMY_DATABASE_URI", "")
    if db_uri.startswith("postgres://"):
        # Some hosts (Render, Heroku) hand out the legacy "postgres://" scheme;
        # SQLAlchemy 2.x only accepts "postgresql://".
        app.config["SQLALCHEMY_DATABASE_URI"] = db_uri.replace("postgres://", "postgresql://", 1)

    db.init_app(app)
    migrate.init_app(app, db)
    cors.init_app(app, resources={r"/api/*": {"origins": app.config["CORS_ORIGINS"]}})
    socketio.init_app(app)

    from . import (
        blocks,  # noqa: F401  registers all block types with the block registry
        models,  # noqa: F401  registers all models with SQLAlchemy's metadata
    )
    from .api.backtests import backtests_bp
    from .api.blocks import blocks_bp
    from .api.leaderboard import leaderboard_bp
    from .api.paper_sessions import paper_sessions_bp
    from .api.strategies import strategies_bp

    app.register_blueprint(blocks_bp, url_prefix="/api/blocks")
    app.register_blueprint(strategies_bp, url_prefix="/api/strategies")
    app.register_blueprint(backtests_bp, url_prefix="/api/backtests")
    app.register_blueprint(paper_sessions_bp, url_prefix="/api/paper-sessions")
    app.register_blueprint(leaderboard_bp, url_prefix="/api/leaderboard")

    from . import sockets  # noqa: F401  registers Socket.IO event handlers

    @app.get("/api/health")
    def health():
        return jsonify({"status": "ok"})

    if not app.config.get("TESTING"):
        _reconcile_orphaned_jobs(app)

    return app


def _reconcile_orphaned_jobs(app):
    """Mark leftover running/pending jobs from a previous crashed/restarted process."""
    from datetime import datetime, timezone

    from sqlalchemy.exc import OperationalError, ProgrammingError

    from .models.backtest import BacktestRun
    from .models.paper_trading import PaperSession

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with app.app_context():
        try:
            stale_runs = BacktestRun.query.filter(BacktestRun.status.in_(["pending", "running"])).all()
            for run in stale_runs:
                run.status = "failed"
                run.error = "Interrupted by server restart"
                run.finished_at = now

            stale_sessions = PaperSession.query.filter_by(status="running").all()
            for session in stale_sessions:
                session.status = "stopped"
                session.error = "Interrupted by server restart"
                session.stopped_at = now

            if stale_runs or stale_sessions:
                db.session.commit()
        except (OperationalError, ProgrammingError):
            # Database tables may not exist yet before `flask db upgrade`.
            db.session.rollback()
