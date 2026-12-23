"""Create the singleton user profile."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import ARRAY

revision: str = "0002"
down_revision: str = "0001"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "user_profile",
        sa.Column("id", sa.SmallInteger(), nullable=False, autoincrement=False),
        sa.Column("birth_date", sa.Date(), nullable=False),
        sa.Column("interests", ARRAY(sa.String(64)), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("id = 1", name="ck_user_profile_singleton"),
        sa.CheckConstraint(
            "cardinality(interests) <= 20", name="ck_user_profile_interests_count"
        ),
        schema="public",
    )


def downgrade() -> None:
    op.drop_table("user_profile", schema="public")
