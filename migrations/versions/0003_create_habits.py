"""Create habits and daily completions."""

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str = "0002"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "habits",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.String(1000), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("char_length(btrim(name)) > 0", name="ck_habits_name_not_blank"),
        schema="public",
    )
    op.create_table(
        "habit_completions",
        sa.Column("habit_id", sa.BigInteger(), nullable=False),
        sa.Column("completed_on", sa.Date(), nullable=False),
        sa.PrimaryKeyConstraint("habit_id", "completed_on"),
        sa.ForeignKeyConstraint(["habit_id"], ["public.habits.id"], ondelete="CASCADE"),
        schema="public",
    )


def downgrade() -> None:
    op.drop_table("habit_completions", schema="public")
    op.drop_table("habits", schema="public")
