import asyncio
from pathlib import Path

from alembic import context
from alembic.util import CommandError
from asyncpg import PostgresError
from sqlalchemy import URL, Connection, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.core.base import Base
from app.core.database import read_db_password
from app.models import habit, profile  # noqa: F401  -- register models on Base.metadata

VERSION_SCHEMA = "dashboard_migrations"
MIGRATOR_SECRET = Path("/run/secrets/db_migrator_password")


def check_version_table(connection: Connection) -> None:
    access = connection.execute(
        text(
            """
            SELECT relowner = 'dashboard_migrator'::regrole AS owner_ok,
                   has_table_privilege(
                       'dashboard_app', oid,
                       'SELECT, INSERT, UPDATE, DELETE, TRUNCATE, '
                       'REFERENCES, TRIGGER'
                   ) AS app_has_access,
                   has_any_column_privilege(
                       'dashboard_app', oid, 'SELECT, INSERT, UPDATE, REFERENCES'
                   ) AS app_has_column_access
            FROM pg_class
            WHERE oid = to_regclass('dashboard_migrations.alembic_version')
            """
        )
    ).one_or_none()
    if access is not None and (
        not access.owner_ok or access.app_has_access or access.app_has_column_access
    ):
        raise CommandError("The Alembic version table has unexpected permissions.")


def run_migrations(connection: Connection) -> None:
    current_user = connection.execute(text("SELECT current_user")).scalar_one()
    if current_user != "dashboard_migrator":
        raise CommandError("Migrations require the dashboard_migrator role.")

    schema = connection.execute(
        text(
            """
            SELECT nspowner = 'dashboard_migrator'::regrole AS owner_ok,
                   has_schema_privilege('dashboard_app', oid, 'USAGE, CREATE')
                       OR pg_has_role(
                           'dashboard_app', 'dashboard_migrator', 'MEMBER'
                       )
                       AS app_has_access
            FROM pg_namespace
            WHERE nspname = :schema
            """
        ),
        {"schema": VERSION_SCHEMA},
    ).one_or_none()
    if schema is None or not schema.owner_ok or schema.app_has_access:
        raise CommandError(
            "The migration schema is missing or has unsafe permissions."
        )

    check_version_table(connection)
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        version_table_schema=VERSION_SCHEMA,
    )
    with context.begin_transaction():
        context.run_migrations()
    check_version_table(connection)


async def run_online() -> None:
    try:
        password = read_db_password(MIGRATOR_SECRET)
    except RuntimeError as error:
        raise CommandError(str(error)) from None

    url = URL.create(
        "postgresql+asyncpg",
        username="dashboard_migrator",
        password=password,
        host="db",
        port=5432,
        database="dashboard",
    )
    engine = create_async_engine(
        url,
        echo=False,
        hide_parameters=True,
        poolclass=NullPool,
        connect_args={"timeout": 5},
    )
    try:
        async with engine.begin() as connection:
            await connection.run_sync(run_migrations)
    except (OSError, PostgresError, SQLAlchemyError):
        raise CommandError("PostgreSQL migration failed.") from None
    finally:
        await engine.dispose()


if context.is_offline_mode():
    raise CommandError("This environment requires an online PostgreSQL connection.")

asyncio.run(run_online())
