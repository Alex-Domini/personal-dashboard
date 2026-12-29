import asyncio
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.rss import FEEDS, Feed, FeedArticle, FeedUnavailable, RSSClient
from app.repositories.news import NewsRepository
from app.schemas.news import NewsItem, NewsPage, RefreshResult, SourceOutcome

logger = logging.getLogger(__name__)


class RefreshUnavailable(Exception):
    pass


async def load_feed(client: RSSClient, feed: Feed) -> tuple[SourceOutcome, list[FeedArticle]]:
    try:
        articles = await client.fetch(feed)
    except FeedUnavailable:
        return "unavailable", []
    # Isolate unexpected failures to one feed and log only the error type.
    except Exception as error:  # noqa: BLE001
        logger.error("Unexpected RSS failure for %s (%s)", feed.code, type(error).__name__)
        return "unavailable", []
    return ("ok" if articles else "empty"), articles


class NewsService:
    def __init__(self, repository: NewsRepository, session: AsyncSession, client: RSSClient) -> None:
        self.repository = repository
        self.session = session
        self.client = client

    async def list(self, offset: int, limit: int) -> NewsPage:
        rows = await self.repository.get(offset, limit)
        state = await self.repository.state()
        has_articles = bool(rows) or (offset > 0 and await self.repository.has_articles())
        fresh = (
            "ok" in state.outcomes.values()
            and state.last_success_at is not None
            and datetime.now(UTC) - state.last_success_at <= timedelta(minutes=15)
        )
        return NewsPage(
            items=[NewsItem.model_validate(row) for row in rows[:limit]],
            next_offset=offset + limit if len(rows) > limit else None,
            mode=("fresh" if fresh else "cached") if has_articles else "empty",
            last_success_at=state.last_success_at,
            sources={feed.code: state.outcomes.get(feed.code, "not_checked") for feed in FEEDS},
        )

    async def refresh(self) -> RefreshResult:
        started = datetime.now(UTC)
        async with self.session.begin():
            if not await self.repository.reserve_refresh(started):
                raise RefreshUnavailable

        # Release the database transaction before waiting for publishers.
        results = await asyncio.gather(*(load_feed(self.client, feed) for feed in FEEDS))
        outcomes: dict[str, SourceOutcome] = {}
        articles: list[dict[str, str | datetime]] = []
        for feed, (outcome, items) in zip(FEEDS, results, strict=True):
            outcomes[feed.code] = outcome
            articles.extend(
                {
                    "source": feed.name, "category": feed.category, "title": item.title,
                    "url": item.url, "canonical_url": item.canonical_url,
                    "published_at": item.published_at,
                }
                for item in items
            )
        success = datetime.now(UTC) if articles else None
        async with self.session.begin():
            state = await self.repository.finish_refresh(started, dict(outcomes), success, articles)
            if state is None:
                raise RefreshUnavailable
            return RefreshResult(sources=outcomes, last_success_at=state.last_success_at)
