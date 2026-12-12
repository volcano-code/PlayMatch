"""Isolate approved metadata imports and index review targets, including legacy slugs."""

from uuid import uuid4

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade():
    target = op.create_table(
        "metadata_review_target",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("target_id", sa.String(32), nullable=False),
    )
    op.bulk_insert(target, [{"id": 1, "target_id": uuid4().hex}])
    op.create_table(
        "metadata_review_receipts",
        sa.Column("key", sa.String(100), primary_key=True),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.String(40), nullable=False),
        sa.Column("report", sa.JSON(), nullable=False),
    )
    op.create_index("ix_catalog_sources_game_id", "catalog_sources", ["game_id"])
    # Keep existing ambiguous identities visible for explicit rejection, including
    # unsigned AppIDs above 2**31. The lookup uses the same literal JSON path.
    expression = (
        "(payload ->> 'steam_app_id')"
        if op.get_bind().dialect.name == "postgresql"
        else "CAST(json_extract(payload, '$.steam_app_id') AS TEXT)"
    )
    op.create_index("ix_games_steam_app_id", "games", [sa.text(expression)])


def downgrade():
    op.drop_index("ix_games_steam_app_id", table_name="games")
    op.drop_index("ix_catalog_sources_game_id", table_name="catalog_sources")
    op.drop_table("metadata_review_receipts")
    op.drop_table("metadata_review_target")
