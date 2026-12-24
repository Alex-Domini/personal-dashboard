from datetime import date

from sqlalchemy import CheckConstraint, Date, SmallInteger
from sqlalchemy.orm import Mapped, mapped_column

from app.core.base import Base


class TarotDraw(Base):
    __tablename__ = "tarot_draws"
    __table_args__ = (
        CheckConstraint("card_id BETWEEN 1 AND 22", name="ck_tarot_draws_card"),
        {"schema": "public"},
    )

    drawn_for: Mapped[date] = mapped_column(Date, primary_key=True)
    card_id: Mapped[int] = mapped_column(SmallInteger)
