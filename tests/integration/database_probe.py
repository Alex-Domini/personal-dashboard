"""Run inside a Compose service using its installed runtime dependencies."""

import asyncio
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from sqlalchemy import URL, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool
from starlette.requests import Request

from app.core.database import get_db_session, read_db_password
from app.main import app


class RollbackProbe(Exception):
    pass


async def check_migrations(action: str) -> None:
    url = URL.create(
        "postgresql+asyncpg",
        username="dashboard_migrator",
        password=read_db_password(Path("/run/secrets/db_migrator_password")),
        host="db",
        database="dashboard",
    )
    engine = create_async_engine(
        url, poolclass=NullPool, hide_parameters=True, connect_args={"timeout": 5}
    )
    try:
        async with engine.begin() as connection:
            assert await connection.scalar(text("SELECT current_user")) == (
                "dashboard_migrator"
            )
            if action == "head":
                from alembic.config import Config
                from alembic.script import ScriptDirectory

                heads = ScriptDirectory.from_config(Config("alembic.ini")).get_heads()
                revisions = await connection.scalars(
                    text("SELECT version_num FROM dashboard_migrations.alembic_version")
                )
                assert heads and sorted(revisions) == sorted(heads)
            elif action == "create-fixture":
                await connection.execute(
                    text(
                        """
                        CREATE TABLE public.infrastructure_probe (
                            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                            value text NOT NULL
                        )
                        """
                    )
                )
            else:
                raise ValueError("Unknown migration probe")
    finally:
        await engine.dispose()


async def check_application(action: str) -> None:
    request = Request({"type": "http", "app": app})
    session_scope = asynccontextmanager(get_db_session)
    async with app.router.lifespan_context(app):
        if action == "crud":
            async with session_scope(request) as session:
                assert await session.scalar(text("SELECT session_user")) == "dashboard_app"
                assert await session.scalar(text("SELECT current_user")) == "dashboard_app"
                row_id = await session.scalar(
                    text(
                        "INSERT INTO public.infrastructure_probe (value) "
                        "VALUES (:value) RETURNING id"
                    ),
                    {"value": "created"},
                )
                assert isinstance(row_id, int)
                await session.commit()

            select_row = text(
                "SELECT value FROM public.infrastructure_probe WHERE id = :id"
            )
            async with session_scope(request) as session:
                assert await session.scalar(select_row, {"id": row_id}) == "created"
                await session.execute(
                    text("UPDATE public.infrastructure_probe SET value = :value WHERE id = :id"),
                    {"id": row_id, "value": "updated"},
                )
                await session.commit()
            async with session_scope(request) as session:
                assert await session.scalar(select_row, {"id": row_id}) == "updated"
                await session.execute(
                    text("DELETE FROM public.infrastructure_probe WHERE id = :id"),
                    {"id": row_id},
                )
                await session.commit()
            async with session_scope(request) as session:
                assert await session.scalar(select_row, {"id": row_id}) is None

        elif action == "rollback":
            params = {"value": "must roll back"}
            count_rows = text(
                "SELECT count(*) FROM public.infrastructure_probe WHERE value = :value"
            )
            try:
                async with session_scope(request) as session:
                    await session.execute(
                        text(
                            "INSERT INTO public.infrastructure_probe (value) VALUES (:value)"
                        ),
                        params,
                    )
                    assert await session.scalar(count_rows, params) == 1
                    raise RollbackProbe
            except RollbackProbe:
                pass
            async with session_scope(request) as session:
                assert await session.scalar(count_rows, params) == 0

        else:
            commands = {
                "create": "CREATE TABLE public.infrastructure_forbidden (id integer)",
                "alter": "ALTER TABLE public.infrastructure_probe ADD COLUMN extra integer",
                "drop": "DROP TABLE public.infrastructure_probe",
                "truncate": "TRUNCATE TABLE public.infrastructure_probe",
                "migration-schema": "SELECT version_num FROM dashboard_migrations.alembic_version",
            }
            async with session_scope(request) as session:
                if action == "migration-schema":
                    assert not await session.scalar(
                        text(
                            "SELECT has_schema_privilege(current_user, "
                            "'dashboard_migrations', 'USAGE, CREATE')"
                        )
                    )
                try:
                    await session.execute(text(commands[action]))
                except DBAPIError as error:
                    assert getattr(error.orig, "sqlstate", None) == "42501"
                else:
                    raise AssertionError(f"PostgreSQL permitted {action} for dashboard_app")


if __name__ == "__main__":
    service, action = sys.argv[1:]
    asyncio.run(
        check_migrations(action) if service == "migrate" else check_application(action)
    )
