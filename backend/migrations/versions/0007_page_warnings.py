"""page warnings: why a finished page may be incomplete (missing fonts, unreadable images, ...)

Revision ID: 0007
Revises: 0006
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects.postgresql import ARRAY

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

WARNINGS = ("substituted_fonts", "unreadable_images", "tables_as_text")


def upgrade() -> None:
    op.add_column(
        "document_pages",
        sa.Column("warnings", ARRAY(sa.String(32)), nullable=False, server_default=sa.text("'{}'")),
    )
    allowed = ", ".join(f"'{w}'" for w in WARNINGS)  # static constants only
    op.create_check_constraint(
        op.f("ck_document_pages_warnings_valid"),
        "document_pages",
        f"warnings <@ ARRAY[{allowed}]::varchar[] AND cardinality(warnings) <= {len(WARNINGS)}",
    )
    # Reads and inserts are covered by the table-level grants of 0005; updates are per column.
    worker = context.config.attributes["worker_db_role"]
    op.execute(f'GRANT UPDATE (warnings) ON document_pages TO "{worker}"')


def downgrade() -> None:
    op.drop_column("document_pages", "warnings")
