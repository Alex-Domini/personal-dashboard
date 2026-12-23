from datetime import date

from sqlalchemy import CheckConstraint, Date, SmallInteger, String
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from app.core.base import Base


class Profile(Base):
    __tablename__ = "user_profile"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_user_profile_singleton"),
        CheckConstraint("cardinality(interests) <= 20", name="ck_user_profile_interests_count"),
        {"schema": "public"},
    )

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    birth_date: Mapped[date] = mapped_column(Date)
    interests: Mapped[list[str]] = mapped_column(ARRAY(String(64)))
