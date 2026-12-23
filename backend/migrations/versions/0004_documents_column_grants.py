"""narrow the app role's UPDATE on documents to lifecycle columns

RLS decides which rows may be updated, not which columns: with a table-wide grant, an
editor of two workspaces could move a row between them or repoint ``storage_key``.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-23
"""

from collections.abc import Sequence

from alembic import context, op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Validated against ^[a-z_][a-z0-9_]{0,62}$ in MigrationSettings.
    app_role = context.config.attributes["app_db_role"]
    op.execute(f'REVOKE UPDATE ON documents FROM "{app_role}"')
    op.execute(f'GRANT UPDATE (status, deleted_at, updated_at) ON documents TO "{app_role}"')


def downgrade() -> None:
    # Intentionally keeps the narrower grant (as in 0002): a downgrade must not weaken
    # security, and the code at 0003 only ever updates these columns.
    pass
