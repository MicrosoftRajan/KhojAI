"""identity and tenancy: users, workspaces, memberships, sessions, auth events, RLS

Revision ID: 0001
Revises:
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects.postgresql import UUID

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

AUTH_EVENT_KINDS = (
    "register",
    "login_ok",
    "login_fail",
    "login_throttled",
    "refresh_ok",
    "refresh_reuse",
    "logout",
    "member_add",
)
REVOKE_REASONS = ("logout", "reuse_detected", "expired", "admin")

# asyncpg executes one statement per call, so DDL is kept as a list of statements.
# SECURITY DEFINER functions run as the table owner (migrator), who bypasses RLS: this
# avoids recursive policies on workspace_members. search_path is pinned so a caller
# cannot shadow objects.
_FUNCTIONS = (
    """
    CREATE FUNCTION public.app_current_user_id() RETURNS uuid
    LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
        SELECT nullif(current_setting('app.user_id', true), '')::uuid
    $$
    """,
    """
    CREATE FUNCTION public.app_member_workspace_ids() RETURNS SETOF uuid
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT m.workspace_id FROM public.workspace_members m
        WHERE m.user_id = public.app_current_user_id()
    $$
    """,
    """
    CREATE FUNCTION public.app_owner_workspace_ids() RETURNS SETOF uuid
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT m.workspace_id FROM public.workspace_members m
        WHERE m.user_id = public.app_current_user_id() AND m.role = 'owner'
    $$
    """,
    # Bootstrap: the creator may add themself as the first owner of a workspace that
    # has no members yet.
    """
    CREATE FUNCTION public.app_can_bootstrap_owner(ws uuid, uid uuid, r text)
    RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
        SELECT r = 'owner'
           AND uid = public.app_current_user_id()
           AND EXISTS (SELECT 1 FROM public.workspaces w
                       WHERE w.id = ws AND w.created_by = uid)
           AND NOT EXISTS (SELECT 1 FROM public.workspace_members m
                           WHERE m.workspace_id = ws)
    $$
    """,
)

_POLICIES = (
    "ALTER TABLE workspaces ENABLE ROW LEVEL SECURITY",
    "ALTER TABLE workspace_members ENABLE ROW LEVEL SECURITY",
    """CREATE POLICY workspaces_select ON workspaces FOR SELECT
        USING (id IN (SELECT public.app_member_workspace_ids()))""",
    """CREATE POLICY workspaces_insert ON workspaces FOR INSERT
        WITH CHECK (created_by = public.app_current_user_id())""",
    """CREATE POLICY workspaces_update ON workspaces FOR UPDATE
        USING (id IN (SELECT public.app_owner_workspace_ids()))
        WITH CHECK (id IN (SELECT public.app_owner_workspace_ids()))""",
    """CREATE POLICY members_select ON workspace_members FOR SELECT
        USING (workspace_id IN (SELECT public.app_member_workspace_ids()))""",
    """CREATE POLICY members_insert ON workspace_members FOR INSERT
        WITH CHECK (
            workspace_id IN (SELECT public.app_owner_workspace_ids())
            OR public.app_can_bootstrap_owner(workspace_id, user_id, role)
        )""",
    """CREATE POLICY members_update ON workspace_members FOR UPDATE
        USING (workspace_id IN (SELECT public.app_owner_workspace_ids()))
        WITH CHECK (workspace_id IN (SELECT public.app_owner_workspace_ids()))""",
    """CREATE POLICY members_delete ON workspace_members FOR DELETE
        USING (
            workspace_id IN (SELECT public.app_owner_workspace_ids())
            OR user_id = public.app_current_user_id()
        )""",
)


def _in_list(values: Sequence[str]) -> str:
    return ", ".join(f"'{v}'" for v in values)  # static constants only


def _ts(name: str, nullable: bool = False, default: bool = False) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=sa.func.now() if default else None,
    )


def upgrade() -> None:
    # Validated against ^[a-z_][a-z0-9_]{0,62}$ in MigrationSettings.
    app_role = context.config.attributes["app_db_role"]

    op.create_table(
        "users",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.Column("email_normalized", sa.String(254), nullable=False),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        _ts("created_at", default=True),
        _ts("updated_at", default=True),
        _ts("last_login_at", nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
        sa.UniqueConstraint("email_normalized", name="uq_users_email_normalized"),
    )

    op.create_table(
        "workspaces",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("created_by", UUID(as_uuid=True), nullable=False),
        _ts("created_at", default=True),
        _ts("updated_at", default=True),
        _ts("deleted_at", nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_workspaces"),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["users.id"],
            name="fk_workspaces_created_by_users",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("char_length(name) BETWEEN 1 AND 100", name="ck_workspaces_name_length"),
    )
    op.create_index("ix_workspaces_created_by", "workspaces", ["created_by"])

    op.create_table(
        "workspace_members",
        sa.Column("workspace_id", UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", UUID(as_uuid=True), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        _ts("created_at", default=True),
        sa.Column("added_by", UUID(as_uuid=True), nullable=True),
        sa.PrimaryKeyConstraint("workspace_id", "user_id", name="pk_workspace_members"),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name="fk_workspace_members_workspace_id_workspaces",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_workspace_members_user_id_users",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["added_by"],
            ["users.id"],
            name="fk_workspace_members_added_by_users",
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(
            "role IN ('owner', 'editor', 'viewer')", name="ck_workspace_members_role_valid"
        ),
    )
    op.create_index("ix_workspace_members_user_id", "workspace_members", ["user_id"])

    op.create_table(
        "auth_sessions",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", UUID(as_uuid=True), nullable=False),
        _ts("created_at", default=True),
        _ts("last_used_at", nullable=True),
        _ts("absolute_expires_at"),
        _ts("revoked_at", nullable=True),
        sa.Column("revoke_reason", sa.String(32), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_auth_sessions"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name="fk_auth_sessions_user_id_users",
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            f"revoke_reason IS NULL OR revoke_reason IN ({_in_list(REVOKE_REASONS)})",
            name="ck_auth_sessions_revoke_reason_valid",
        ),
    )
    op.create_index("ix_auth_sessions_user_id", "auth_sessions", ["user_id"])

    op.create_table(
        "refresh_tokens",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.Column("session_id", UUID(as_uuid=True), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(32), nullable=False),
        _ts("expires_at"),
        _ts("used_at", nullable=True),
        _ts("created_at", default=True),
        sa.PrimaryKeyConstraint("id", name="pk_refresh_tokens"),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["auth_sessions.id"],
            name="fk_refresh_tokens_session_id_auth_sessions",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("token_hash", name="uq_refresh_tokens_token_hash"),
    )
    op.create_index("ix_refresh_tokens_session_id", "refresh_tokens", ["session_id"])

    op.create_table(
        "auth_events",
        sa.Column("id", UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("user_id", UUID(as_uuid=True), nullable=True),
        sa.Column("email_hmac", sa.LargeBinary(32), nullable=True),
        sa.Column("ip_hmac", sa.LargeBinary(32), nullable=True),
        _ts("created_at", default=True),
        sa.PrimaryKeyConstraint("id", name="pk_auth_events"),
        sa.CheckConstraint(
            f"kind IN ({_in_list(AUTH_EVENT_KINDS)})", name="ck_auth_events_kind_valid"
        ),
    )
    op.create_index(
        "ix_auth_events_email_hmac_created_at", "auth_events", ["email_hmac", "created_at"]
    )
    op.create_index("ix_auth_events_ip_hmac_created_at", "auth_events", ["ip_hmac", "created_at"])
    op.create_index("ix_auth_events_kind_created_at", "auth_events", ["kind", "created_at"])

    # ---------------- Row-level security ----------------
    for statement in _FUNCTIONS:
        op.execute(statement)
    for fn in (
        "app_current_user_id()",
        "app_member_workspace_ids()",
        "app_owner_workspace_ids()",
        "app_can_bootstrap_owner(uuid, uuid, text)",
    ):
        op.execute(f"REVOKE ALL ON FUNCTION public.{fn} FROM PUBLIC")
        op.execute(f'GRANT EXECUTE ON FUNCTION public.{fn} TO "{app_role}"')

    for statement in _POLICIES:
        op.execute(statement)

    # ---------------- Grants (explicit; no reliance on default privileges) ----------------
    tables = (
        "users",
        "workspaces",
        "workspace_members",
        "auth_sessions",
        "refresh_tokens",
        "auth_events",
    )
    for table in tables:
        op.execute(f'REVOKE ALL ON {table} FROM PUBLIC, "{app_role}"')
    op.execute(f'GRANT SELECT, INSERT, UPDATE ON users TO "{app_role}"')
    op.execute(f'GRANT SELECT, INSERT, UPDATE ON workspaces TO "{app_role}"')
    op.execute(f'GRANT SELECT, INSERT, UPDATE, DELETE ON workspace_members TO "{app_role}"')
    op.execute(f'GRANT SELECT, INSERT, UPDATE ON auth_sessions TO "{app_role}"')
    op.execute(f'GRANT SELECT, INSERT, UPDATE ON refresh_tokens TO "{app_role}"')
    # Append-only audit log for the application.
    op.execute(f'GRANT SELECT, INSERT ON auth_events TO "{app_role}"')
    # The app must never rewrite migration history.
    op.execute(f'REVOKE ALL ON alembic_version FROM PUBLIC, "{app_role}"')


def downgrade() -> None:
    op.execute(
        "DROP TABLE IF EXISTS auth_events, refresh_tokens, auth_sessions, "
        "workspace_members, workspaces, users CASCADE"
    )
    for fn in (
        "app_can_bootstrap_owner(uuid, uuid, text)",
        "app_owner_workspace_ids()",
        "app_member_workspace_ids()",
        "app_current_user_id()",
    ):
        op.execute(f"DROP FUNCTION IF EXISTS public.{fn}")
