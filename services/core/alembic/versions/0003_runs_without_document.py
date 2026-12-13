"""extraction_runs.document_id nullable: LLM calls that belong to no document (I10).

A smart-search query parse is an LLM call with a cost but no document; its usage row has
document_id NULL, so token and cost totals (metrics, stats) count every call class.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-13
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE extraction_runs ALTER COLUMN document_id DROP NOT NULL")


def downgrade() -> None:
    op.execute("DELETE FROM extraction_runs WHERE document_id IS NULL")
    op.execute("ALTER TABLE extraction_runs ALTER COLUMN document_id SET NOT NULL")
