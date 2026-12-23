"""document processing: jobs, attempts, extracted pages and elements, lease-bound worker access

Access model (enforced here, not only in application code):
- app role: reads through workspace membership; may queue a job (editor, own user id, no
  control over status, attempts or lease) and cancel through ``app_cancel_processing``.
- worker role: no access to ``documents`` or ``processing_jobs``. It changes job state only
  through functions, and reads or writes pages and elements only for the job whose live
  lease token is in ``app.lease_token``. ``worker_leased_job_id`` also locks the job until
  commit, so a write that passed cannot race a takeover, cancellation or deletion.
- broker role: one function that maps a live lease to one storage key.
Lock order everywhere is document, then job (claiming skips locked rows instead).

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JOB_STATUSES = ("queued", "processing", "completed", "failed", "cancelled")
ATTEMPT_OUTCOMES = ("completed", "retry", "failed", "cancelled", "lease_expired")
PAGE_STATUSES = ("completed", "unreadable", "failed")
ELEMENT_KINDS = (
    "heading",
    "paragraph",
    "list_item",
    "table",
    "chart",
    "figure",
    "caption",
    "formula",
    "other",
)
EVENT_KINDS_0003 = (
    "upload_attempt",
    "upload_ok",
    "upload_rejected",
    "upload_throttled",
    "access_denied",
    "delete",
    "delete_storage_failed",
    "purged",
)
NEW_EVENT_KINDS = ("process_requested", "process_throttled", "process_cancelled")
# Codes only: free text (provider errors, document content) cannot be stored.
CODE_RE = "^[a-z][a-z0-9_]{0,47}$"

# name -> (arguments, role attribute that may execute it; None = internal only)
FUNCTIONS: dict[str, tuple[str, str | None]] = {
    "processing_close_active": ("uuid, text", None),
    "processing_on_document_deleted": ("", None),
    "app_cancel_processing": ("uuid", "app_db_role"),
    "worker_leased_job_id": ("", "worker_db_role"),
    "worker_claim_job": ("text, text, integer, text, text, text", "worker_db_role"),
    "worker_heartbeat": ("integer", "worker_db_role"),
    "worker_finish_job": ("text, text", "worker_db_role"),
    "broker_resolve_input": ("text", "broker_db_role"),
}

_HEADER = "SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$"
_HASH = "sha256(convert_to({}, 'UTF8'))"
_LEASE_HASH = _HASH.format("current_setting('app.lease_token', true)")

_FUNCTION_SQL = (
    # Internal: cancel the active job of a document the caller has already locked.
    f"""
    CREATE FUNCTION public.processing_close_active(p_document uuid, p_code text) RETURNS uuid
    LANGUAGE plpgsql VOLATILE {_HEADER}
    DECLARE v_job uuid;
    BEGIN
        UPDATE public.processing_jobs
           SET status = 'cancelled', error_code = p_code, lease_token_hash = NULL,
               lease_expires_at = NULL, finished_at = clock_timestamp(),
               updated_at = clock_timestamp()
         WHERE document_id = p_document AND status IN ('queued', 'processing')
        RETURNING id INTO v_job;
        UPDATE public.processing_attempts
           SET outcome = 'cancelled', error_code = p_code, finished_at = clock_timestamp()
         WHERE job_id = v_job AND outcome IS NULL;
        RETURN v_job;
    END $$
    """,
    # Deleting a document stops its processing and removes extracted content atomically,
    # whatever code path performed the delete.
    f"""
    CREATE FUNCTION public.processing_on_document_deleted() RETURNS trigger
    LANGUAGE plpgsql VOLATILE {_HEADER}
    BEGIN
        PERFORM public.processing_close_active(NEW.id, 'document_deleted');
        DELETE FROM public.document_pages WHERE document_id = NEW.id;
        RETURN NULL;
    END $$
    """,
    # NULL when there is nothing to cancel or the caller is not an editor.
    f"""
    CREATE FUNCTION public.app_cancel_processing(p_document uuid) RETURNS uuid
    LANGUAGE plpgsql VOLATILE {_HEADER}
    DECLARE v_job uuid;
    BEGIN
        PERFORM 1 FROM public.documents d
          WHERE d.id = p_document AND d.deleted_at IS NULL
            AND d.workspace_id IN (SELECT public.app_editor_workspace_ids())
          FOR NO KEY UPDATE;
        IF NOT FOUND THEN RETURN NULL; END IF;
        v_job := public.processing_close_active(p_document, 'cancelled_by_user');
        IF v_job IS NOT NULL THEN
            UPDATE public.documents
               SET status = CASE WHEN EXISTS (
                       SELECT 1 FROM public.processing_jobs j
                        WHERE j.document_id = p_document AND j.status = 'completed')
                   THEN 'completed' ELSE 'uploaded' END,
                   updated_at = clock_timestamp()
             WHERE id = p_document;
        END IF;
        RETURN v_job;
    END $$
    """,
    # The fence. NULL (= no access) unless the token in app.lease_token holds a live lease
    # on a live document. Share-locks both rows until the transaction ends.
    f"""
    CREATE FUNCTION public.worker_leased_job_id() RETURNS uuid
    LANGUAGE plpgsql VOLATILE {_HEADER}
    DECLARE v_hash bytea := {_LEASE_HASH}; v_job uuid; v_document uuid;
    BEGIN
        SELECT j.id, j.document_id INTO v_job, v_document FROM public.processing_jobs j
          WHERE j.lease_token_hash = v_hash AND j.status = 'processing';
        IF NOT FOUND THEN RETURN NULL; END IF;
        PERFORM 1 FROM public.documents d
          WHERE d.id = v_document AND d.deleted_at IS NULL FOR KEY SHARE;
        IF NOT FOUND THEN RETURN NULL; END IF;
        PERFORM 1 FROM public.processing_jobs j
          WHERE j.id = v_job AND j.lease_token_hash = v_hash AND j.status = 'processing'
            AND j.lease_expires_at > clock_timestamp() FOR SHARE;
        IF NOT FOUND THEN RETURN NULL; END IF;
        RETURN v_job;
    END $$
    """,
    # Claims one due job (or one whose worker died). At most one worker gets it.
    f"""
    CREATE FUNCTION public.worker_claim_job(
        p_worker text, p_token text, p_lease_s integer,
        p_provider text, p_model_revision text, p_pipeline_version text)
    RETURNS TABLE (job_id uuid, document_id uuid, workspace_id uuid, attempt integer,
                   page_count integer)
    LANGUAGE plpgsql VOLATILE {_HEADER}
    #variable_conflict use_column
    DECLARE r record; v_now timestamptz := clock_timestamp();
    BEGIN
        IF p_worker IS NULL OR p_worker !~ '^[A-Za-z0-9_.-]{{1,64}}$'
           OR p_token IS NULL OR p_token !~ '^[A-Za-z0-9_-]{{43,128}}$'
           OR p_lease_s IS NULL OR p_lease_s NOT BETWEEN 30 AND 600 THEN
            RAISE EXCEPTION 'invalid claim arguments' USING ERRCODE = '22023';
        END IF;

        -- Crashed on the last permitted attempt: give up instead of looping forever.
        FOR r IN
            SELECT j.id, j.document_id AS doc FROM public.processing_jobs j
              JOIN public.documents d ON d.id = j.document_id
             WHERE j.status = 'processing' AND j.lease_expires_at <= v_now
               AND j.attempts >= j.max_attempts
             ORDER BY j.lease_expires_at LIMIT 20
             FOR UPDATE OF j SKIP LOCKED FOR NO KEY UPDATE OF d SKIP LOCKED
        LOOP
            UPDATE public.processing_attempts a
               SET outcome = 'lease_expired', error_code = 'worker_lost', finished_at = v_now
             WHERE a.job_id = r.id AND a.outcome IS NULL;
            UPDATE public.processing_jobs j
               SET status = 'failed', error_code = 'worker_lost', lease_token_hash = NULL,
                   lease_expires_at = NULL, finished_at = v_now, updated_at = v_now
             WHERE j.id = r.id;
            UPDATE public.documents d SET status = 'failed', updated_at = v_now
             WHERE d.id = r.doc AND d.deleted_at IS NULL;
        END LOOP;

        SELECT j.id, j.document_id AS doc, j.workspace_id AS ws, j.attempts + 1 AS next,
               d.page_count AS pages
          INTO r
          FROM public.processing_jobs j JOIN public.documents d ON d.id = j.document_id
         WHERE d.deleted_at IS NULL
           AND ((j.status = 'queued' AND j.run_after <= v_now)
             OR (j.status = 'processing' AND j.lease_expires_at <= v_now
                 AND j.attempts < j.max_attempts))
         ORDER BY j.run_after, j.created_at, j.id LIMIT 1
           FOR UPDATE OF j SKIP LOCKED FOR NO KEY UPDATE OF d SKIP LOCKED;
        IF NOT FOUND THEN RETURN; END IF;

        UPDATE public.processing_attempts a
           SET outcome = 'lease_expired', error_code = 'worker_lost', finished_at = v_now
         WHERE a.job_id = r.id AND a.outcome IS NULL;
        UPDATE public.processing_jobs j
           SET status = 'processing', attempts = r.next, error_code = NULL,
               lease_token_hash = {_HASH.format("p_token")},
               lease_expires_at = v_now + make_interval(secs => p_lease_s),
               started_at = v_now, updated_at = v_now
         WHERE j.id = r.id;
        INSERT INTO public.processing_attempts
            (id, job_id, document_id, workspace_id, attempt_no, worker_id, provider,
             model_revision, pipeline_version, started_at)
        VALUES (gen_random_uuid(), r.id, r.doc, r.ws, r.next, p_worker, p_provider,
                p_model_revision, p_pipeline_version, v_now);
        UPDATE public.documents d SET status = 'processing', updated_at = v_now
         WHERE d.id = r.doc;
        RETURN QUERY SELECT r.id, r.doc, r.ws, r.next, r.pages;
    END $$
    """,
    # false = lease lost, or the attempt used up its total time: stop working.
    f"""
    CREATE FUNCTION public.worker_heartbeat(p_lease_s integer) RETURNS boolean
    LANGUAGE plpgsql VOLATILE {_HEADER}
    DECLARE v_now timestamptz;
    BEGIN
        IF p_lease_s IS NULL OR p_lease_s NOT BETWEEN 30 AND 600 THEN
            RAISE EXCEPTION 'invalid lease' USING ERRCODE = '22023';
        END IF;
        PERFORM 1 FROM public.processing_jobs j
          WHERE j.lease_token_hash = {_LEASE_HASH} AND j.status = 'processing' FOR UPDATE;
        v_now := clock_timestamp();
        UPDATE public.processing_jobs j
           SET lease_expires_at = v_now + make_interval(secs => p_lease_s), updated_at = v_now
         WHERE j.lease_token_hash = {_LEASE_HASH} AND j.status = 'processing'
           AND j.lease_expires_at > v_now
           AND j.started_at + make_interval(secs => j.max_runtime_s) > v_now;
        RETURN FOUND;
    END $$
    """,
    # Ends the attempt. Returns the job's new status, or NULL if the lease was lost.
    f"""
    CREATE FUNCTION public.worker_finish_job(p_outcome text, p_error text) RETURNS text
    LANGUAGE plpgsql VOLATILE {_HEADER}
    DECLARE
        v_hash bytea := {_LEASE_HASH}; v_document uuid; v_pages integer; v_done integer;
        v_job record; v_now timestamptz; v_status text; v_retry_s double precision := 0;
    BEGIN
        IF p_outcome IS NULL OR p_outcome NOT IN ('completed', 'retry', 'failed')
           OR (p_outcome = 'completed') <> (p_error IS NULL) THEN
            RAISE EXCEPTION 'invalid outcome' USING ERRCODE = '22023';
        END IF;
        SELECT j.document_id INTO v_document FROM public.processing_jobs j
          WHERE j.lease_token_hash = v_hash AND j.status = 'processing';
        IF NOT FOUND THEN RETURN NULL; END IF;
        SELECT d.page_count INTO v_pages FROM public.documents d
          WHERE d.id = v_document AND d.deleted_at IS NULL FOR NO KEY UPDATE;
        IF NOT FOUND THEN RETURN NULL; END IF;
        SELECT j.id, j.attempts, j.max_attempts INTO v_job FROM public.processing_jobs j
          WHERE j.document_id = v_document AND j.lease_token_hash = v_hash
            AND j.status = 'processing' AND j.lease_expires_at > clock_timestamp()
          FOR UPDATE;
        IF NOT FOUND THEN RETURN NULL; END IF;
        v_now := clock_timestamp();

        IF p_outcome = 'completed' THEN
            SELECT count(*) INTO v_done FROM public.document_pages p
              WHERE p.job_id = v_job.id AND p.status <> 'failed'
                AND p.page_number <= v_pages;
            IF v_pages IS NULL OR v_done <> v_pages THEN
                RAISE EXCEPTION 'job is missing pages' USING ERRCODE = '23514';
            END IF;
            v_status := 'completed';
            -- The new extraction replaces any earlier one.
            DELETE FROM public.document_pages p
              WHERE p.document_id = v_document AND p.job_id <> v_job.id;
        ELSIF p_outcome = 'retry' AND v_job.attempts < v_job.max_attempts THEN
            v_status := 'queued';
            v_retry_s := (ARRAY[60, 300, 1800])[least(v_job.attempts, 3)]
                         * (0.8 + 0.4 * random());
        ELSE
            v_status := 'failed';
        END IF;

        UPDATE public.processing_attempts a
           SET outcome = CASE WHEN v_status = 'queued' THEN 'retry' ELSE v_status END,
               error_code = p_error, finished_at = v_now
         WHERE a.job_id = v_job.id AND a.outcome IS NULL;
        UPDATE public.processing_jobs j
           SET status = v_status, error_code = p_error, lease_token_hash = NULL,
               lease_expires_at = NULL, run_after = v_now + make_interval(secs => v_retry_s),
               finished_at = CASE WHEN v_status = 'queued' THEN NULL ELSE v_now END,
               updated_at = v_now
         WHERE j.id = v_job.id;
        UPDATE public.documents d SET status = v_status, updated_at = v_now
         WHERE d.id = v_document;
        RETURN v_status;
    END $$
    """,
    f"""
    CREATE FUNCTION public.broker_resolve_input(p_token text)
    RETURNS TABLE (storage_key text, size_bytes bigint, sha256 bytea)
    LANGUAGE sql VOLATILE {_HEADER}
        SELECT d.storage_key, d.size_bytes, d.sha256
          FROM public.processing_jobs j JOIN public.documents d ON d.id = j.document_id
         WHERE j.lease_token_hash = {_HASH.format("p_token")} AND j.status = 'processing'
           AND j.lease_expires_at > clock_timestamp() AND d.deleted_at IS NULL
    $$
    """,
)

_TABLES = ("processing_jobs", "processing_attempts", "document_pages", "document_elements")


def _in(values: Sequence[str]) -> str:
    return ", ".join(f"'{v}'" for v in values)  # static constants only


def _uuid(name: str, nullable: bool = False) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, UUID(as_uuid=True), nullable=nullable)


def _ts(name: str, nullable: bool = False, default: bool = False) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=sa.func.now() if default else None,
    )


def _roles() -> tuple[str, str, str, str]:
    # All validated against ^[a-z_][a-z0-9_]{0,62}$ in MigrationSettings.
    a = context.config.attributes
    return a["app_db_role"], a["worker_db_role"], a["broker_db_role"], a["owner_role"]


def _set_event_kinds(kinds: Sequence[str]) -> None:
    op.drop_constraint("ck_document_events_kind_valid", "document_events", type_="check")
    op.create_check_constraint(
        "ck_document_events_kind_valid", "document_events", f"kind IN ({_in(kinds)})"
    )


def _create_tables() -> None:
    # Target of the composite keys that tie every row to its document's own workspace.
    op.create_unique_constraint("uq_documents_id_workspace_id", "documents", ["id", "workspace_id"])

    op.create_table(
        "processing_jobs",
        _uuid("id"),
        _uuid("document_id"),
        _uuid("workspace_id"),
        _uuid("requested_by"),
        sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="4"),
        sa.Column("max_runtime_s", sa.Integer(), nullable=False, server_default="7200"),
        _ts("run_after", default=True),
        sa.Column("lease_token_hash", sa.LargeBinary(32), nullable=True),
        _ts("lease_expires_at", nullable=True),
        sa.Column("error_code", sa.String(48), nullable=True),
        _ts("created_at", default=True),
        _ts("updated_at", default=True),
        _ts("started_at", nullable=True),
        _ts("finished_at", nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_processing_jobs"),
        sa.ForeignKeyConstraint(
            ["document_id", "workspace_id"],
            ["documents.id", "documents.workspace_id"],
            name="fk_processing_jobs_document_id_documents",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"],
            ["users.id"],
            name="fk_processing_jobs_requested_by_users",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "id", "document_id", "workspace_id", name="uq_processing_jobs_id_document_workspace"
        ),
        sa.UniqueConstraint("lease_token_hash", name="uq_processing_jobs_lease_token_hash"),
        sa.CheckConstraint(
            f"status IN ({_in(JOB_STATUSES)})", name=op.f("ck_processing_jobs_status_valid")
        ),
        sa.CheckConstraint(
            "(status = 'processing') = (lease_token_hash IS NOT NULL) "
            "AND (lease_token_hash IS NULL) = (lease_expires_at IS NULL)",
            name=op.f("ck_processing_jobs_lease_consistency"),
        ),
        sa.CheckConstraint(
            "(status IN ('completed', 'failed', 'cancelled')) = (finished_at IS NOT NULL)",
            name=op.f("ck_processing_jobs_finished_consistency"),
        ),
        sa.CheckConstraint(
            "attempts BETWEEN 0 AND max_attempts AND max_attempts BETWEEN 1 AND 10 "
            "AND max_runtime_s BETWEEN 60 AND 86400",
            name=op.f("ck_processing_jobs_limits"),
        ),
        sa.CheckConstraint(f"error_code ~ '{CODE_RE}'", name=op.f("ck_processing_jobs_error_code")),
    )
    # At most one active job per document: closes the duplicate-request race.
    op.create_index(
        "uq_processing_jobs_document_id_active",
        "processing_jobs",
        ["document_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'processing')"),
    )
    op.create_index(
        "ix_processing_jobs_due",
        "processing_jobs",
        ["run_after", "created_at"],
        postgresql_where=sa.text("status IN ('queued', 'processing')"),
    )
    op.create_index(
        "ix_processing_jobs_document_id_created_at",
        "processing_jobs",
        ["document_id", "created_at"],
    )
    op.create_index(
        "ix_processing_jobs_workspace_id_created_at",
        "processing_jobs",
        ["workspace_id", "created_at"],
    )

    op.create_table(
        "processing_attempts",
        _uuid("id"),
        _uuid("job_id"),
        _uuid("document_id"),
        _uuid("workspace_id"),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("worker_id", sa.String(64), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("model_revision", sa.String(64), nullable=True),
        sa.Column("pipeline_version", sa.String(32), nullable=False),
        sa.Column("outcome", sa.String(16), nullable=True),
        sa.Column("error_code", sa.String(48), nullable=True),
        _ts("started_at"),
        _ts("finished_at", nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_processing_attempts"),
        sa.ForeignKeyConstraint(
            ["job_id", "document_id", "workspace_id"],
            ["processing_jobs.id", "processing_jobs.document_id", "processing_jobs.workspace_id"],
            name="fk_processing_attempts_job_id_processing_jobs",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "job_id", "attempt_no", name="uq_processing_attempts_job_id_attempt_no"
        ),
        sa.CheckConstraint(
            f"outcome IN ({_in(ATTEMPT_OUTCOMES)})",
            name=op.f("ck_processing_attempts_outcome_valid"),
        ),
        sa.CheckConstraint(
            "(outcome IS NULL) = (finished_at IS NULL)",
            name=op.f("ck_processing_attempts_finished_consistency"),
        ),
        sa.CheckConstraint(
            f"error_code ~ '{CODE_RE}'", name=op.f("ck_processing_attempts_error_code")
        ),
    )

    op.create_table(
        "document_pages",
        _uuid("id"),
        _uuid("job_id"),
        _uuid("document_id"),
        _uuid("workspace_id"),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("image_width", sa.Integer(), nullable=True),
        sa.Column("image_height", sa.Integer(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(48), nullable=True),
        _ts("created_at", default=True),
        _ts("updated_at", default=True),
        sa.PrimaryKeyConstraint("id", name="pk_document_pages"),
        sa.ForeignKeyConstraint(
            ["job_id", "document_id", "workspace_id"],
            ["processing_jobs.id", "processing_jobs.document_id", "processing_jobs.workspace_id"],
            name="fk_document_pages_job_id_processing_jobs",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("job_id", "page_number", name="uq_document_pages_job_id_page_number"),
        sa.UniqueConstraint(
            "id", "job_id", "document_id", "workspace_id", name="uq_document_pages_id_job"
        ),
        sa.CheckConstraint(
            f"status IN ({_in(PAGE_STATUSES)})", name=op.f("ck_document_pages_status_valid")
        ),
        sa.CheckConstraint(
            "page_number BETWEEN 1 AND 10000 AND image_width > 0 AND image_height > 0 "
            "AND input_tokens >= 0 AND output_tokens >= 0",
            name=op.f("ck_document_pages_ranges"),
        ),
        sa.CheckConstraint(
            f"(status = 'failed') = (error_code IS NOT NULL) AND error_code ~ '{CODE_RE}'",
            name=op.f("ck_document_pages_error_code"),
        ),
    )
    op.create_index("ix_document_pages_document_id", "document_pages", ["document_id"])

    op.create_table(
        "document_elements",
        _uuid("id"),
        _uuid("page_id"),
        _uuid("job_id"),
        _uuid("document_id"),
        _uuid("workspace_id"),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("heading_level", sa.Integer(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False, server_default=""),
        sa.Column("data", JSONB(), nullable=True),
        # Only if the provider really supplies them; never estimated.
        sa.Column("bbox", ARRAY(sa.Float()), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_document_elements"),
        sa.ForeignKeyConstraint(
            ["page_id", "job_id", "document_id", "workspace_id"],
            [
                "document_pages.id",
                "document_pages.job_id",
                "document_pages.document_id",
                "document_pages.workspace_id",
            ],
            name="fk_document_elements_page_id_document_pages",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("page_id", "position", name="uq_document_elements_page_id_position"),
        sa.CheckConstraint(
            f"kind IN ({_in(ELEMENT_KINDS)})", name=op.f("ck_document_elements_kind_valid")
        ),
        sa.CheckConstraint(
            "(kind = 'heading') = (heading_level IS NOT NULL) AND heading_level BETWEEN 1 AND 6",
            name=op.f("ck_document_elements_heading_level"),
        ),
        sa.CheckConstraint(
            "position BETWEEN 0 AND 9999 AND char_length(text) <= 200000",
            name=op.f("ck_document_elements_size"),
        ),
        sa.CheckConstraint(
            "(data IS NOT NULL OR kind <> 'table') AND (data IS NULL OR "
            "(jsonb_typeof(data) = 'object' AND octet_length(data::text) <= 1048576))",
            name=op.f("ck_document_elements_data"),
        ),
        sa.CheckConstraint(
            "(bbox IS NULL OR (cardinality(bbox) = 4 AND array_position(bbox, NULL) IS NULL "
            "AND 0 <= ALL (bbox) AND 1 >= ALL (bbox) AND bbox[1] < bbox[3] "
            "AND bbox[2] < bbox[4])) AND (confidence IS NULL OR confidence BETWEEN 0 AND 1)",
            name=op.f("ck_document_elements_layout"),
        ),
    )


def _create_policies(app: str, worker: str) -> None:
    member = "workspace_id IN (SELECT public.app_member_workspace_ids())"
    leased = "job_id = (SELECT public.worker_leased_job_id())"
    for table in _TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f'CREATE POLICY {table}_app_select ON {table} FOR SELECT TO "{app}" USING ({member})'
        )
    op.execute(
        f"""CREATE POLICY processing_jobs_app_insert ON processing_jobs FOR INSERT TO "{app}"
        WITH CHECK (
            workspace_id IN (SELECT public.app_editor_workspace_ids())
            AND requested_by = public.app_current_user_id()
            AND EXISTS (SELECT 1 FROM public.documents d
                        WHERE d.id = document_id AND d.deleted_at IS NULL)
        )"""
    )
    for table in ("document_pages", "document_elements"):
        op.execute(
            f'CREATE POLICY {table}_worker_select ON {table} FOR SELECT TO "{worker}" USING ({leased})'
        )
        op.execute(
            f'CREATE POLICY {table}_worker_insert ON {table} FOR INSERT TO "{worker}" '
            f"WITH CHECK ({leased})"
        )
    # A retry may replace a failed page; finished pages are immutable.
    op.execute(
        f"""CREATE POLICY document_pages_worker_update ON document_pages FOR UPDATE TO "{worker}"
        USING ({leased} AND status = 'failed') WITH CHECK ({leased})"""
    )


def _create_grants(app: str, worker: str, broker: str) -> None:
    for table in _TABLES:
        op.execute(f'REVOKE ALL ON {table} FROM PUBLIC, "{app}", "{worker}", "{broker}"')
    # The app never sees lease tokens or worker names, and cannot set status or lease.
    op.execute(
        "GRANT SELECT (id, document_id, workspace_id, requested_by, status, attempts, "
        "max_attempts, max_runtime_s, run_after, error_code, created_at, updated_at, started_at, finished_at) "
        f'ON processing_jobs TO "{app}"'
    )
    op.execute(
        f'GRANT INSERT (id, document_id, workspace_id, requested_by) ON processing_jobs TO "{app}"'
    )
    op.execute(
        "GRANT SELECT (id, job_id, document_id, workspace_id, attempt_no, provider, "
        "model_revision, pipeline_version, outcome, error_code, started_at, finished_at) "
        f'ON processing_attempts TO "{app}"'
    )
    op.execute(f'GRANT SELECT ON document_pages, document_elements TO "{app}"')

    op.execute(f'GRANT USAGE ON SCHEMA public TO "{worker}", "{broker}"')
    op.execute(f'GRANT SELECT, INSERT ON document_pages, document_elements TO "{worker}"')
    op.execute(
        "GRANT UPDATE (status, image_width, image_height, input_tokens, output_tokens, "
        f'error_code, updated_at) ON document_pages TO "{worker}"'
    )


def upgrade() -> None:
    app, worker, broker, owner = _roles()
    existing = set(
        op.get_bind()
        .execute(
            sa.text("SELECT rolname FROM pg_roles WHERE rolname IN (:w, :b)"),
            {"w": worker, "b": broker},
        )
        .scalars()
    )
    if missing := sorted({worker, broker} - existing):
        raise RuntimeError(
            f"missing database roles: {', '.join(missing)}. Run "
            "infrastructure/docker/postgres/initdb/20-processing-roles.sh first (see its header)."
        )

    _set_event_kinds((*EVENT_KINDS_0003, *NEW_EVENT_KINDS))
    _create_tables()
    for statement in _FUNCTION_SQL:
        op.execute(statement)
    for name, (args, role) in FUNCTIONS.items():
        signature = f"public.{name}({args})"
        op.execute(f'ALTER FUNCTION {signature} OWNER TO "{owner}"')
        op.execute(
            f'REVOKE ALL ON FUNCTION {signature} FROM PUBLIC, "{app}", "{worker}", "{broker}"'
        )
        if role is not None:
            grantee = context.config.attributes[role]
            op.execute(f'GRANT EXECUTE ON FUNCTION {signature} TO "{grantee}"')
    op.execute(
        """CREATE TRIGGER trg_documents_deleted AFTER UPDATE OF deleted_at ON documents
        FOR EACH ROW WHEN (OLD.deleted_at IS NULL AND NEW.deleted_at IS NOT NULL)
        EXECUTE FUNCTION public.processing_on_document_deleted()"""
    )
    _create_policies(app, worker)
    _create_grants(app, worker, broker)


def downgrade() -> None:
    _, worker, broker, _ = _roles()
    # Extracted content cannot be recreated without paying for OCR again, and 0004 code does
    # not understand processing statuses: never drop either silently.
    op.execute(
        """DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM public.processing_jobs) OR EXISTS (
            SELECT 1 FROM public.documents
             WHERE status IN ('queued', 'processing', 'completed', 'failed'))
        THEN RAISE EXCEPTION
            'refusing to downgrade: processing data exists; remove it deliberately first';
        END IF; END $$"""
    )
    op.execute("DROP TRIGGER trg_documents_deleted ON documents")
    op.execute(
        "DROP TABLE document_elements, document_pages, processing_attempts, processing_jobs CASCADE"
    )
    for name, (args, _role) in FUNCTIONS.items():
        op.execute(f"DROP FUNCTION public.{name}({args})")
    op.drop_constraint("uq_documents_id_workspace_id", "documents", type_="unique")
    op.execute(f"DELETE FROM document_events WHERE kind IN ({_in(NEW_EVENT_KINDS)})")
    _set_event_kinds(EVENT_KINDS_0003)
    op.execute(f'REVOKE USAGE ON SCHEMA public FROM "{worker}", "{broker}"')
