from datetime import date
from typing import ClassVar

from sqlalchemy import BigInteger, CheckConstraint, Date, ForeignKey, Identity, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.base import Base


class Habit(Base):
    __tablename__ = "habits"
    __table_args__ = (
        CheckConstraint("char_length(btrim(name)) > 0", name="ck_habits_name_not_blank"),
        {"schema": "public"},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str | None] = mapped_column(String(1000))


class HabitCompletion(Base):
    __tablename__ = "habit_completions"
    __table_args__: ClassVar[dict[str, str]] = {"schema": "public"}

    habit_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("public.habits.id", ondelete="CASCADE"), primary_key=True
    )
    completed_on: Mapped[date] = mapped_column(Date, primary_key=True)
