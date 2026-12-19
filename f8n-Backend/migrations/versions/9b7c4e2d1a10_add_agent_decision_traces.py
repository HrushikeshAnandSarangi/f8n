"""add agent_decision_traces

Revision ID: 9b7c4e2d1a10
Revises: 432ef9faec68
Create Date: 2026-12-20 01:25:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "9b7c4e2d1a10"
down_revision = "432ef9faec68"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "agent_decision_traces",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=True),
        sa.Column("session_id", sa.Integer(), nullable=True),
        sa.Column("timestamp", sa.DateTime(), nullable=False),
        sa.Column("node_id", sa.String(length=100), nullable=False),
        sa.Column("agent_role", sa.String(length=50), nullable=False),
        sa.Column("provider", sa.String(length=50), nullable=False),
        sa.Column("model", sa.String(length=120), nullable=False),
        sa.Column("tool_calls_json", sa.JSON(), nullable=False),
        sa.Column("decision_json", sa.JSON(), nullable=False),
        sa.Column("guard_status", sa.String(length=20), nullable=False),
        sa.Column("veto_reason", sa.Text(), nullable=True),
        sa.Column("invalid_action", sa.Boolean(), nullable=False),
        sa.Column("latency_ms", sa.Float(), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["backtest_runs.id"]),
        sa.ForeignKeyConstraint(["session_id"], ["paper_sessions.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    with op.batch_alter_table("agent_decision_traces", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_agent_decision_traces_run_id"), ["run_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_agent_decision_traces_session_id"), ["session_id"], unique=False)


def downgrade():
    with op.batch_alter_table("agent_decision_traces", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_agent_decision_traces_session_id"))
        batch_op.drop_index(batch_op.f("ix_agent_decision_traces_run_id"))
    op.drop_table("agent_decision_traces")
