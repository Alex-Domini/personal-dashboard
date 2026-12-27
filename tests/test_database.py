from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import Depends, FastAPI
from pydantic import ValidationError
from sqlalchemy.engine import Engine
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import database
from app.core.config import Settings


@pytest.fixture
def secret_file() -> Iterator[Path]:
    with TemporaryDirectory(prefix="dashboard-db-test-") as directory:
        yield Path(directory) / "password"


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch, secret_file: Path) -> Settings:
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    for name in Settings.model_fields:
        monkeypatch.delenv(f"DASHBOARD_{name.upper()}", raising=False)
    return Settings(db_password_file=secret_file)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.parametrize(
    "overrides",
    [
        {"db_user": "dashboard_admin"},
        {"db_user": "dashboard_migrator"},
        {"db_port": 0},
        {"db_port": 65536},
    ],
)
def test_invalid_database_settings(
    settings: Settings, overrides: dict[str, str | int]
) -> None:
    with pytest.raises(ValidationError):
        Settings.model_validate(settings.model_dump() | overrides)


@pytest.mark.parametrize("ending", [b"", b"\n"])
def test_database_url(
    settings: Settings, secret_file: Path, ending: bytes
) -> None:
    synthetic_password = b"0123456789abcdef" * 4
    secret_file.write_bytes(synthetic_password + ending)

    url = database.build_database_url(settings)

    assert not settings.db_enabled
    assert url.drivername == "postgresql+asyncpg"
    assert url.username == "dashboard_app"
    assert (url.host, url.port, url.database) == ("db", 5432, "dashboard")
    assert url.password == synthetic_password.decode("ascii")
    assert synthetic_password.decode("ascii") not in str(url)


@pytest.mark.parametrize(
    "contents",
    [
        b"",
        b"a" * 63,
        b"a" * 65,
        b"A" * 64,
        b"g" * 64,
        b"a" * 63 + b"\x00",
        b"\xef\xbb\xbf" + b"a" * 64,
        b"a" * 64 + b"\r\n",
        b"a" * 64 + b"\n\n",
        b"a" * 64 + b"\nb",
    ],
)
def test_invalid_password_file(secret_file: Path, contents: bytes) -> None:
    secret_file.write_bytes(contents)

    with pytest.raises(
        RuntimeError, match=r"^Database password file has an invalid format\.$"
    ):
        database.read_db_password(secret_file)


@pytest.mark.anyio
@pytest.mark.parametrize("contents", [None, b"invalid"])
async def test_database_lifespan_refuses_invalid_secret(
    settings: Settings,
    secret_file: Path,
    contents: bytes | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.main import create_app

    if contents is not None:
        secret_file.write_bytes(contents)
    create_engine = Mock()
    monkeypatch.setattr(database, "create_async_engine", create_engine)
    app = create_app(settings.model_copy(update={"db_enabled": True}))

    with pytest.raises(RuntimeError, match="^Database password file"):
        async with app.router.lifespan_context(app):
            pytest.fail("Application started without a valid secret")

    create_engine.assert_not_called()


@pytest.mark.anyio
async def test_database_disabled_keeps_health_and_returns_503(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.main import create_app

    create_engine = Mock()
    monkeypatch.setattr(database, "create_async_engine", create_engine)
    app = create_app(settings)

    @app.get("/test-session")
    async def session_probe(
        session: Annotated[AsyncSession, Depends(database.get_db_session)],
    ) -> None:
        pytest.fail("A session was injected while the database was disabled")

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://localhost"
        ) as client:
            assert (await client.get("/health")).json() == {"status": "ok"}
            response = await client.get("/test-session")

    assert response.status_code == 503
    assert response.json() == {"detail": "Database unavailable."}
    create_engine.assert_not_called()


@pytest.mark.anyio
async def test_database_engine_hides_query_parameters(
    settings: Settings, secret_file: Path
) -> None:
    from app.main import create_app

    secret_file.write_bytes(b"a" * 64)
    app = create_app(settings.model_copy(update={"db_enabled": True}))

    async with app.router.lifespan_context(app), app.state.db_sessions() as session:
        engine = session.get_bind()
        assert isinstance(engine, Engine)
        assert engine.hide_parameters is True


@pytest.mark.anyio
@pytest.mark.parametrize("request_fails", [False, True])
async def test_session_is_closed_and_engine_disposed(
    settings: Settings,
    secret_file: Path,
    monkeypatch: pytest.MonkeyPatch,
    request_fails: bool,
) -> None:
    from app.main import create_app

    secret_file.write_bytes(b"a" * 64)
    engine = Mock(dispose=AsyncMock())
    create_engine = Mock(return_value=engine)
    session = AsyncMock(spec=AsyncSession)
    session_manager = AsyncMock()
    session_manager.__aenter__.return_value = session
    session_factory = Mock(return_value=session_manager)
    create_sessions = Mock(return_value=session_factory)
    monkeypatch.setattr(database, "create_async_engine", create_engine)
    monkeypatch.setattr(database, "async_sessionmaker", create_sessions)
    app: FastAPI = create_app(settings.model_copy(update={"db_enabled": True}))

    @app.get("/test-session")
    async def session_probe(
        injected: Annotated[AsyncSession, Depends(database.get_db_session)],
    ) -> str:
        assert injected is session
        if request_fails:
            raise RuntimeError("synthetic request failure")
        return "ok"

    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://localhost"
        ) as client:
            response = await client.get("/test-session")

        assert response.status_code == (500 if request_fails else 200)
        session_factory.assert_called_once_with()
        session_manager.__aenter__.assert_awaited_once_with()
        session_manager.__aexit__.assert_awaited_once()
        exit_call = session_manager.__aexit__.await_args
        assert exit_call is not None
        exception_type, exception, traceback = exit_call.args
        if request_fails:
            assert exception_type is RuntimeError
            assert isinstance(exception, RuntimeError)
            assert traceback is not None
        else:
            assert (exception_type, exception, traceback) == (None, None, None)
        engine.dispose.assert_not_awaited()

    engine.dispose.assert_awaited_once_with()
    assert app.state.db_sessions is None
    create_sessions.assert_called_once_with(engine, expire_on_commit=False)
    assert create_engine.call_args.kwargs == {
        "echo": False,
        "hide_parameters": True,
        "pool_size": 5,
        "max_overflow": 0,
        "pool_timeout": 5,
        "pool_pre_ping": True,
        "connect_args": {"timeout": 5},
    }
