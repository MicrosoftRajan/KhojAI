"""documents and document audit events, with RLS and editor-scoped writes

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DOCUMENT_STATUSES = (
    "uploaded",
    "queued",
    "processing",
    "completed",
    "failed",
    "deleting",
    "deleted",
)
DOCUMENT_EVENT_KINDS = (
    "upload_attempt",
    "upload_ok",
    "upload_rejected",
    "upload_throttled",
    "access_denied",
    "delete",
    "delete_storage_failed",
    "purged",
)
EDITOR_FN = "public.app_editor_workspace_ids()"


def _in(values: Sequence[str]) -> str:
    return ", ".join(f"'{v}'" for v in values)  # static constants only


def _ts(name: str, nullable: bool = False, default: bool = False) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=sa.func.now() if default else None,
    )


_POLICIES = (
    "ALTER TABLE documents ENABLE ROW LEVEL SECURITY",
    """CREATE POLICY documents_select ON documents FOR SELECT
        USING (workspace_id IN (SELECT public.app_member_workspace_ids()))""",
    """CREATE POLICY documents_insert ON documents FOR INSERT
        WITH CHECK (
            workspace_id IN (SELECT public.app_editor_workspace_ids())
            AND uploaded_by = public.app_current_user_id()
        )""",
    """CREATE POLICY documents_update ON documents FOR UPDATE
        USING (workspace_id IN (SELECT public.app_editor_workspace_ids()))
        WITH CHECK (workspace_id IN (SELECT public.app_editor_workspace_ids()))""",
)


def upgrade() -> None:
    # Both validated against ^[a-z_][a-z0-9_]{0,62}$ in MigrationSettings.
    app_role = context.config.attributes["app_db_role"]
    owner = context.config.attributes["owner_role"]

    op.create_table(
        "documents",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.Column("workspace_id", UUID(as_uuid=True), nullable=False),
        sa.Column("uploaded_by", UUID(as_uuid=True), nullable=False),
        sa.Column("display_name", sa.String(255), nullable=False),
        sa.Column("storage_key", sa.String(128), nullable=False),
        sa.Column("mime_type", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.LargeBinary(32), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(16), nullable=False),
        _ts("created_at", default=True),
        _ts("updated_at", default=True),
        _ts("deleted_at", nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_documents"),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name="fk_documents_workspace_id_workspaces",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["uploaded_by"],
            ["users.id"],
            name="fk_documents_uploaded_by_users",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("storage_key", name="uq_documents_storage_key"),
        sa.CheckConstraint(
            f"status IN ({_in(DOCUMENT_STATUSES)})", name="ck_documents_status_valid"
        ),
        sa.CheckConstraint(
            "mime_type IN ('application/pdf')", name="ck_documents_mime_type_allowed"
        ),
        sa.CheckConstraint("size_bytes > 0", name="ck_documents_size_positive"),
        sa.CheckConstraint("octet_length(sha256) = 32", name="ck_documents_sha256_length"),
        sa.CheckConstraint(
            "page_count IS NULL OR page_count >= 1", name="ck_documents_page_count_positive"
        ),
        sa.CheckConstraint(
            "char_length(display_name) BETWEEN 1 AND 255",
            name="ck_documents_display_name_length",
        ),
        sa.CheckConstraint(
            "(status IN ('deleting', 'deleted')) = (deleted_at IS NOT NULL)",
            name="ck_documents_deleted_consistency",
        ),
    )
    op.create_index(
        "uq_documents_workspace_id_sha256_live",
        "documents",
        ["workspace_id", "sha256"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "ix_documents_workspace_id_created_at_id",
        "documents",
        ["workspace_id", "created_at", "id"],
    )
    op.create_index("ix_documents_uploaded_by", "documents", ["uploaded_by"])

    op.create_table(
        "document_events",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("workspace_id", UUID(as_uuid=True), nullable=True),
        sa.Column("document_id", UUID(as_uuid=True), nullable=True),
        sa.Column("user_id", UUID(as_uuid=True), nullable=True),
        sa.Column("ip_hmac", sa.LargeBinary(32), nullable=True),
        sa.Column("reason", sa.String(48), nullable=True),
        _ts("created_at", default=True),
        sa.PrimaryKeyConstraint("id", name="pk_document_events"),
        sa.CheckConstraint(
            f"kind IN ({_in(DOCUMENT_EVENT_KINDS)})", name="ck_document_events_kind_valid"
        ),
    )
    op.create_index(
        "ix_document_events_user_id_kind_created_at",
        "document_events",
        ["user_id", "kind", "created_at"],
    )
    op.create_index(
        "ix_document_events_workspace_id_created_at",
        "document_events",
        ["workspace_id", "created_at"],
    )
    op.create_index("ix_document_events_document_id", "document_events", ["document_id"])

    # Editor-or-owner workspace ids, hardened like 0002: SECURITY DEFINER (runs as the
    # owner, who bypasses RLS on workspace_members), pinned search_path, schema-qualified
    # body, explicit owner, EXECUTE for the app role only.
    op.execute(
        f"""
        CREATE FUNCTION {EDITOR_FN} RETURNS SETOF uuid
        LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
            SELECT m.workspace_id FROM public.workspace_members m
            WHERE m.user_id = public.app_current_user_id()
              AND m.role IN ('owner', 'editor')
        $$
        """
    )
    op.execute(f'ALTER FUNCTION {EDITOR_FN} OWNER TO "{owner}"')
    op.execute(f"REVOKE ALL ON FUNCTION {EDITOR_FN} FROM PUBLIC")
    op.execute(f'GRANT EXECUTE ON FUNCTION {EDITOR_FN} TO "{app_role}"')

    for statement in _POLICIES:
        op.execute(statement)

    # Grants: explicit; no DELETE on documents (soft delete; hard purge = migrator only),
    # append-only audit.
    for table in ("documents", "document_events"):
        op.execute(f'REVOKE ALL ON {table} FROM PUBLIC, "{app_role}"')
    op.execute(f'GRANT SELECT, INSERT, UPDATE ON documents TO "{app_role}"')
    op.execute(f'GRANT SELECT, INSERT ON document_events TO "{app_role}"')


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS document_events, documents")
    op.execute(f"DROP FUNCTION IF EXISTS {EDITOR_FN}")
