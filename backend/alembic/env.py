"""Alembic entry point; metadata wiring is added with the first schema migration."""

import os

from alembic import context

from app.db.models import Base
from app.contexts.news.infrastructure import models as news_models  # noqa: F401

config = context.config
target_metadata = Base.metadata

# Local and CI profiles can provide their actual database without editing the
# checked-in alembic.ini (the production default remains PostgreSQL).
database_url = os.getenv("DATABASE_URL")
if database_url:
    config.set_main_option("sqlalchemy.url", database_url)


def run_migrations_offline() -> None:
    context.configure(url=config.get_main_option("sqlalchemy.url"), literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    from sqlalchemy import engine_from_config, pool

    connectable = engine_from_config(
        config.get_section(config.config_ini_section) or {},
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
