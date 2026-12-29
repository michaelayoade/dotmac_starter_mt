"""re_0009: the bin's guard knows the holds that stop everything.

re_0003's guard knows holds on a record, a series or listed records. A hold on
people, on everything, or that names nothing also stops the whole recycle bin,
and only the program knew that. The guard is kept as it was, under another
name, and a new one in its place adds the rule of the program
(``service._covers``): an open case with no target at all, or with an unreleased
target that is neither a record, a series nor a list of records.

A hold being placed and a removal wait for each other: placing takes the
company's holds lock, the guard shares it, and reads the holds after it has it.

Revision ID: re_0009_hold_guard_all
Revises: re_0008_list_retired
"""

from alembic import op

revision = "re_0009_hold_guard_all"
down_revision = "re_0008_list_retired"
branch_labels = None
depends_on = None

_GUARD = "removal_authority(uuid, uuid, uuid, uuid[])"
_TABLES = ("legal_hold_cases", "legal_hold_targets")
#: one lock for each company's holds
_LOCK = "pg_catalog.hashtextextended('records.holds:' || {tenant}::text, 0)"


def upgrade() -> None:
    op.execute(
        f"ALTER FUNCTION mod_records.{_GUARD} RENAME TO removal_authority_named;"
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
            held boolean;
        BEGIN
            PERFORM pg_catalog.pg_advisory_xact_lock_shared(
                {_LOCK.format(tenant="p_tenant")});
            SELECT EXISTS (
                SELECT 1 FROM mod_records.legal_hold_cases c
                 WHERE c.tenant_id = p_tenant AND c.status = 'open'
                   AND (
                        NOT EXISTS (
                            SELECT 1 FROM mod_records.legal_hold_targets t
                             WHERE t.tenant_id = c.tenant_id AND t.case_id = c.id)
                        OR EXISTS (
                            SELECT 1 FROM mod_records.legal_hold_targets t
                             WHERE t.tenant_id = c.tenant_id AND t.case_id = c.id
                               AND t.released_at IS NULL
                               AND t.record_id IS NULL
                               AND t.series_code IS NULL
                               AND (
                                    pg_catalog.jsonb_typeof(
                                        t.cohort_snapshot::jsonb -> 'about')
                                        = 'array'
                                    OR pg_catalog.jsonb_typeof(
                                        t.cohort_snapshot::jsonb -> 'record_ids')
                                        IS DISTINCT FROM 'array'))))
            ) INTO held;
            RETURN QUERY
                SELECT CASE WHEN held
                            THEN COALESCE(g.refusal, 'a legal hold is open')
                            ELSE g.refusal END,
                       g.action, g.entity_type, g.entity_id, g.actor
                  FROM mod_records.removal_authority_named(
                           p_tenant, p_entry, p_record, p_ids) g;
        END
        $fn$;
        """  # noqa: S608 - fixed names only
    )
    op.execute(
        f"""
        CREATE FUNCTION mod_records.hold_being_placed() RETURNS trigger
            LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $fn$
        BEGIN
            PERFORM pg_catalog.pg_advisory_xact_lock(
                {_LOCK.format(tenant="NEW.tenant_id")});
            RETURN NEW;
        END
        $fn$;
        """
    )
    for table in _TABLES:
        op.execute(
            f"CREATE TRIGGER hold_being_placed BEFORE INSERT ON mod_records.{table} "
            "FOR EACH ROW EXECUTE FUNCTION mod_records.hold_being_placed();"
        )


def downgrade() -> None:
    for table in _TABLES:
        op.execute(f"DROP TRIGGER hold_being_placed ON mod_records.{table};")
    op.execute("DROP FUNCTION mod_records.hold_being_placed();")
    op.execute(f"DROP FUNCTION mod_records.{_GUARD};")
    op.execute(
        "ALTER FUNCTION mod_records.removal_authority_named"
        "(uuid, uuid, uuid, uuid[]) RENAME TO removal_authority;"
    )
