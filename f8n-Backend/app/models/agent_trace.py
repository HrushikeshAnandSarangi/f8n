from datetime import datetime, timezone

from app.extensions import db


def _utc_now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class AgentDecisionTrace(db.Model):
    """Per-tick audit log of an agent node's tool calls, reasoning, latency, and guard outcome."""

    __tablename__ = "agent_decision_traces"

    id = db.Column(db.Integer, primary_key=True)
    run_id = db.Column(db.Integer, db.ForeignKey("backtest_runs.id"), nullable=True, index=True)
    session_id = db.Column(db.Integer, db.ForeignKey("paper_sessions.id"), nullable=True, index=True)
    timestamp = db.Column(db.DateTime, default=_utc_now_naive, nullable=False)
    node_id = db.Column(db.String(100), nullable=False)
    agent_role = db.Column(db.String(50), nullable=False)
    provider = db.Column(db.String(50), nullable=False)
    model = db.Column(db.String(120), nullable=False)
    tool_calls_json = db.Column(db.JSON, nullable=False, default=list)
    decision_json = db.Column(db.JSON, nullable=False, default=dict)
    guard_status = db.Column(db.String(20), nullable=False, default="none")  # none | approved | vetoed
    veto_reason = db.Column(db.Text, nullable=True)
    invalid_action = db.Column(db.Boolean, nullable=False, default=False)
    latency_ms = db.Column(db.Float, nullable=False, default=0.0)
    langsmith_run_id = db.Column(db.String(64), nullable=True)
    langsmith_url = db.Column(db.Text, nullable=True)

    def to_dict(self):
        return {
            "id": self.id,
            "run_id": self.run_id,
            "session_id": self.session_id,
            "timestamp": self.timestamp.isoformat(),
            "node_id": self.node_id,
            "agent_role": self.agent_role,
            "provider": self.provider,
            "model": self.model,
            "tool_calls": self.tool_calls_json,
            "decision": self.decision_json,
            "guard_status": self.guard_status,
            "veto_reason": self.veto_reason,
            "invalid_action": self.invalid_action,
            "latency_ms": self.latency_ms,
            "langsmith_run_id": self.langsmith_run_id,
            "langsmith_url": self.langsmith_url,
        }
