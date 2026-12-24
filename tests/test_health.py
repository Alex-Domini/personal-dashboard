from collections.abc import Callable

import httpx
import pytest
from fastapi import FastAPI

from app.core.config import Settings

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def app_factory(monkeypatch: pytest.MonkeyPatch) -> Callable[..., FastAPI]:
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    monkeypatch.delenv("DASHBOARD_DOCS_ENABLED", raising=False)
    from app.main import create_app

    return create_app


async def test_health(app_factory: Callable[..., FastAPI]) -> None:
    transport = httpx.ASGITransport(app=app_factory())
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        response = await client.get("/health")
        assert (await client.post("/health")).status_code == 405

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert response.headers["content-type"] == "application/json"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"


async def test_docs_and_debug_are_disabled_by_default(
    app_factory: Callable[..., FastAPI],
) -> None:
    application = app_factory()
    assert application.debug is False

    transport = httpx.ASGITransport(app=application)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        for path in ("/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"):
            assert (await client.get(path)).status_code == 404


async def test_docs_can_be_enabled(app_factory: Callable[..., FastAPI]) -> None:
    application = app_factory(Settings(_env_file=None, docs_enabled=True))

    transport = httpx.ASGITransport(app=application)
    async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
        assert (await client.get("/docs")).status_code == 200
        assert (await client.get("/redoc")).status_code == 200
        schema = await client.get("/openapi.json")

    assert schema.status_code == 200
    assert "get" in schema.json()["paths"]["/health"]
