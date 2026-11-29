"""offer closed_at

Revision ID: b7e3c9d1f2a4
Revises: a1c2d4e6f8b0
Create Date: 2026-11-25 01:30:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "b7e3c9d1f2a4"
down_revision: str | Sequence[str] | None = "a1c2d4e6f8b0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column("offers", sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("offers", "closed_at")
