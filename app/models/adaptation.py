from sqlalchemy import CheckConstraint, SmallInteger, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.base import Base


class NewsFeedback(Base):
    __tablename__ = "news_feedback"
    __table_args__ = (
        CheckConstraint("direction IN (-1, 1)", name="ck_news_feedback_direction"),
        CheckConstraint(
            "category IN ('technology', 'science', 'space')", name="ck_news_feedback_category"
        ),
        {"schema": "public"},
    )

    # The stable article URL keeps a vote valid when the catalogue evicts the article.
    canonical_url: Mapped[str] = mapped_column(String(2048), primary_key=True)
    category: Mapped[str] = mapped_column(String(32))
    direction: Mapped[int] = mapped_column(SmallInteger)


class NewsCategoryWeight(Base):
    __tablename__ = "news_category_weights"
    __table_args__ = (
        CheckConstraint("weight BETWEEN -5 AND 5", name="ck_news_weights_range"),
        CheckConstraint(
            "category IN ('technology', 'science', 'space')", name="ck_news_weights_category"
        ),
        {"schema": "public"},
    )

    category: Mapped[str] = mapped_column(String(32), primary_key=True)
    weight: Mapped[int] = mapped_column(SmallInteger)
