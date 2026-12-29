import base64
import hashlib
from datetime import UTC, date, datetime
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from app.core.config import Settings
from app.main import create_app
from app.routers.habit import get_habit_service
from app.routers.news import get_adaptation_service, get_news_service
from app.routers.profile import get_profile_service
from app.schemas.adaptation import (
    Recommendation,
    RecommendationPage,
    RecommendationReason,
)
from app.schemas.habit import HabitDayPage, HabitStatus
from app.schemas.news import NewsPage
from app.schemas.profile import ProfileRead
from app.services.adaptation import AdaptationService
from app.services.habit import HabitService
from app.services.news import NewsService
from app.services.profile import ProfileService
from scripts.build_frontend import HTMX_ASSET, verify_htmx


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_dashboard_shell_csp_and_local_assets() -> None:
    app = create_app(Settings.model_construct(db_enabled=False, docs_enabled=False))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        page = await client.get("/")
        assert page.status_code == 200 and '<html lang="ru">' in page.text
        assert page.headers["cache-control"] == "no-store"
        csp = page.headers["content-security-policy"]
        assert "frame-ancestors 'none'" in csp and "connect-src 'self'" in csp
        assert "unsafe-inline" not in csp and "unsafe-eval" not in csp
        assert '"allowEval":false' in page.text and '"historyCacheSize":0' in page.text
        digest = hashlib.sha256(HTMX_ASSET.read_bytes()).digest()
        integrity = base64.b64encode(digest).decode("ascii")
        assert f'integrity="sha256-{integrity}"' in page.text
        assert 'id="die" data-value=' not in page.text
        for path in (
            "/static/css/dashboard.css",
            "/static/vendor/htmx-2.0.10.min.js",
            "/static/js/dashboard.js",
        ):
            assert path in page.text
            assert (await client.get(path)).status_code == 200
        assert (await client.get("/ui/profile")).status_code == 503
        assert (await client.get("/static/aura-reference.png")).status_code == 404
        assert (await client.get("/", headers={"Host": "outside.test"})).status_code == 400


def test_htmx_integrity_rejects_modified_copy(tmp_path: Path) -> None:
    verify_htmx(HTMX_ASSET)
    modified = tmp_path / HTMX_ASSET.name
    modified.write_bytes(HTMX_ASSET.read_bytes() + b"\n")
    with pytest.raises(SystemExit, match="failed SHA-256 verification"):
        verify_htmx(modified)


@pytest.mark.anyio
async def test_fragments_escape_data_and_restore_actual_progress_and_votes() -> None:
    day = date(2026, 12, 24)
    external_title = '<img src=x onerror="alert(1)">'
    app = create_app(Settings.model_construct(db_enabled=False, docs_enabled=False))
    profiles = AsyncMock(spec=ProfileService)
    profiles.get.return_value = ProfileRead(
        birth_date=date(2000, 1, 3), interests=['</textarea><script>alert(1)</script>'],
        age=26, zodiac_sign="capricorn",
    )
    habits = AsyncMock(spec=HabitService)
    habits.list_for_day.return_value = HabitDayPage(
        date=day, items=[HabitStatus(id=3, name='<img src=x alt="name">', description=None,
                                     completed=True)], next_after_id=3,
    )
    habits.calendar_summary.return_value = (30, {day: 15})
    feeds = AsyncMock(spec=NewsService)
    feeds.list.return_value = NewsPage(
        items=[], next_offset=None, mode="cached", last_success_at=None,
        sources={"nasa": "unavailable"},
    )
    adaptation = AsyncMock(spec=AdaptationService)
    adaptation.recommendations.return_value = RecommendationPage(
        profile_exists=True, next_offset=None, items=[
            Recommendation(
                id=1, title=external_title, source="NASA", url="javascript:alert(1)",
                category="technology", published_at=datetime.now(UTC), score=5,
                reason=RecommendationReason(matches_interest=True, base_weight=5, adaptation_weight=0),
            )
        ],
    )
    adaptation.article_votes.return_value = {1: 1}
    app.dependency_overrides.update({
        get_profile_service: lambda: profiles,
        get_habit_service: lambda: habits,
        get_news_service: lambda: feeds,
        get_adaptation_service: lambda: adaptation,
    })
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://localhost"
    ) as client:
        calendar = await client.get("/ui/calendar?date=2026-12-24")
        assert calendar.status_code == 200
        assert 'value="15" max="30"' in calendar.text and "Выполнено 15 из 30" in calendar.text
        assert "&lt;img" in calendar.text and '<img src=x' not in calendar.text
        profile = await client.get("/ui/profile")
        assert "&lt;/textarea&gt;" in profile.text and "<script>alert" not in profile.text
        news = await client.get("/ui/news")
        assert news.status_code == 200
        assert "Сохранённые новости" in news.text and 'aria-pressed="true"' in news.text
        assert 'href="javascript:' not in news.text and external_title not in news.text
        assert "&lt;img" in news.text
        assert (await client.get("/ui/calendar?date=today")).status_code == 422
