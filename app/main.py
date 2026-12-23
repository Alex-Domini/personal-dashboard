from functools import partial

from fastapi import FastAPI

from app.core.config import Settings
from app.core.database import database_lifespan
from app.routers.habit import router as habit_router
from app.routers.health import router as health_router
from app.routers.profile import router as profile_router


def create_app(settings: Settings | None = None) -> FastAPI:
    if settings is None:
        settings = Settings()

    application = FastAPI(
        lifespan=partial(database_lifespan, settings=settings),
        debug=False,
        docs_url="/docs" if settings.docs_enabled else None,
        redoc_url="/redoc" if settings.docs_enabled else None,
        openapi_url="/openapi.json" if settings.docs_enabled else None,
    )
    application.include_router(health_router)
    application.include_router(profile_router)
    application.include_router(habit_router)
    return application


app = create_app()
