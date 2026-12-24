"""Exercise refresh and retention under the real application database role."""

import asyncio
import sys
from datetime import UTC, datetime
from unittest.mock import patch

from sqlalchemy import text

from app.clients import rss
from app.clients.rss import Feed, FeedArticle, FeedUnavailable, RSSClient, parse_feed
from app.main import app
from app.repositories.news import NewsRepository
from app.services.news import NewsService, RefreshUnavailable


class TestFeed(RSSClient):
    def __init__(self, available: bool) -> None:
        self.available = available

    async def fetch(self, feed: Feed) -> list[FeedArticle]:
        if self.available and feed.code == "cern":
            return parse_feed(feed, b'<?xml version="1.0" encoding="unknown-encoding"?><rss/>')
        if not self.available or feed.code != "nasa":
            raise FeedUnavailable
        url = "https://www.nasa.gov/integration-fixture"
        return [FeedArticle("Synthetic integration headline", url, url, datetime.now(UTC))]


async def main() -> None:
    async with app.router.lifespan_context(app):
        sessions = app.state.db_sessions
        async with sessions.begin() as session:
            await session.execute(text(
                """
                INSERT INTO public.news_articles
                    (title, source, url, canonical_url, category, published_at)
                SELECT 'Synthetic archived headline', 'NASA',
                       'https://www.nasa.gov/integration-archive/' || number,
                       'https://www.nasa.gov/integration-archive/' || number,
                       'technology', TIMESTAMPTZ '2000-01-01 00:00:00Z'
                FROM generate_series(1, 1000) AS number
                ON CONFLICT (canonical_url) DO NOTHING
                """
            ))

        async def refresh(available: bool) -> None:
            async with sessions() as session:
                result = await NewsService(NewsRepository(session), session, TestFeed(available)).refresh()
                if available:
                    assert result.sources == {"nasa": "ok", "cern": "unavailable", "esa": "unavailable"}

        concurrent = await asyncio.gather(refresh(True), refresh(True), return_exceptions=True)
        assert sum(isinstance(result, RefreshUnavailable) for result in concurrent) == 1
        assert concurrent.count(None) == 1
        async with sessions.begin() as session:
            assert await session.scalar(text("SELECT count(*) FROM public.news_articles")) == 1000
            await session.execute(text(
                "UPDATE public.news_refresh_state SET last_attempt_at = NULL"
            ))
        await refresh(False)
        async with sessions() as session:
            page = await NewsService(NewsRepository(session), session, TestFeed(False)).list(0, 1)
            assert page.mode == "cached"
            assert page.next_offset == 1
            assert page.items[0].url == "https://www.nasa.gov/integration-fixture"
            assert set(page.sources.values()) == {"unavailable"}

        # Preserve other news fixtures while removing this test's synthetic catalogue.
        async with sessions.begin() as session:
            await session.execute(text(
                "DELETE FROM public.news_articles WHERE url LIKE 'https://www.nasa.gov/integration-%'"
            ))
            await session.execute(text(
                "UPDATE public.news_refresh_state "
                "SET last_success_at = NULL, last_attempt_at = NULL, outcomes = '{}'"
            ))


async def check_dns_cleanup() -> None:
    spawn = asyncio.create_subprocess_exec
    children = asyncio.Queue()

    async def launch(*_args, **kwargs):
        child = await spawn(sys.executable, "-c", "import time; time.sleep(60)", **kwargs)
        children.put_nowait(child)
        return child

    with patch.object(rss.asyncio, "create_subprocess_exec", launch):
        async with app.router.lifespan_context(app):
            client = app.state.rss_client
            with patch.object(rss, "DNS_TIMEOUT", 0.4):
                timed_out = asyncio.create_task(client.fetch(rss.FEEDS[0]))
                child = await asyncio.wait_for(children.get(), 3)
                result = await asyncio.gather(timed_out, return_exceptions=True)
                assert isinstance(result[0], FeedUnavailable) and child.returncode is not None
            interrupted = asyncio.create_task(client.fetch(rss.FEEDS[0]))
            child = await asyncio.wait_for(children.get(), 3)
            assert child.returncode is None
        result = await asyncio.gather(interrupted, return_exceptions=True)
        assert isinstance(result[0], FeedUnavailable) and child.returncode is not None
        assert not client.jobs


async def run() -> None:
    await main()
    await check_dns_cleanup()


asyncio.run(run())
