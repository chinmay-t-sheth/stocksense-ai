"""Alembic environment. The database URL comes from the application settings."""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from config import settings
from database import Base

alembic_config = context.config

# When the application runs migrations itself it keeps its own logging setup.
if alembic_config.config_file_name is not None and not alembic_config.attributes.get("embedded"):
    fileConfig(alembic_config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata

# Created by earlier versions and no longer used. Autogenerate must not drop them.
LEGACY_TABLES = {"users", "query_log", "stock_cache"}


def include_name(name, kind, _parents) -> bool:
    return not (kind == "table" and name in LEGACY_TABLES)


def run_migrations_offline() -> None:
    context.configure(
        url=settings.database_url,
        target_metadata=target_metadata,
        include_name=include_name,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = create_engine(settings.database_url, poolclass=pool.NullPool)
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata,
                          include_name=include_name)
        with context.begin_transaction():
            context.run_migrations()
    connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
