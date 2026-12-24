from collections.abc import Sequence

from sqlalchemy import case, delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.adaptation import NewsCategoryWeight, NewsFeedback
from app.models.news import NewsArticle


class AdaptationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def lock(self) -> None:
        # The same transaction-scoped lock orders all votes and resets for the local user.
        await self.session.execute(select(func.pg_advisory_xact_lock(625813, 1)))

    async def weights(self) -> dict[str, int]:
        result = await self.session.execute(
            select(NewsCategoryWeight.category, NewsCategoryWeight.weight)
        )
        return dict(result.tuples().all())

    async def rank(
        self, scores: dict[str, int], offset: int, limit: int
    ) -> Sequence[NewsArticle]:
        score = case(scores, value=NewsArticle.category, else_=0)
        statement = (
            select(NewsArticle)
            .order_by(score.desc(), NewsArticle.published_at.desc(), NewsArticle.id.desc())
            .offset(offset)
            .limit(limit + 1)
        )
        return (await self.session.scalars(statement)).all()

    async def article_for_vote(self, article_id: int) -> NewsArticle | None:
        return await self.session.scalar(
            select(NewsArticle)
            .where(NewsArticle.id == article_id)
            .with_for_update(read=True, key_share=True)
        )

    async def get_vote(self, canonical_url: str) -> NewsFeedback | None:
        return await self.session.get(NewsFeedback, canonical_url)

    async def article_votes(self, article_ids: list[int]) -> dict[int, int]:
        result = await self.session.execute(
            select(NewsArticle.id, NewsFeedback.direction)
            .join(NewsFeedback, NewsFeedback.canonical_url == NewsArticle.canonical_url)
            .where(NewsArticle.id.in_(article_ids))
        )
        return dict(result.tuples().all())

    async def vote_count(self) -> int:
        return (await self.session.scalars(
            select(func.count()).select_from(NewsFeedback)
        )).one()

    async def record_vote(self, article: NewsArticle, direction: int) -> int:
        self.session.add(NewsFeedback(
            canonical_url=article.canonical_url, category=article.category, direction=direction
        ))
        new_weight = func.greatest(-5, func.least(5, NewsCategoryWeight.weight + direction))
        statement = (
            insert(NewsCategoryWeight)
            .values(category=article.category, weight=direction)
            .on_conflict_do_update(
                index_elements=[NewsCategoryWeight.category], set_={"weight": new_weight}
            )
            .returning(NewsCategoryWeight.weight)
        )
        return (await self.session.scalars(statement)).one()

    async def weight(self, category: str) -> int:
        return await self.session.scalar(
            select(NewsCategoryWeight.weight).where(NewsCategoryWeight.category == category)
        ) or 0

    async def reset(self) -> None:
        await self.session.execute(delete(NewsFeedback))
        await self.session.execute(delete(NewsCategoryWeight))
