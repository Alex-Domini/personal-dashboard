"""Store one Tarot card per calendar date."""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tarot_draws",
        sa.Column("drawn_for", sa.Date(), primary_key=True),
        sa.Column("card_id", sa.SmallInteger(), nullable=False),
        sa.CheckConstraint("card_id BETWEEN 1 AND 22", name="ck_tarot_draws_card"),
        schema="public",
    )


def downgrade() -> None:
    op.drop_table("tarot_draws", schema="public")
