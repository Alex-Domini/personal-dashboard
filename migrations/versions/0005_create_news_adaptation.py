"""Persist news votes and independent category weights."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "news_feedback",
        sa.Column("canonical_url", sa.String(2048), primary_key=True),
        sa.Column("category", sa.String(32), nullable=False),
        sa.Column("direction", sa.SmallInteger(), nullable=False),
        sa.CheckConstraint("direction IN (-1, 1)", name="ck_news_feedback_direction"),
        sa.CheckConstraint(
            "category IN ('technology', 'science', 'space')", name="ck_news_feedback_category"
        ),
        schema="public",
    )
    op.create_table(
        "news_category_weights",
        sa.Column("category", sa.String(32), primary_key=True),
        sa.Column("weight", sa.SmallInteger(), nullable=False),
        sa.CheckConstraint("weight BETWEEN -5 AND 5", name="ck_news_weights_range"),
        sa.CheckConstraint(
            "category IN ('technology', 'science', 'space')", name="ck_news_weights_category"
        ),
        schema="public",
    )


def downgrade() -> None:
    op.drop_table("news_category_weights", schema="public")
    op.drop_table("news_feedback", schema="public")
