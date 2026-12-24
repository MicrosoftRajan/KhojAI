"""usage of question answering: limits, token budget and audit, without any content

No role reads or writes the table directly. The app role calls two functions:
- ``app_reserve_ask`` checks membership and all limits and reserves the tokens, in one step per
  user and workspace, so that parallel questions cannot pass a limit together;
- ``app_settle_ask`` records what a question of the same user really used, once.
A question that was never settled (crash) keeps its full reservation. It stops counting as
running after ``STALE``.

Revision ID: 0009
Revises: 0008
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects.postgresql import UUID

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

STALE = "6 minutes"  # longer than the longest allowed request (300 s)
CODE_RE = "^[a-z][a-z0-9_]{0,47}$"
_RESERVE = "uuid, text, text, text, integer, integer, integer, integer"
_SETTLE = "uuid, text, integer, integer, integer"
_HEADER = "SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$"

# Lock numbers: throttle.LockNamespace.ASK_USER and ASK_WORKSPACE, always in this order.
_FUNCTIONS = (
    f"""
    CREATE FUNCTION public.app_reserve_ask(
        p_workspace uuid, p_provider text, p_model text, p_prompt text, p_tokens integer,
        p_user_hour integer, p_user_active integer, p_workspace_day integer)
    RETURNS TABLE (request_id uuid, refusal text, retry_after integer)
    LANGUAGE plpgsql VOLATILE {_HEADER}
    DECLARE
        v_user uuid := public.app_current_user_id(); v_now timestamptz; v_id uuid;
        v_count bigint; v_since timestamptz; v_used bigint;
    BEGIN
        IF p_tokens IS NULL OR p_tokens < 1 OR p_user_hour IS NULL OR p_user_active IS NULL
           OR p_workspace_day IS NULL THEN
            RAISE EXCEPTION 'invalid reservation' USING ERRCODE = '22023';
        END IF;
        IF v_user IS NULL OR p_workspace IS NULL
           OR p_workspace NOT IN (SELECT public.app_member_workspace_ids()) THEN
            RETURN QUERY SELECT NULL::uuid, 'not_member'::text, 0;
            RETURN;
        END IF;
        PERFORM pg_advisory_xact_lock(10, hashtext(v_user::text));
        PERFORM pg_advisory_xact_lock(11, hashtext(p_workspace::text));
        v_now := clock_timestamp();

        SELECT count(*), min(a.created_at) INTO v_count, v_since FROM public.ask_requests a
          WHERE a.user_id = v_user AND a.created_at > v_now - interval '1 hour';
        IF v_count >= p_user_hour THEN
            RETURN QUERY SELECT NULL::uuid, 'user_hour'::text,
                ceil(extract(epoch FROM v_since + interval '1 hour' - v_now))::integer;
            RETURN;
        END IF;
        SELECT count(*) INTO v_count FROM public.ask_requests a
          WHERE a.user_id = v_user AND a.status = 'active'
            AND a.created_at > v_now - interval '{STALE}';
        IF v_count >= p_user_active THEN
            RETURN QUERY SELECT NULL::uuid, 'user_active'::text, 10;
            RETURN;
        END IF;
        SELECT coalesce(sum(coalesce(a.input_tokens + a.output_tokens, a.reserved_tokens)), 0),
               min(a.created_at)
          INTO v_used, v_since FROM public.ask_requests a
          WHERE a.workspace_id = p_workspace AND a.created_at > v_now - interval '24 hours';
        IF v_used + p_tokens > p_workspace_day THEN
            RETURN QUERY SELECT NULL::uuid, 'workspace_day'::text,
                greatest(60, ceil(extract(epoch FROM
                    coalesce(v_since, v_now) + interval '24 hours' - v_now)))::integer;
            RETURN;
        END IF;

        v_id := gen_random_uuid();
        INSERT INTO public.ask_requests
            (id, workspace_id, user_id, status, provider, model_id, prompt_version,
             reserved_tokens, created_at)
          VALUES (v_id, p_workspace, v_user, 'active', p_provider, p_model, p_prompt,
                  p_tokens, v_now);
        RETURN QUERY SELECT v_id, NULL::text, 0;
    END $$
    """,
    # NULL tokens: unknown what was used, so the reservation stays the cost.
    f"""
    CREATE FUNCTION public.app_settle_ask(
        p_request uuid, p_outcome text, p_input integer, p_output integer, p_ms integer)
    RETURNS boolean LANGUAGE plpgsql VOLATILE {_HEADER}
    BEGIN
        UPDATE public.ask_requests a
           SET status = 'settled', outcome = p_outcome, input_tokens = p_input,
               output_tokens = p_output, latency_ms = p_ms, settled_at = clock_timestamp()
         WHERE a.id = p_request AND a.status = 'active'
           AND a.user_id = public.app_current_user_id();
        RETURN FOUND;
    END $$
    """,
)


def upgrade() -> None:
    now = sa.text("now()")
    op.create_table(
        "ask_requests",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("workspace_id", UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("outcome", sa.String(48)),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("model_id", sa.String(64), nullable=False),
        sa.Column("prompt_version", sa.String(32), nullable=False),
        sa.Column("reserved_tokens", sa.Integer, nullable=False),
        sa.Column("input_tokens", sa.Integer),
        sa.Column("output_tokens", sa.Integer),
        sa.Column("latency_ms", sa.Integer),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
        sa.Column("settled_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(
            ["workspace_id"],
            ["workspaces.id"],
            name="fk_ask_requests_workspace_id_workspaces",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_ask_requests_user_id_users", ondelete="CASCADE"
        ),
        sa.CheckConstraint(
            "(status = 'active' AND outcome IS NULL AND settled_at IS NULL) OR "
            "(status = 'settled' AND outcome IS NOT NULL AND settled_at IS NOT NULL)",
            name=op.f("ck_ask_requests_status_valid"),
        ),
        sa.CheckConstraint(f"outcome ~ '{CODE_RE}'", name=op.f("ck_ask_requests_outcome_valid")),
        sa.CheckConstraint(
            "reserved_tokens > 0 AND input_tokens >= 0 AND output_tokens >= 0 AND latency_ms >= 0 "
            "AND (input_tokens IS NULL) = (output_tokens IS NULL)",
            name=op.f("ck_ask_requests_numbers_valid"),
        ),
    )
    for column in ("workspace_id", "user_id"):
        op.create_index(
            f"ix_ask_requests_{column}_created_at", "ask_requests", [column, "created_at"]
        )
    roles = context.config.attributes
    others = ", ".join(
        f'"{roles[r]}"'
        for r in ("app_db_role", "worker_db_role", "broker_db_role", "indexer_db_role")
    )
    # No policy: even a role that is granted access by mistake sees no rows.
    op.execute("ALTER TABLE ask_requests ENABLE ROW LEVEL SECURITY")
    op.execute(f"REVOKE ALL ON ask_requests FROM PUBLIC, {others}")
    for statement in _FUNCTIONS:
        op.execute(statement)
    for name, args in (("app_reserve_ask", _RESERVE), ("app_settle_ask", _SETTLE)):
        op.execute(f"REVOKE ALL ON FUNCTION public.{name}({args}) FROM PUBLIC, {others}")
        op.execute(f'GRANT EXECUTE ON FUNCTION public.{name}({args}) TO "{roles["app_db_role"]}"')


def downgrade() -> None:
    """Usage history is lost."""
    op.execute(f"DROP FUNCTION public.app_settle_ask({_SETTLE})")
    op.execute(f"DROP FUNCTION public.app_reserve_ask({_RESERVE})")
    op.drop_table("ask_requests")
