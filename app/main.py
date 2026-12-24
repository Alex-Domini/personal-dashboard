from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.clients.rss import RSSClient
from app.core.config import Settings
from app.core.database import database_lifespan
from app.core.local_http import LocalHTTPMiddleware
from app.routers.dashboard import router as dashboard_router
from app.routers.entertainment import router as entertainment_router
from app.routers.habit import router as habit_router
from app.routers.health import router as health_router
from app.routers.news import router as news_router
from app.routers.profile import router as profile_router


def create_app(settings: Settings | None = None) -> FastAPI:
    if settings is None:
        settings = Settings()

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        async with database_lifespan(application, settings=settings):
            client = RSSClient()
            application.state.rss_client = client
            try:
                yield
            finally:
                application.state.rss_client = None
                await client.close()

    application = FastAPI(
        lifespan=lifespan,
        debug=False,
        docs_url="/docs" if settings.docs_enabled else None,
        redoc_url="/redoc" if settings.docs_enabled else None,
        openapi_url="/openapi.json" if settings.docs_enabled else None,
    )
    application.add_middleware(LocalHTTPMiddleware)
    application.include_router(health_router)
    application.include_router(profile_router)
    application.include_router(habit_router)
    application.include_router(news_router)
    application.include_router(entertainment_router)
    application.include_router(dashboard_router)
    application.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    return application


app = create_app()
