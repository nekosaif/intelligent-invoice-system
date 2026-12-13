"""worker_settings for GET /config, and files.sha256 nullable for erasure.

worker_settings holds the worker's effective pipeline settings (contracts §5).
The evaluation switches ablations by restarting the worker with other environment values, so
the api cannot report its own settings; the worker publishes its own at startup (one row).
Erasure nulls files.sha256: a kept hash would show that a known file was once uploaded.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-13
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE TABLE worker_settings ("
        " id smallint PRIMARY KEY DEFAULT 1 CHECK (id = 1),"
        " settings jsonb NOT NULL,"
        " updated_at timestamptz NOT NULL DEFAULT now())"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON worker_settings TO docintel_app")
    op.execute("ALTER TABLE files ALTER COLUMN sha256 DROP NOT NULL")


def downgrade() -> None:
    # Erased rows only (the live-hash unique index excludes them), so '' cannot collide.
    op.execute("UPDATE files SET sha256 = '' WHERE sha256 IS NULL")
    op.execute("ALTER TABLE files ALTER COLUMN sha256 SET NOT NULL")
    op.execute("DROP TABLE worker_settings")
