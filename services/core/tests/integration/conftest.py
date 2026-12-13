"""Database fixtures for the test project from `make up-test` (compose project docintel-test,
never the dev stack `docintel`): db on 127.0.0.1:$DOCINTEL_TEST_DB_PORT (default 55432), the
same variable compose.test.yaml publishes."""

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import Connection, Engine, create_engine

from alembic import command

REPO = Path(__file__).resolve().parents[4]
CORE = REPO / "services" / "core"
DB_PORT = os.environ.get("DOCINTEL_TEST_DB_PORT", "55432")


def db_url(role: str) -> str:
    """URL for `docintel_owner` or `docintel_app`; passwords come from `make secrets`."""
    password = (REPO / "secrets" / f"db_{role}_password").read_text().strip()
    return f"postgresql+psycopg://docintel_{role}:{password}@127.0.0.1:{DB_PORT}/docintel"


@pytest.fixture
def alembic_config() -> dict[str, str]:
    return {"file": str(CORE / "alembic.ini")}


@pytest.fixture
def alembic_engine() -> Iterator[Engine]:
    """pytest-alembic's database handle: migrations run as the owner."""
    engine = create_engine(db_url("owner"))
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def migrated() -> None:
    engine = create_engine(db_url("owner"))
    cfg = Config(CORE / "alembic.ini")
    cfg.attributes["connection"] = engine
    command.upgrade(cfg, "head")
    engine.dispose()


def _autocommit(role: str) -> Iterator[Connection]:
    # Autocommit: one failing statement does not abort the next one on the same connection.
    engine = create_engine(db_url(role), isolation_level="AUTOCOMMIT")
    with engine.connect() as conn:
        yield conn
    engine.dispose()


@pytest.fixture
def app_url() -> str:
    return db_url("app")


@pytest.fixture
def owner_conn(migrated: None) -> Iterator[Connection]:
    yield from _autocommit("owner")


@pytest.fixture
def app_conn(migrated: None) -> Iterator[Connection]:
    yield from _autocommit("app")
