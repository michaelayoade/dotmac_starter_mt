"""re_0003: the database decides what the bin may remove.

``bin_entries`` is written only through two functions, so its timestamps and
its "remove now" mark come from the database. The kernel's removal function
asks ``removal_authority``: was there an entry for this record, is it due or
marked, and does no hold or kept file cover the record, its rows or its files?

A caller holding the application's database login can still call these
functions as the application does, naming any person; the database cannot tell
them apart. What it guarantees is the entry, the date, the holds and the audit
line.

Revision ID: re_0003_hold_guard
Revises: re_0002_recycle_bin
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.recycle_bin import (
    register_removal_guard,
    withdraw_removal_guard,
)
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import (
    RECORD_FILE_IDS_FUNCTION,
    resolve_depends_on,
)

from alembic import op

revision = "re_0003_hold_guard"
down_revision = "re_0002_recycle_bin"
branch_labels = None

REQUIRES = ("record_removal.v1", "tenant_record_files.v1")

depends_on = resolve_depends_on(REQUIRES)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.add_column(
        "bin_entries",
        sa.Column("remove_now_by", sa.Uuid(), nullable=True),
        schema="mod_records",
    )
    op.execute(
        """
        CREATE FUNCTION mod_records.open_bin_entry(
            p_tenant uuid, p_id uuid, p_type text, p_record uuid,
            p_count integer, p_by uuid, p_days integer, p_now timestamptz
        ) RETURNS void
            LANGUAGE plpgsql SECURITY DEFINER
            SET search_path = pg_catalog, pg_temp AS $fn$
        DECLARE
            at timestamptz := GREATEST(p_now, pg_catalog.now());
            days integer;
        BEGIN
            IF p_tenant IS NULL
               OR p_tenant IS DISTINCT FROM public.app_current_tenant_id()
               OR p_by IS NULL OR p_days IS NULL OR p_days < 0 THEN
                RAISE EXCEPTION 'the bin entry is refused'
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
            SELECT s.days INTO days FROM mod_records.bin_type_settings s
             WHERE s.tenant_id = p_tenant AND s.record_type = p_type;
            days := COALESCE(days, p_days);
            -- With no days it goes at once: the line then names who deleted.
            INSERT INTO mod_records.bin_entries (
                id, tenant_id, record_type, record_id, item_count,
                deleted_by, deleted_at, remove_after, remove_now_by
            ) VALUES (
                p_id, p_tenant, p_type, p_record, p_count, p_by, at,
                at + pg_catalog.make_interval(days => days),
                CASE WHEN days = 0 THEN p_by END
            );
        END
        $fn$;
        """
    )
    op.execute(
        """
        CREATE FUNCTION mod_records.mark_remove_now(
            p_tenant uuid, p_id uuid, p_by uuid
        ) RETURNS void
            LANGUAGE plpgsql SECURITY DEFINER
            SET search_path = pg_catalog, pg_temp AS $fn$
        BEGIN
            IF p_tenant IS NULL
               OR p_tenant IS DISTINCT FROM public.app_current_tenant_id()
               OR p_by IS NULL THEN
                RAISE EXCEPTION 'remove now is refused'
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
            UPDATE mod_records.bin_entries SET remove_now_by = p_by
             WHERE tenant_id = p_tenant AND id = p_id;
        END
        $fn$;
        """
    )
    op.execute(
        f"""
        CREATE FUNCTION mod_records.removal_authority(
            p_tenant uuid, p_entry uuid, p_record uuid, p_ids uuid[]
        ) RETURNS TABLE (
            refusal text, action text, entity_type text, entity_id text,
            actor uuid
        )
            LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $fn$
        DECLARE
            e mod_records.bin_entries%ROWTYPE;
            ids uuid[] := p_ids;
            named uuid[];
            why text;
        BEGIN
            SELECT * INTO e FROM mod_records.bin_entries b
             WHERE b.tenant_id = p_tenant AND b.id = p_entry
               AND b.record_id = p_record FOR UPDATE;
            IF NOT FOUND THEN
                why := 'no bin entry was made for this record';
            ELSIF e.remove_now_by IS NULL
                  AND e.remove_after > pg_catalog.clock_timestamp() THEN
                why := 'the record is not due for removal';
            END IF;
            -- Files attached now, or released by this very removal.
            ids := ids || {RECORD_FILE_IDS_FUNCTION}(p_tenant, p_ids);
            SELECT pg_catalog.array_agg(r.id) INTO named
              FROM mod_records.records r
             WHERE r.tenant_id = p_tenant
               AND (r.file_id = ANY(ids)
                    OR EXISTS (
                        SELECT 1 FROM pg_catalog.unnest(ids) AS i(id)
                         WHERE pg_catalog.strpos(
                                   pg_catalog.lower(r.source_id), i.id::text) > 0
                            OR pg_catalog.strpos(
                                   pg_catalog.lower(r.source_id),
                                   pg_catalog.replace(i.id::text, '-', '')) > 0));
            -- A hold being placed on one of those records waits.
            PERFORM 1 FROM mod_records.records r
              WHERE r.tenant_id = p_tenant AND r.id = ANY(named) FOR UPDATE;
            IF EXISTS (
                SELECT 1
                  FROM mod_records.records r
                  JOIN mod_records.legal_hold_targets t
                    ON t.tenant_id = r.tenant_id AND t.released_at IS NULL
                  JOIN mod_records.legal_hold_cases c
                    ON c.tenant_id = t.tenant_id AND c.id = t.case_id
                       AND c.status = 'open'
                 WHERE r.tenant_id = p_tenant AND r.id = ANY(named)
                   AND (t.record_id = r.id
                        OR (t.series_code = r.series_code
                            AND t.series_version = r.series_version)
                        OR COALESCE(
                               (t.cohort_snapshot::jsonb -> 'record_ids')
                                   ? r.id::text, false))
            ) THEN
                why := 'a hold covers this record';
            ELSIF EXISTS (
                SELECT 1 FROM mod_records.records r
                 WHERE r.tenant_id = p_tenant AND r.id = ANY(named)
                   AND r.file_id = ANY(ids)
                   AND r.state NOT IN
                       ('destroyed', 'transferred', 'retained_permanently')
            ) THEN
                why := 'a declared record keeps a file of this record';
            END IF;
            RETURN QUERY SELECT why, 'records.bin.remove'::text,
                e.record_type::text, e.record_id::text, e.remove_now_by;
        END
        $fn$;
        """  # noqa: S608 - the kernel's published function name only
    )
    for signature in (
        "open_bin_entry(uuid, uuid, text, uuid, integer, uuid, integer, timestamptz)",
        "mark_remove_now(uuid, uuid, uuid)",
    ):
        op.execute(f"ALTER FUNCTION mod_records.{signature} OWNER TO app_admin;")
        op.execute(f"REVOKE ALL ON FUNCTION mod_records.{signature} FROM PUBLIC;")
        op.execute(f"GRANT EXECUTE ON FUNCTION mod_records.{signature} TO app_user;")
    # The column grant is what SELECT ... FOR UPDATE needs.
    op.execute("REVOKE INSERT, UPDATE ON mod_records.bin_entries FROM app_user;")
    op.execute("GRANT UPDATE (item_count) ON mod_records.bin_entries TO app_user;")
    op.execute("GRANT SELECT, INSERT, UPDATE ON mod_records.bin_entries TO app_admin;")
    op.execute("GRANT SELECT ON mod_records.bin_type_settings TO app_admin;")
    op.execute("GRANT SELECT, UPDATE ON mod_records.records TO app_admin;")
    op.execute("GRANT SELECT ON mod_records.legal_hold_targets TO app_admin;")
    op.execute("GRANT SELECT ON mod_records.legal_hold_cases TO app_admin;")
    # A hold is lifted by releasing it, never by deleting its rows.
    op.execute("REVOKE DELETE ON mod_records.legal_hold_cases FROM app_user;")
    op.execute("REVOKE DELETE ON mod_records.legal_hold_targets FROM app_user;")
    register_removal_guard("removal_authority", schema="mod_records")


def downgrade() -> None:
    withdraw_removal_guard("removal_authority", schema="mod_records")
    op.execute("DROP FUNCTION mod_records.removal_authority(uuid, uuid, uuid, uuid[]);")
    op.execute("DROP FUNCTION mod_records.mark_remove_now(uuid, uuid, uuid);")
    op.execute(
        "DROP FUNCTION mod_records.open_bin_entry"
        "(uuid, uuid, text, uuid, integer, uuid, integer, timestamptz);"
    )
    op.execute("GRANT DELETE ON mod_records.legal_hold_cases TO app_user;")
    op.execute("GRANT DELETE ON mod_records.legal_hold_targets TO app_user;")
    op.execute("REVOKE UPDATE (item_count) ON mod_records.bin_entries FROM app_user;")
    op.execute("GRANT INSERT, UPDATE ON mod_records.bin_entries TO app_user;")
    op.drop_column("bin_entries", "remove_now_by", schema="mod_records")
