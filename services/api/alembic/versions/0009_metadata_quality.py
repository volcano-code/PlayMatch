"""Persist bounded metadata source observations independently of catalog writes."""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "metadata_quality_receipts",
        sa.Column("token", sa.String(64), primary_key=True),
        sa.Column("day", sa.Integer(), nullable=False),
        sa.Column("observed_at", sa.Float(), nullable=False),
    )
    op.create_index("ix_metadata_quality_receipts_day", "metadata_quality_receipts", ["day"])
    op.create_table(
        "metadata_quality_daily",
        sa.Column("day", sa.Integer(), primary_key=True),
        sa.Column("provider", sa.String(16), primary_key=True),
        sa.Column("counts", sa.JSON(), nullable=False),
    )


def downgrade():
    op.drop_table("metadata_quality_daily")
    op.drop_index("ix_metadata_quality_receipts_day", table_name="metadata_quality_receipts")
    op.drop_table("metadata_quality_receipts")
