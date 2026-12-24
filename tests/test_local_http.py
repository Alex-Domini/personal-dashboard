from collections.abc import AsyncIterator
from unittest.mock import AsyncMock

import httpx
import pytest

from app.core.config import Settings
from app.main import create_app
from app.routers.news import get_news_service
from app.schemas.news import RefreshResult
from app.services.news import NewsService


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def news_service() -> AsyncMock:
    service = AsyncMock(spec=NewsService)
    service.refresh.return_value = RefreshResult(sources={}, last_success_at=None)
    return service


@pytest.fixture
async def client(news_service: AsyncMock) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(Settings.model_construct(db_enabled=False, docs_enabled=False))
    app.dependency_overrides[get_news_service] = lambda: news_service
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8080") as client:
        yield client


@pytest.mark.anyio
@pytest.mark.parametrize(
    "hosts",
    [
        ["external.test"], ["localhost.external.test"], ["localhost:65536"],
        ["localhost:0"], ["localhost:"], ["localhost:port"], ["localhost,127.0.0.1"],
        ["127.0.0.1@localhost"], ["localhost", "127.0.0.1"],
    ],
)
async def test_reject_invalid_host(client: httpx.AsyncClient, hosts: list[str]) -> None:
    response = await client.get("/health", headers=[("Host", host) for host in hosts])
    assert response.status_code == 400
    assert response.json() == {"detail": "Invalid Host"}


@pytest.mark.anyio
@pytest.mark.parametrize(
    "headers",
    [
        [("Origin", "null")],
        [("Origin", "https://127.0.0.1:8080")],
        [("Origin", "https://127.0.0.1:8080"), ("X-Forwarded-Proto", "https")],
        [("Origin", "http://localhost:8080")],
        [("Origin", "http://127.0.0.1:8081")],
        [("Origin", "http://127.0.0.1")],
        [("Origin", "http://127.0.0.1:8080/path")],
        [("Origin", "http://127.0.0.1:8080"), ("Origin", "http://foreign.test")],
        [("Referer", "http://127.0.0.1:8081/path")],
        [("Sec-Fetch-Site", "cross-site")],
        [("Sec-Fetch-Site", "same-site"), ("Origin", "http://127.0.0.1:8080")],
    ],
)
async def test_reject_mismatched_browser_request(
    client: httpx.AsyncClient, news_service: AsyncMock, headers: list[tuple[str, str]]
) -> None:
    response = await client.post("/news/refresh", json={}, headers=headers)
    assert response.status_code == 403
    assert response.json() == {"detail": "Request origin rejected"}
    news_service.refresh.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Origin": "http://127.0.0.1:8080", "Sec-Fetch-Site": "same-origin"},
        {"Referer": "http://127.0.0.1:8080/dashboard"},
        {"Host": "localhost:8080", "Origin": "http://localhost:8080"},
    ],
)
async def test_allow_same_origin_and_existing_clients(
    client: httpx.AsyncClient, news_service: AsyncMock, headers: dict[str, str]
) -> None:
    response = await client.post("/news/refresh", json={}, headers=headers)
    assert response.status_code == 200
    news_service.refresh.assert_awaited_once()
