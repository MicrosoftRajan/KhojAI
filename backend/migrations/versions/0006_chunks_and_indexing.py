"""chunks and vector indexing: embedding spaces, indexing jobs, chunks with their sources

Access model (enforced here, not only in application code):
- app role: reads jobs, chunks and sources through workspace membership; requests indexing
  only through ``app_request_indexing`` (editor of the document's workspace).
- indexer role: no access to ``documents``, ``processing_jobs`` or ``embedding_jobs``. It
  changes job state only through functions, reads pages and elements, and inserts chunks, only
  for the extraction whose live lease token is in ``app.lease_token``.
- Indexing starts, is cancelled and is cleaned up by triggers, in the same transaction as the
  extraction or deletion that causes it.
Lock order everywhere is document, processing job, embedding job. The lease check share-locks
the document, so it queues behind a finishing extraction instead of deadlocking with it.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects.postgresql import ARRAY, UUID

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SPACE_STATUSES = ("building", "active", "retired")
OPERATIONS = ("index", "purge")
JOB_STATUSES = ("queued", "processing", "completed", "failed", "cancelled")
CHUNK_KINDS = ("text", "table", "chart")
EVENT_KINDS_0005 = (
    "upload_attempt",
    "upload_ok",
    "upload_rejected",
    "upload_throttled",
    "access_denied",
    "delete",
    "delete_storage_failed",
    "purged",
    "process_requested",
    "process_throttled",
    "process_cancelled",
)
NEW_EVENT_KINDS = ("index_requested", "index_throttled")
CODE_RE = "^[a-z][a-z0-9_]{0,47}$"
PROFILE_RE = "^[a-z0-9][a-z0-9_.-]{0,31}$"

# name -> (arguments, role attribute that may execute it; None = internal only)
FUNCTIONS: dict[str, tuple[str, str | None]] = {
    "embedding_close_active": ("uuid, text", None),
    "embedding_enqueue": ("uuid, uuid, uuid, uuid", None),
    "embedding_on_extraction_completed": ("", None),
    "embedding_on_document_deleted": ("", None),
    "app_request_indexing": ("uuid", "app_db_role"),
    "indexer_leased_source": ("", "indexer_db_role"),
    "indexer_claim_job": ("text, integer, uuid, text", "indexer_db_role"),
    "indexer_heartbeat": ("integer", "indexer_db_role"),
    "indexer_finish_job": ("text, text, integer, integer", "indexer_db_role"),
}

_HEADER = "SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$"
_HASH = "sha256(convert_to({}, 'UTF8'))"
_LEASE_HASH = _HASH.format("current_setting('app.lease_token', true)")

_FUNCTION_SQL = (
    # Internal: cancel the active jobs of a document the caller has already locked.
    f"""
    CREATE FUNCTION public.embedding_close_active(p_document uuid, p_code text) RETURNS void
    LANGUAGE sql VOLATILE {_HEADER}
        UPDATE public.embedding_jobs
           SET status = 'cancelled', error_code = p_code, lease_token_hash = NULL,
               lease_expires_at = NULL, finished_at = clock_timestamp(),
               updated_at = clock_timestamp()
         WHERE document_id = p_document AND status IN ('queued', 'processing')
    $$
    """,
    # Internal: one job per space in use. A document already queued for a space keeps its job.
    f"""
    CREATE FUNCTION public.embedding_enqueue(
        p_document uuid, p_workspace uuid, p_source uuid, p_user uuid) RETURNS void
    LANGUAGE sql VOLATILE {_HEADER}
        INSERT INTO public.embedding_jobs
            (id, document_id, workspace_id, space_id, source_job_id, operation, requested_by)
        SELECT gen_random_uuid(), p_document, p_workspace, s.id, p_source, 'index', p_user
          FROM public.embedding_spaces s WHERE s.status IN ('building', 'active')
        ON CONFLICT DO NOTHING
    $$
    """,
    # A finished extraction replaces the content, so older indexing work is obsolete.
    f"""
    CREATE FUNCTION public.embedding_on_extraction_completed() RETURNS trigger
    LANGUAGE plpgsql VOLATILE {_HEADER}
    BEGIN
        PERFORM public.embedding_close_active(NEW.document_id, 'superseded');
        PERFORM public.embedding_enqueue(
            NEW.document_id, NEW.workspace_id, NEW.id, NEW.requested_by);
        RETURN NULL;
    END $$
    """,
    # Chunks go with the document's pages (cascade). Vectors live in Qdrant, so each space that
    # may hold some gets a purge job. Qdrant cannot check leases: the purge waits until the
    # longest possible lease (600 s) after the last sign of life, plus a margin, has passed.
    f"""
    CREATE FUNCTION public.embedding_on_document_deleted() RETURNS trigger
    LANGUAGE plpgsql VOLATILE {_HEADER}
    DECLARE v_spaces uuid[]; v_last_seen timestamptz[];
    BEGIN
        SELECT array_agg(x.space_id), array_agg(x.last_seen) INTO v_spaces, v_last_seen
          FROM (SELECT j.space_id, max(j.updated_at) AS last_seen
                  FROM public.embedding_jobs j
                 WHERE j.document_id = NEW.id AND j.operation = 'index' AND j.attempts > 0
                 GROUP BY j.space_id) x;
        PERFORM public.embedding_close_active(NEW.id, 'document_deleted');
        INSERT INTO public.embedding_jobs
            (id, document_id, workspace_id, space_id, operation, max_attempts, run_after)
        SELECT gen_random_uuid(), NEW.id, NEW.workspace_id, x.space_id, 'purge', 10,
               greatest(clock_timestamp(), x.last_seen + interval '660 seconds')
          FROM unnest(v_spaces, v_last_seen) AS x (space_id, last_seen);
        RETURN NULL;
    END $$
    """,
    # Outcome code. The caller reads the job itself, through RLS.
    f"""
    CREATE FUNCTION public.app_request_indexing(p_document uuid) RETURNS text
    LANGUAGE plpgsql VOLATILE {_HEADER}
    DECLARE v_workspace uuid; v_source uuid; v_before integer; v_after integer;
    BEGIN
        SELECT d.workspace_id INTO v_workspace FROM public.documents d
          WHERE d.id = p_document AND d.deleted_at IS NULL
            AND d.workspace_id IN (SELECT public.app_editor_workspace_ids())
          FOR NO KEY UPDATE;
        IF NOT FOUND THEN RETURN 'not_found'; END IF;
        SELECT j.id INTO v_source FROM public.processing_jobs j
          WHERE j.document_id = p_document AND j.status = 'completed'
          ORDER BY j.finished_at DESC, j.id LIMIT 1;
        IF NOT FOUND THEN RETURN 'not_extracted'; END IF;
        PERFORM 1 FROM public.embedding_spaces s WHERE s.status = 'active';
        IF NOT FOUND THEN RETURN 'no_active_space'; END IF;
        SELECT count(*) INTO v_before FROM public.embedding_jobs j
          WHERE j.document_id = p_document;
        PERFORM public.embedding_enqueue(
            p_document, v_workspace, v_source, public.app_current_user_id());
        SELECT count(*) INTO v_after FROM public.embedding_jobs j
          WHERE j.document_id = p_document;
        RETURN CASE WHEN v_after > v_before THEN 'queued' ELSE 'already_active' END;
    END $$
    """,
    # The fence. No row (= no access) unless the token in app.lease_token holds a live lease of
    # an index job on a live document. Share-locks both rows until the transaction ends.
    f"""
    CREATE FUNCTION public.indexer_leased_source()
    RETURNS TABLE (source_job_id uuid, chunk_profile text)
    LANGUAGE plpgsql VOLATILE {_HEADER}
    #variable_conflict use_column
    DECLARE v_hash bytea := {_LEASE_HASH}; v_job uuid; v_document uuid;
    BEGIN
        SELECT j.id, j.document_id INTO v_job, v_document FROM public.embedding_jobs j
          WHERE j.lease_token_hash = v_hash AND j.status = 'processing'
            AND j.operation = 'index';
        IF NOT FOUND THEN RETURN; END IF;
        PERFORM 1 FROM public.documents d
          WHERE d.id = v_document AND d.deleted_at IS NULL FOR SHARE;
        IF NOT FOUND THEN RETURN; END IF;
        RETURN QUERY SELECT j.source_job_id, j.chunk_profile::text FROM public.embedding_jobs j
          WHERE j.id = v_job AND j.lease_token_hash = v_hash AND j.status = 'processing'
            AND j.lease_expires_at > clock_timestamp() FOR SHARE;
    END $$
    """,
    # Claims one due job of one space (or one whose indexer died). At most one indexer gets it.
    f"""
    CREATE FUNCTION public.indexer_claim_job(
        p_token text, p_lease_s integer, p_space uuid, p_profile text)
    RETURNS TABLE (job_id uuid, document_id uuid, workspace_id uuid, source_job_id uuid,
                   operation text, attempt integer)
    LANGUAGE plpgsql VOLATILE {_HEADER}
    #variable_conflict use_column
    DECLARE r record; v_now timestamptz := clock_timestamp();
    BEGIN
        IF p_token IS NULL OR p_token !~ '^[A-Za-z0-9_-]{{43,128}}$'
           OR p_lease_s IS NULL OR p_lease_s NOT BETWEEN 30 AND 600
           OR p_space IS NULL
           OR p_profile IS NULL OR p_profile !~ '{PROFILE_RE}' THEN
            RAISE EXCEPTION 'invalid claim arguments' USING ERRCODE = '22023';
        END IF;

        -- Crashed on the last permitted attempt: give up instead of looping forever.
        FOR r IN
            SELECT j.id FROM public.embedding_jobs j
             WHERE j.space_id = p_space AND j.status = 'processing'
               AND j.lease_expires_at <= v_now AND j.attempts >= j.max_attempts
             ORDER BY j.lease_expires_at LIMIT 20 FOR UPDATE SKIP LOCKED
        LOOP
            UPDATE public.embedding_jobs j
               SET status = 'failed', error_code = 'worker_lost', lease_token_hash = NULL,
                   lease_expires_at = NULL, finished_at = v_now, updated_at = v_now
             WHERE j.id = r.id;
        END LOOP;

        SELECT j.id, j.document_id AS doc, j.workspace_id AS ws, j.source_job_id AS source,
               j.operation AS operation, j.attempts + 1 AS next
          INTO r
          FROM public.embedding_jobs j
          JOIN public.documents d ON d.id = j.document_id
          JOIN public.embedding_spaces s ON s.id = j.space_id
         WHERE j.space_id = p_space
           AND (j.operation = 'purge' OR (d.deleted_at IS NULL AND s.status <> 'retired'))
           AND ((j.status = 'queued' AND j.run_after <= v_now)
             OR (j.status = 'processing' AND j.lease_expires_at <= v_now
                 AND j.attempts < j.max_attempts))
         ORDER BY j.run_after, j.created_at, j.id LIMIT 1
           FOR UPDATE OF j SKIP LOCKED FOR SHARE OF d SKIP LOCKED;
        IF NOT FOUND THEN RETURN; END IF;

        UPDATE public.embedding_jobs j
           SET status = 'processing', attempts = r.next, error_code = NULL,
               chunk_profile = CASE WHEN r.operation = 'index' THEN p_profile END,
               lease_token_hash = {_HASH.format("p_token")},
               lease_expires_at = v_now + make_interval(secs => p_lease_s),
               started_at = v_now, updated_at = v_now
         WHERE j.id = r.id;
        RETURN QUERY SELECT r.id, r.doc, r.ws, r.source, r.operation::text, r.next;
    END $$
    """,
    # false = lease lost, or the attempt used up its total time: stop working.
    f"""
    CREATE FUNCTION public.indexer_heartbeat(p_lease_s integer) RETURNS boolean
    LANGUAGE plpgsql VOLATILE {_HEADER}
    DECLARE v_now timestamptz;
    BEGIN
        IF p_lease_s IS NULL OR p_lease_s NOT BETWEEN 30 AND 600 THEN
            RAISE EXCEPTION 'invalid lease' USING ERRCODE = '22023';
        END IF;
        PERFORM 1 FROM public.embedding_jobs j
          WHERE j.lease_token_hash = {_LEASE_HASH} AND j.status = 'processing' FOR UPDATE;
        v_now := clock_timestamp();
        UPDATE public.embedding_jobs j
           SET lease_expires_at = v_now + make_interval(secs => p_lease_s), updated_at = v_now
         WHERE j.lease_token_hash = {_LEASE_HASH} AND j.status = 'processing'
           AND j.lease_expires_at > v_now
           AND j.started_at + make_interval(secs => j.max_runtime_s) > v_now;
        RETURN FOUND;
    END $$
    """,
    # Ends the attempt. Returns the job's new status, or NULL if the lease was lost.
    # p_vectors is what Qdrant holds for this document now, counted by the indexer.
    f"""
    CREATE FUNCTION public.indexer_finish_job(
        p_outcome text, p_error text, p_vectors integer, p_skipped integer) RETURNS text
    LANGUAGE plpgsql VOLATILE {_HEADER}
    DECLARE
        v_hash bytea := {_LEASE_HASH}; v_document uuid; v_expected integer := 0;
        v_job record; v_now timestamptz; v_status text; v_retry_s double precision := 0;
    BEGIN
        IF p_outcome IS NULL OR p_outcome NOT IN ('completed', 'retry', 'failed')
           OR (p_outcome = 'completed') <> (p_error IS NULL)
           OR (p_outcome = 'completed') <> (p_vectors IS NOT NULL AND p_skipped IS NOT NULL) THEN
            RAISE EXCEPTION 'invalid outcome' USING ERRCODE = '22023';
        END IF;
        SELECT j.document_id INTO v_document FROM public.embedding_jobs j
          WHERE j.lease_token_hash = v_hash AND j.status = 'processing';
        IF NOT FOUND THEN RETURN NULL; END IF;
        PERFORM 1 FROM public.documents d WHERE d.id = v_document FOR SHARE;
        SELECT j.id, j.attempts, j.max_attempts, j.operation, j.source_job_id, j.space_id,
               j.chunk_profile
          INTO v_job FROM public.embedding_jobs j
          WHERE j.document_id = v_document AND j.lease_token_hash = v_hash
            AND j.status = 'processing' AND j.lease_expires_at > clock_timestamp()
          FOR UPDATE;
        IF NOT FOUND THEN RETURN NULL; END IF;
        v_now := clock_timestamp();

        IF p_outcome = 'completed' THEN
            IF v_job.operation = 'index' THEN
                SELECT count(*) INTO v_expected FROM public.document_chunks c
                  WHERE c.source_job_id = v_job.source_job_id
                    AND c.chunk_profile = v_job.chunk_profile;
            END IF;
            IF p_vectors <> v_expected THEN
                RAISE EXCEPTION 'vector count does not match' USING ERRCODE = '23514';
            END IF;
            v_status := 'completed';
            -- Drop chunks made by another profile, unless another space still serves them.
            DELETE FROM public.document_chunks c
              WHERE c.source_job_id = v_job.source_job_id
                AND c.chunk_profile <> v_job.chunk_profile
                AND NOT EXISTS (
                    SELECT 1 FROM public.embedding_jobs o
                     WHERE o.source_job_id = c.source_job_id AND o.space_id <> v_job.space_id
                       AND o.chunk_profile = c.chunk_profile
                       AND o.status IN ('processing', 'completed'));
        ELSIF p_outcome = 'retry' AND v_job.attempts < v_job.max_attempts THEN
            v_status := 'queued';
            v_retry_s := (ARRAY[60, 300, 1800])[least(v_job.attempts, 3)]
                         * (0.8 + 0.4 * random());
        ELSE
            v_status := 'failed';
        END IF;

        UPDATE public.embedding_jobs j
           SET status = v_status, error_code = p_error, lease_token_hash = NULL,
               lease_expires_at = NULL, run_after = v_now + make_interval(secs => v_retry_s),
               chunk_count = p_vectors, skipped_count = p_skipped,
               finished_at = CASE WHEN v_status = 'queued' THEN NULL ELSE v_now END,
               updated_at = v_now
         WHERE j.id = v_job.id;
        RETURN v_status;
    END $$
    """,
)

_TENANT_TABLES = ("embedding_jobs", "document_chunks", "document_chunk_sources")
_TABLES = (*_TENANT_TABLES, "embedding_spaces")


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


def _check(name: str, condition: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(condition, name=op.f(name))


def _roles() -> tuple[str, str, str, str, str]:
    # All validated against ^[a-z_][a-z0-9_]{0,62}$ in MigrationSettings.
    a = context.config.attributes
    return (
        a["app_db_role"],
        a["worker_db_role"],
        a["broker_db_role"],
        a["indexer_db_role"],
        a["owner_role"],
    )


def _set_event_kinds(kinds: Sequence[str]) -> None:
    op.drop_constraint("ck_document_events_kind_valid", "document_events", type_="check")
    op.create_check_constraint(
        "ck_document_events_kind_valid", "document_events", f"kind IN ({_in(kinds)})"
    )


def _create_tables() -> None:
    # Target of the composite key that ties a chunk's sources to its own extraction.
    op.create_unique_constraint(
        "uq_document_elements_id_job",
        "document_elements",
        ["id", "job_id", "document_id", "workspace_id"],
    )

    op.create_table(
        "embedding_spaces",
        _uuid("id"),
        sa.Column("slug", sa.String(64), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("model_id", sa.String(128), nullable=False),
        sa.Column("model_revision", sa.String(64), nullable=False),
        sa.Column("dimension", sa.Integer(), nullable=False),
        sa.Column("encoding_version", sa.String(32), nullable=False),
        sa.Column("collection", sa.String(128), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="building"),
        _ts("created_at", default=True),
        _ts("updated_at", default=True),
        sa.PrimaryKeyConstraint("id", name="pk_embedding_spaces"),
        sa.UniqueConstraint("slug", name="uq_embedding_spaces_slug"),
        sa.UniqueConstraint("collection", name="uq_embedding_spaces_collection"),
        _check("ck_embedding_spaces_status_valid", f"status IN ({_in(SPACE_STATUSES)})"),
        _check("ck_embedding_spaces_dimension", "dimension BETWEEN 1 AND 8192"),
        # The same rule as scripts/mint_qdrant_token.py.
        _check("ck_embedding_spaces_collection", "collection ~ '^[a-z0-9][a-z0-9_.-]{0,127}$'"),
    )
    op.create_index(
        "uq_embedding_spaces_active",
        "embedding_spaces",
        ["status"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )

    op.create_table(
        "embedding_jobs",
        _uuid("id"),
        _uuid("document_id"),
        _uuid("workspace_id"),
        _uuid("space_id"),
        _uuid("source_job_id", nullable=True),
        sa.Column("operation", sa.String(16), nullable=False),
        sa.Column("chunk_profile", sa.String(32), nullable=True),
        _uuid("requested_by", nullable=True),
        sa.Column("status", sa.String(16), nullable=False, server_default="queued"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="4"),
        sa.Column("max_runtime_s", sa.Integer(), nullable=False, server_default="7200"),
        _ts("run_after", default=True),
        sa.Column("lease_token_hash", sa.LargeBinary(32), nullable=True),
        _ts("lease_expires_at", nullable=True),
        sa.Column("chunk_count", sa.Integer(), nullable=True),
        sa.Column("skipped_count", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(48), nullable=True),
        _ts("created_at", default=True),
        _ts("updated_at", default=True),
        _ts("started_at", nullable=True),
        _ts("finished_at", nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_embedding_jobs"),
        sa.ForeignKeyConstraint(
            ["document_id", "workspace_id"],
            ["documents.id", "documents.workspace_id"],
            name="fk_embedding_jobs_document_id_documents",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["source_job_id", "document_id", "workspace_id"],
            ["processing_jobs.id", "processing_jobs.document_id", "processing_jobs.workspace_id"],
            name="fk_embedding_jobs_source_job_id_processing_jobs",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["space_id"],
            ["embedding_spaces.id"],
            name="fk_embedding_jobs_space_id_embedding_spaces",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["requested_by"],
            ["users.id"],
            name="fk_embedding_jobs_requested_by_users",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("lease_token_hash", name="uq_embedding_jobs_lease_token_hash"),
        _check("ck_embedding_jobs_status_valid", f"status IN ({_in(JOB_STATUSES)})"),
        _check(
            "ck_embedding_jobs_operation",
            f"operation IN ({_in(OPERATIONS)}) "
            "AND (operation = 'index') = (source_job_id IS NOT NULL) "
            "AND (operation = 'index' OR chunk_profile IS NULL) "
            "AND (operation = 'purge' OR status NOT IN ('processing', 'completed') "
            "OR chunk_profile IS NOT NULL)",
        ),
        _check(
            "ck_embedding_jobs_lease_consistency",
            "(status = 'processing') = (lease_token_hash IS NOT NULL) "
            "AND (lease_token_hash IS NULL) = (lease_expires_at IS NULL)",
        ),
        _check(
            "ck_embedding_jobs_finished_consistency",
            "(status IN ('completed', 'failed', 'cancelled')) = (finished_at IS NOT NULL)",
        ),
        _check(
            "ck_embedding_jobs_limits",
            "attempts BETWEEN 0 AND max_attempts AND max_attempts BETWEEN 1 AND 10 "
            "AND max_runtime_s BETWEEN 60 AND 86400 "
            "AND chunk_count BETWEEN 0 AND 10000 AND skipped_count >= 0",
        ),
        _check(
            "ck_embedding_jobs_codes",
            f"error_code ~ '{CODE_RE}' AND chunk_profile ~ '{PROFILE_RE}'",
        ),
    )
    active = sa.text("status IN ('queued', 'processing')")
    # At most one active job per document and space: closes the duplicate-request race.
    op.create_index(
        "uq_embedding_jobs_document_id_space_id_active",
        "embedding_jobs",
        ["document_id", "space_id"],
        unique=True,
        postgresql_where=active,
    )
    op.create_index(
        "ix_embedding_jobs_due",
        "embedding_jobs",
        ["space_id", "run_after", "created_at"],
        postgresql_where=active,
    )
    op.create_index(
        "ix_embedding_jobs_document_id_created_at", "embedding_jobs", ["document_id", "created_at"]
    )
    op.create_index(
        "ix_embedding_jobs_workspace_id_created_at",
        "embedding_jobs",
        ["workspace_id", "created_at"],
    )

    op.create_table(
        "document_chunks",
        _uuid("id"),
        _uuid("workspace_id"),
        _uuid("document_id"),
        _uuid("source_job_id"),
        _uuid("first_page_id"),
        sa.Column("chunk_profile", sa.String(32), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("page_start", sa.Integer(), nullable=False),
        sa.Column("page_end", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("section_path", ARRAY(sa.Text()), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("token_count", sa.Integer(), nullable=False),
        sa.Column("content_sha256", sa.LargeBinary(32), nullable=False),
        _ts("created_at", default=True),
        sa.PrimaryKeyConstraint("id", name="pk_document_chunks"),
        # Pages are deleted with their document and when a new extraction replaces them, so
        # chunks always disappear in that same transaction.
        sa.ForeignKeyConstraint(
            ["first_page_id", "source_job_id", "document_id", "workspace_id"],
            [
                "document_pages.id",
                "document_pages.job_id",
                "document_pages.document_id",
                "document_pages.workspace_id",
            ],
            name="fk_document_chunks_first_page_id_document_pages",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint(
            "source_job_id", "chunk_profile", "sequence", name="uq_document_chunks_sequence"
        ),
        sa.UniqueConstraint(
            "id", "source_job_id", "document_id", "workspace_id", name="uq_document_chunks_id_job"
        ),
        _check("ck_document_chunks_kind_valid", f"kind IN ({_in(CHUNK_KINDS)})"),
        _check("ck_document_chunks_profile", f"chunk_profile ~ '{PROFILE_RE}'"),
        _check(
            "ck_document_chunks_ranges",
            "sequence BETWEEN 0 AND 9999 AND page_start BETWEEN 1 AND page_end "
            "AND page_end <= 10000 AND token_count BETWEEN 1 AND 8192",
        ),
        _check(
            "ck_document_chunks_size",
            "char_length(content) BETWEEN 1 AND 32000 AND octet_length(content_sha256) = 32 "
            "AND cardinality(section_path) <= 6 AND array_position(section_path, NULL) IS NULL "
            "AND octet_length(array_to_string(section_path, '')) <= 16000",
        ),
    )
    op.create_index("ix_document_chunks_document_id", "document_chunks", ["document_id"])
    op.create_index("ix_document_chunks_first_page_id", "document_chunks", ["first_page_id"])

    # The page of a source is its element's page: joined, never copied, so it cannot be wrong.
    op.create_table(
        "document_chunk_sources",
        _uuid("chunk_id"),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        _uuid("element_id"),
        _uuid("source_job_id"),
        _uuid("document_id"),
        _uuid("workspace_id"),
        sa.Column("row_start", sa.Integer(), nullable=True),
        sa.Column("row_end", sa.Integer(), nullable=True),
        sa.PrimaryKeyConstraint("chunk_id", "ordinal", name="pk_document_chunk_sources"),
        sa.UniqueConstraint("chunk_id", "element_id", name="uq_document_chunk_sources_element"),
        sa.ForeignKeyConstraint(
            ["chunk_id", "source_job_id", "document_id", "workspace_id"],
            [
                "document_chunks.id",
                "document_chunks.source_job_id",
                "document_chunks.document_id",
                "document_chunks.workspace_id",
            ],
            name="fk_document_chunk_sources_chunk_id_document_chunks",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["element_id", "source_job_id", "document_id", "workspace_id"],
            [
                "document_elements.id",
                "document_elements.job_id",
                "document_elements.document_id",
                "document_elements.workspace_id",
            ],
            name="fk_document_chunk_sources_element_id_document_elements",
            ondelete="CASCADE",
        ),
        _check(
            "ck_document_chunk_sources_ranges",
            "ordinal BETWEEN 0 AND 999 AND (row_start IS NULL) = (row_end IS NULL) "
            "AND row_start >= 0 AND row_end >= row_start",
        ),
    )
    op.create_index(
        "ix_document_chunk_sources_element_id", "document_chunk_sources", ["element_id"]
    )


def _create_triggers() -> None:
    # A changed identity would silently mix vectors of two models: make a new space instead.
    op.execute(
        """CREATE FUNCTION public.embedding_space_identity_fixed() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
        BEGIN
            RAISE EXCEPTION 'the identity of an embedding space cannot change'
                USING ERRCODE = '23514';
        END $$"""
    )
    op.execute("REVOKE ALL ON FUNCTION public.embedding_space_identity_fixed() FROM PUBLIC")
    identity = (
        "id, slug, provider, model_id, model_revision, dimension, encoding_version, collection"
    )
    old, new = (
        ", ".join(f"{row}.{column}" for column in identity.split(", ")) for row in ("OLD", "NEW")
    )
    op.execute(
        f"""CREATE TRIGGER trg_embedding_spaces_identity BEFORE UPDATE ON embedding_spaces
        FOR EACH ROW WHEN (({old}) IS DISTINCT FROM ({new}))
        EXECUTE FUNCTION public.embedding_space_identity_fixed()"""
    )
    op.execute(
        """CREATE TRIGGER trg_processing_jobs_completed AFTER UPDATE OF status ON processing_jobs
        FOR EACH ROW WHEN (OLD.status <> 'completed' AND NEW.status = 'completed')
        EXECUTE FUNCTION public.embedding_on_extraction_completed()"""
    )
    # Fires after trg_documents_deleted (triggers run in name order), keeping the lock order.
    op.execute(
        """CREATE TRIGGER trg_documents_deleted_vectors AFTER UPDATE OF deleted_at ON documents
        FOR EACH ROW WHEN (OLD.deleted_at IS NULL AND NEW.deleted_at IS NOT NULL)
        EXECUTE FUNCTION public.embedding_on_document_deleted()"""
    )


def _create_policies(app: str, indexer: str) -> None:
    member = "workspace_id IN (SELECT public.app_member_workspace_ids())"
    leased = "(SELECT l.source_job_id FROM public.indexer_leased_source() l)"
    for table in _TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(
            f'CREATE POLICY {table}_app_select ON {table} FOR SELECT TO "{app}" USING ({member})'
        )
    for table in ("document_pages", "document_elements"):
        op.execute(
            f'CREATE POLICY {table}_indexer_select ON {table} FOR SELECT TO "{indexer}" '
            f"USING (job_id = {leased})"
        )
    for table in ("document_chunks", "document_chunk_sources"):
        op.execute(
            f'CREATE POLICY {table}_indexer_select ON {table} FOR SELECT TO "{indexer}" '
            f"USING (source_job_id = {leased})"
        )
    op.execute(
        f"""CREATE POLICY document_chunks_indexer_insert ON document_chunks
        FOR INSERT TO "{indexer}" WITH CHECK ((source_job_id, chunk_profile) =
            (SELECT l.source_job_id, l.chunk_profile FROM public.indexer_leased_source() l))"""
    )
    op.execute(
        f"""CREATE POLICY document_chunk_sources_indexer_insert ON document_chunk_sources
        FOR INSERT TO "{indexer}" WITH CHECK (source_job_id = {leased})"""
    )


def _create_grants(app: str, worker: str, broker: str, indexer: str) -> None:
    for table in _TABLES:
        op.execute(
            f'REVOKE ALL ON {table} FROM PUBLIC, "{app}", "{worker}", "{broker}", "{indexer}"'
        )
    # The app never sees lease data and cannot write any of these tables.
    op.execute(
        "GRANT SELECT (id, document_id, workspace_id, space_id, source_job_id, operation, "
        "chunk_profile, requested_by, status, attempts, max_attempts, max_runtime_s, run_after, "
        "chunk_count, skipped_count, error_code, created_at, updated_at, started_at, finished_at) "
        f'ON embedding_jobs TO "{app}"'
    )
    op.execute(
        f'GRANT SELECT ON document_chunks, document_chunk_sources, embedding_spaces TO "{app}"'
    )
    op.execute(f'GRANT USAGE ON SCHEMA public TO "{indexer}"')
    op.execute(f'GRANT SELECT ON document_pages, document_elements TO "{indexer}"')
    op.execute(f'GRANT SELECT ON embedding_spaces TO "{indexer}"')  # configuration only
    op.execute(f'GRANT SELECT, INSERT ON document_chunks, document_chunk_sources TO "{indexer}"')


def upgrade() -> None:
    app, worker, broker, indexer, owner = _roles()
    exists = op.get_bind().scalar(
        sa.text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": indexer}
    )
    if not exists:
        raise RuntimeError(
            f"missing database role: {indexer}. Run "
            "infrastructure/docker/postgres/initdb/30-indexer-role.sh first (see its header)."
        )

    _set_event_kinds((*EVENT_KINDS_0005, *NEW_EVENT_KINDS))
    _create_tables()
    for statement in _FUNCTION_SQL:
        op.execute(statement)
    for name, (args, role) in FUNCTIONS.items():
        signature = f"public.{name}({args})"
        op.execute(f'ALTER FUNCTION {signature} OWNER TO "{owner}"')
        op.execute(
            f"REVOKE ALL ON FUNCTION {signature} "
            f'FROM PUBLIC, "{app}", "{worker}", "{broker}", "{indexer}"'
        )
        if role is not None:
            grantee = context.config.attributes[role]
            op.execute(f'GRANT EXECUTE ON FUNCTION {signature} TO "{grantee}"')
    _create_triggers()
    _create_policies(app, indexer)
    _create_grants(app, worker, broker, indexer)


def downgrade() -> None:
    _, _, _, indexer, _ = _roles()
    # Without these rows nothing would know which vectors in Qdrant belong to which document.
    op.execute(
        """DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM public.embedding_jobs) THEN RAISE EXCEPTION
            'refusing to downgrade: indexing data exists; remove it deliberately first';
        END IF; END $$"""
    )
    op.execute("DROP TRIGGER trg_documents_deleted_vectors ON documents")
    op.execute("DROP TRIGGER trg_processing_jobs_completed ON processing_jobs")
    for table in ("document_pages", "document_elements"):
        op.execute(f"DROP POLICY {table}_indexer_select ON {table}")
        op.execute(f'REVOKE ALL ON {table} FROM "{indexer}"')
    op.execute(
        "DROP TABLE document_chunk_sources, document_chunks, embedding_jobs, embedding_spaces"
    )
    op.execute("DROP FUNCTION public.embedding_space_identity_fixed()")
    for name, (args, _role) in FUNCTIONS.items():
        op.execute(f"DROP FUNCTION public.{name}({args})")
    op.drop_constraint("uq_document_elements_id_job", "document_elements", type_="unique")
    op.execute(f"DELETE FROM document_events WHERE kind IN ({_in(NEW_EVENT_KINDS)})")
    _set_event_kinds(EVENT_KINDS_0005)
    op.execute(f'REVOKE USAGE ON SCHEMA public FROM "{indexer}"')
