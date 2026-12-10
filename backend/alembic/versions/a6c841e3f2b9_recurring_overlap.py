"""Persist overlap confirmation for weekly bookings."""

import sqlalchemy as sa
from alembic import op

revision = "a6c841e3f2b9"
down_revision = "e5f0b3c8a2d4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "recurring_series",
        sa.Column("allow_overlap", sa.Boolean(), server_default=sa.false(), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("recurring_series", "allow_overlap")
