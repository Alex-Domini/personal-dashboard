"""Create the bounded RSS catalogue and its refresh state."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "news_articles",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("source", sa.String(32), nullable=False),
        sa.Column("url", sa.String(2048), nullable=False),
        sa.Column("canonical_url", sa.String(2048), unique=True, nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("category", sa.String(32), nullable=False),
        sa.CheckConstraint(
            "category IN ('technology', 'science', 'space')", name="ck_news_articles_category"
        ),
        schema="public",
    )
    state = op.create_table(
        "news_refresh_state",
        sa.Column("id", sa.SmallInteger(), primary_key=True, autoincrement=False),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True)),
        sa.Column("last_success_at", sa.DateTime(timezone=True)),
        sa.Column("outcomes", JSONB(), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_news_refresh_singleton"),
        schema="public",
    )
    op.bulk_insert(state, [{"id": 1, "outcomes": {}}])


def downgrade() -> None:
    op.drop_table("news_refresh_state", schema="public")
    op.drop_table("news_articles", schema="public")
