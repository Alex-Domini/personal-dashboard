from collections.abc import Sequence
from datetime import datetime, timedelta

from sqlalchemy import delete, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.news import NewsArticle, NewsRefreshState

CATALOGUE_LIMIT = 1000
REFRESH_INTERVAL = timedelta(minutes=5)


class NewsRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, offset: int, limit: int) -> Sequence[NewsArticle]:
        statement = (
            select(NewsArticle)
            .order_by(NewsArticle.published_at.desc(), NewsArticle.id.desc())
            .offset(offset)
            .limit(limit + 1)
        )
        return (await self.session.scalars(statement)).all()

    async def has_articles(self) -> bool:
        return await self.session.scalar(select(NewsArticle.id).limit(1)) is not None

    async def state(self) -> NewsRefreshState:
        return (await self.session.scalars(select(NewsRefreshState))).one()

    async def reserve_refresh(self, now: datetime) -> bool:
        statement = (
            update(NewsRefreshState)
            .where(or_(
                NewsRefreshState.last_attempt_at.is_(None),
                NewsRefreshState.last_attempt_at <= now - REFRESH_INTERVAL,
            ))
            .values(last_attempt_at=now)
            .returning(NewsRefreshState.id)
        )
        return await self.session.scalar(statement) is not None

    async def finish_refresh(
        self, started: datetime, outcomes: dict[str, str], success: datetime | None,
        articles: list[dict[str, str | datetime]],
    ) -> NewsRefreshState | None:
        values: dict[str, dict[str, str] | datetime] = {"outcomes": outcomes}
        if success is not None:
            values["last_success_at"] = success
        statement = (
            update(NewsRefreshState)
            .where(NewsRefreshState.last_attempt_at == started)
            .values(**values)
            .returning(NewsRefreshState)
        )
        state = (await self.session.scalars(statement)).one_or_none()
        if state is None or not articles:
            return state
        await self.session.execute(
            insert(NewsArticle).values(articles).on_conflict_do_nothing(
                index_elements=[NewsArticle.canonical_url]
            )
        )
        old_ids = (
            select(NewsArticle.id)
            .order_by(NewsArticle.published_at.desc(), NewsArticle.id.desc())
            .offset(CATALOGUE_LIMIT)
        )
        await self.session.execute(delete(NewsArticle).where(NewsArticle.id.in_(old_ids)))
        return state
