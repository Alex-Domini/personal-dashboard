"""Check vote concurrency, weight caps and catalogue eviction in PostgreSQL."""

import asyncio
from datetime import UTC, datetime

from sqlalchemy import text

from app.clients.rss import Feed, FeedArticle, FeedUnavailable, RSSClient
from app.main import app
from app.repositories.adaptation import AdaptationRepository
from app.repositories.news import NewsRepository
from app.repositories.profile import ProfileRepository
from app.services.adaptation import (
    MAX_FEEDBACK,
    AdaptationService,
    ArticleNotFound,
    FeedbackConflict,
    FeedbackLimitReached,
)
from app.services.news import NewsService

ROOT = "https://www.nasa.gov/adaptation-fixture/"


class RetentionFeed(RSSClient):
    def __init__(self) -> None:
        pass

    async def fetch(self, feed: Feed) -> list[FeedArticle]:
        if feed.code != "nasa":
            raise FeedUnavailable
        url = ROOT + "fresh"
        return [FeedArticle("Synthetic retention headline", url, url, datetime.now(UTC))]


async def main() -> None:
    async with app.router.lifespan_context(app):
        sessions = app.state.db_sessions

        def service(session) -> AdaptationService:
            return AdaptationService(AdaptationRepository(session), ProfileRepository(session), session)

        async def vote(article_id: int, direction: str = "interesting"):
            async with sessions() as session:
                return await service(session).vote(article_id, direction)

        async def reset() -> None:
            async with sessions() as session:
                await service(session).reset()

        async with sessions.begin() as session:
            ids = (await session.scalars(text(
                """
                INSERT INTO public.news_articles
                    (title, source, url, canonical_url, category, published_at)
                SELECT 'Synthetic adaptation headline', 'NASA',
                       :root || number, :root || number,
                       CASE WHEN number < 8 THEN 'technology' ELSE 'science' END,
                       TIMESTAMPTZ '2000-01-01 00:00:00Z'
                FROM generate_series(1, 8) AS number
                RETURNING id
                """
            ), {"root": ROOT})).all()

        results = await asyncio.gather(vote(ids[0]), vote(ids[0]))
        assert sorted(result.applied for result in results) == [False, True]
        assert all(result.adaptation_weight == 1 for result in results)
        try:
            await vote(ids[0], "not_interesting")
        except FeedbackConflict:
            pass
        else:
            raise AssertionError("A conflicting vote was accepted")

        await asyncio.gather(*(vote(article_id) for article_id in ids[1:7]))
        async with sessions() as session:
            assert await AdaptationRepository(session).weights() == {"technology": 5}
        await asyncio.gather(reset(), vote(ids[7], "not_interesting"))
        async with sessions() as session:
            weights = await AdaptationRepository(session).weights()
            count = await session.scalar(text("SELECT count(*) FROM public.news_feedback"))
            assert (weights, count) in [({}, 0), ({"science": -1}, 1)]
        await reset()
        await vote(ids[0])

        async with sessions.begin() as session:
            await session.execute(text(
                """
                INSERT INTO public.news_articles
                    (title, source, url, canonical_url, category, published_at)
                SELECT 'Synthetic archive', 'NASA', :root || 'new/' || number,
                       :root || 'new/' || number, 'technology', TIMESTAMPTZ '2001-01-01 00:00:00Z'
                FROM generate_series(1, 1000) AS number
                """
            ), {"root": ROOT})
        async with sessions() as session:
            await NewsService(NewsRepository(session), session, RetentionFeed()).refresh()
        try:
            await vote(ids[0])
        except ArticleNotFound:
            pass
        else:
            raise AssertionError("The oldest article was not evicted")

        async with sessions.begin() as session:
            assert await AdaptationRepository(session).weights() == {"technology": 1}
            replay_id = await session.scalar(text(
                """
                INSERT INTO public.news_articles
                    (title, source, url, canonical_url, category, published_at)
                VALUES ('Synthetic reimport', 'NASA', :url, :url, 'technology', now())
                RETURNING id
                """
            ), {"url": ROOT + "1"})
        replay = await vote(replay_id)
        assert not replay.applied and replay.adaptation_weight == 1
        async with sessions.begin() as session:
            await session.execute(text(
                """
                INSERT INTO public.news_feedback (canonical_url, category, direction)
                SELECT :root || 'old/' || number, 'science', 1
                FROM generate_series(1, :count) AS number
                """
            ), {"root": ROOT, "count": MAX_FEEDBACK - 2})
            await session.execute(text(
                "INSERT INTO public.news_category_weights (category, weight) VALUES ('science', 5)"
            ))
            candidates = (await session.scalars(text(
                "SELECT id FROM public.news_articles WHERE url LIKE :prefix ORDER BY id LIMIT 2"
            ), {"prefix": ROOT + "new/%"})).all()
        final_votes = await asyncio.gather(*(vote(article) for article in candidates), return_exceptions=True)
        assert sum(isinstance(result, FeedbackLimitReached) for result in final_votes) == 1
        assert sum(getattr(result, "applied", False) for result in final_votes) == 1
        replay_at_limit = await vote(replay_id)
        assert not replay_at_limit.applied and replay_at_limit.adaptation_weight == 2
        async with sessions() as session:
            repository = AdaptationRepository(session)
            assert await repository.vote_count() == MAX_FEEDBACK
            assert await repository.weights() == {"technology": 2, "science": 5}
        await reset()
        async with sessions.begin() as session:
            await session.execute(
                text("DELETE FROM public.news_articles WHERE url LIKE :prefix"),
                {"prefix": ROOT + "%"},
            )
            await session.execute(text(
                "UPDATE public.news_refresh_state "
                "SET last_success_at = NULL, last_attempt_at = NULL, outcomes = '{}'"
            ))


asyncio.run(main())
