"""add langsmith trace links

Revision ID: c4a8d9e12b33
Revises: 9b7c4e2d1a10
Create Date: 2026-12-20 17:50:00.000000

"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "c4a8d9e12b33"
down_revision = "9b7c4e2d1a10"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("agent_decision_traces", schema=None) as batch_op:
        batch_op.add_column(sa.Column("langsmith_run_id", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("langsmith_url", sa.Text(), nullable=True))


def downgrade():
    with op.batch_alter_table("agent_decision_traces", schema=None) as batch_op:
        batch_op.drop_column("langsmith_url")
        batch_op.drop_column("langsmith_run_id")
