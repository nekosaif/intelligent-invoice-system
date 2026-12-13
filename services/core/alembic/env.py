"""Alembic environment. Runs as docintel_owner: the URL comes from DATABASE_OWNER_URL (host-side
`make migrate`), else from the owner password secret (the compose `migrate` service), or a test
passes an engine or connection in `config.attributes["connection"]`."""

import os
from logging.config import fileConfig
from pathlib import Path
from urllib.parse import quote

from sqlalchemy import Connection, Engine, create_engine, pool

from alembic import context

config = context.config
if config.config_file_name is not None and not config.attributes.get("connection"):
    fileConfig(config.config_file_name, disable_existing_loggers=False)


def _run(connection: Connection) -> None:
    context.configure(connection=connection)
    # Only autogenerate (`revision --autogenerate`, `check`, pytest-alembic) compares against
    # the models; alembic passes it `revision_context`. Upgrades never import the app.
    if "revision_context" in context.get_context().opts:
        from docintel.db.models import Base

        context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


def _owner_url() -> str:
    if url := os.environ.get("DATABASE_OWNER_URL"):
        return url
    password = Path("/run/secrets/db_owner_password").read_text().strip()
    return f"postgresql+psycopg://docintel_owner:{quote(password, safe='')}@db:5432/docintel"


def run_migrations_online() -> None:
    given: Connection | Engine | None = config.attributes.get("connection")
    if isinstance(given, Connection):
        _run(given)
        return
    engine = given or create_engine(_owner_url(), poolclass=pool.NullPool)
    with engine.connect() as connection:
        _run(connection)


if context.is_offline_mode():
    raise SystemExit("offline mode is not supported; run against the database as docintel_owner")
run_migrations_online()
