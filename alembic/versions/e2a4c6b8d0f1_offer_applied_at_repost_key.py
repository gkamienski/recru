"""offer_applied_at_repost_key

Revision ID: e2a4c6b8d0f1
Revises: d5e7f9a1b3c6
Create Date: 2026-12-06 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from app.ingestion.repost import compute_repost_key

# revision identifiers, used by Alembic.
revision: str = "e2a4c6b8d0f1"
down_revision: str | Sequence[str] | None = "d5e7f9a1b3c6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("offers", sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("offers", sa.Column("repost_key", sa.String(length=64), nullable=True))
    op.create_index(op.f("ix_offers_repost_key"), "offers", ["repost_key"], unique=False)

    # Offers marked applied before this column existed get their last update as the best
    # available guess of when that happened.
    op.execute("UPDATE offers SET applied_at = updated_at WHERE applied AND applied_at IS NULL")

    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT id, title, company FROM offers")).all()
    if rows:
        bind.execute(
            sa.text("UPDATE offers SET repost_key = :key WHERE id = :id"),
            [{"id": row.id, "key": compute_repost_key(row.title, row.company)} for row in rows],
        )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(op.f("ix_offers_repost_key"), table_name="offers")
    op.drop_column("offers", "repost_key")
    op.drop_column("offers", "applied_at")
