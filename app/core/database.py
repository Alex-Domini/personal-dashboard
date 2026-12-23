import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from starlette.concurrency import run_in_threadpool

from app.core.config import Settings


def read_db_password(path: Path) -> str:
    try:
        with path.open("rb") as secret_file:
            contents = secret_file.read(66)
    except OSError:
        raise RuntimeError(
            "Database password file could not be read."
        ) from None

    if re.fullmatch(rb"[0-9a-f]{64}\n?", contents) is None:
        raise RuntimeError("Database password file has an invalid format.")

    return contents.removesuffix(b"\n").decode("ascii")


def build_database_url(settings: Settings) -> URL:
    return URL.create(
        drivername="postgresql+asyncpg",
        username=settings.db_user,
        password=read_db_password(settings.db_password_file),
        host=settings.db_host,
        port=settings.db_port,
        database=settings.db_name,
    )


@asynccontextmanager
async def database_lifespan(
    application: FastAPI, *, settings: Settings
) -> AsyncIterator[None]:
    if not settings.db_enabled:
        yield
        return

    url = await run_in_threadpool(build_database_url, settings)
    engine = create_async_engine(
        url,
        echo=False,
        hide_parameters=True,
        pool_size=5,
        max_overflow=0,
        pool_timeout=5,
        pool_pre_ping=True,
        connect_args={"timeout": 5},
    )
    try:
        application.state.db_sessions = async_sessionmaker(
            engine, expire_on_commit=False
        )
        yield
    finally:
        application.state.db_sessions = None
        await engine.dispose()


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    sessions: async_sessionmaker[AsyncSession] | None = getattr(
        request.app.state, "db_sessions", None
    )
    if sessions is None:
        raise HTTPException(status_code=503, detail="Database unavailable.")

    async with sessions() as session:
        yield session
