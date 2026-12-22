"""atomic-throttle attempt events; SECURITY DEFINER and schema privilege hardening

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-22
"""

from collections.abc import Sequence

from alembic import context, op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KINDS_0001 = (
    "register",
    "login_ok",
    "login_fail",
    "login_throttled",
    "refresh_ok",
    "refresh_reuse",
    "logout",
    "member_add",
)
NEW_KINDS = (
    "login_attempt",
    "register_attempt",
    "refresh_attempt",
    "refresh_throttled",
    "register_throttled",
    "member_add_throttled",
)
FUNCTIONS = (
    "public.app_current_user_id()",
    "public.app_member_workspace_ids()",
    "public.app_owner_workspace_ids()",
    "public.app_can_bootstrap_owner(uuid, uuid, text)",
)


def _in_list(values: Sequence[str]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def _roles() -> tuple[str, str]:
    # Both names are regex-validated identifiers (MigrationSettings); quoted below too.
    return context.config.attributes["app_db_role"], context.config.attributes["owner_role"]


def _set_kinds(kinds: Sequence[str]) -> None:
    op.drop_constraint("ck_auth_events_kind_valid", "auth_events", type_="check")
    op.create_check_constraint(
        "ck_auth_events_kind_valid", "auth_events", f"kind IN ({_in_list(kinds)})"
    )


def upgrade() -> None:
    app_role, owner = _roles()
    _set_kinds((*KINDS_0001, *NEW_KINDS))

    # SECURITY DEFINER hardening: explicit owner, pinned search_path (re-asserted so a
    # later CREATE OR REPLACE without it cannot silently drop it), EXECUTE for the app
    # role only.
    for fn in FUNCTIONS:
        op.execute(f'ALTER FUNCTION {fn} OWNER TO "{owner}"')
        op.execute(f"ALTER FUNCTION {fn} SET search_path = pg_catalog, pg_temp")
        op.execute(f"REVOKE ALL ON FUNCTION {fn} FROM PUBLIC")
        op.execute(f'REVOKE ALL ON FUNCTION {fn} FROM "{app_role}"')
        op.execute(f'GRANT EXECUTE ON FUNCTION {fn} TO "{app_role}"')

    # Functions the owner creates in future are not executable by PUBLIC by default
    # (the built-in default grants EXECUTE to PUBLIC; this is a global default, so no
    # IN SCHEMA clause).
    op.execute(
        f'ALTER DEFAULT PRIVILEGES FOR ROLE "{owner}" REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC'
    )
    # Nobody but the owner may create objects in public (prevents planting shadowing
    # functions/tables; the app role only has USAGE).
    op.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
    op.execute(f'REVOKE CREATE ON SCHEMA public FROM "{app_role}"')


def downgrade() -> None:
    # Privilege hardening is intentionally NOT reverted: downgrading must never weaken
    # security. Function ownership/grants already match 0001's intent.
    kinds = _in_list(NEW_KINDS)
    op.execute(f"DELETE FROM auth_events WHERE kind IN ({kinds})")  # throttle data only
    _set_kinds(KINDS_0001)
