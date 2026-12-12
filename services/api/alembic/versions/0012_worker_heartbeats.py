"""Observe persistent recommendation worker processes independently of task leases."""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "recommendation_worker_heartbeats",
        sa.Column("process_key", sa.String(32), primary_key=True),
        sa.Column("seen_at", sa.Float(), nullable=False),
    )
    op.create_index(
        "ix_recommendation_worker_heartbeats_seen_at",
        "recommendation_worker_heartbeats",
        ["seen_at"],
    )


def downgrade():
    op.drop_table("recommendation_worker_heartbeats")
