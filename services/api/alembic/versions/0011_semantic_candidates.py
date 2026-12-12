"""Bind active vector snapshots to a validated search revision and document manifest."""

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade():
    # Older active snapshots need explicit validation before large-catalog use.
    op.add_column("embedding_pointer", sa.Column("search_revision", sa.BigInteger()))
    op.add_column("embedding_pointer", sa.Column("manifest_hash", sa.String(64)))


def downgrade():
    op.drop_column("embedding_pointer", "manifest_hash")
    op.drop_column("embedding_pointer", "search_revision")
