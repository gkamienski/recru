"""offer salary net/gross estimates

Revision ID: c4d8e2f6a9b1
Revises: b7e3c9d1f2a4
Create Date: 2026-11-25 02:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "c4d8e2f6a9b1"
down_revision: str | Sequence[str] | None = "b7e3c9d1f2a4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = ("salary_net_min", "salary_net_max", "salary_gross_min", "salary_gross_max")


def upgrade() -> None:
    """Upgrade schema."""
    for name in _COLUMNS:
        op.add_column("offers", sa.Column(name, sa.Integer(), nullable=True))


def downgrade() -> None:
    """Downgrade schema."""
    for name in reversed(_COLUMNS):
        op.drop_column("offers", name)
