"""The one way a record in the recycle bin is deleted for good.

A module names, in its own migration, the tables whose rows go with a record
(`dotmac_kernel.migrations.recycle_bin.declare_removal` for the record's own
module, `declare_subject_rows` for a module that keeps rows *about* records it
does not own). The function here deletes those and then the record, including
from append-only tables the application may not delete from.

The caller chooses a record, never a table. The function runs for the caller's
own organisation only and refuses a record that is not in the bin. Whether it
may go now (a real bin entry, due or marked "remove now", not held) is answered
by the module that owns the bin, which registers a function for it; without one
nothing is removed. The function writes the removal's one audit line itself, in
the same transaction.

Revision ID: 0043_record_removal
Revises: 0039_role_rights
"""

from __future__ import annotations

from alembic import op

revision = "0043_record_removal"
down_revision = "0039_role_rights"
branch_labels = None
depends_on = None

_SIGNATURE = "public.remove_binned_record(text, text, uuid, uuid, text)"


def upgrade() -> None:
    # An empty record_schema and record_table: rows keyed by the record's id
    # that go with a record of any type. An empty child_table: nothing goes.
    op.execute(
        """
        CREATE TABLE public.record_removal_tables (
            record_schema text NOT NULL,
            record_table text NOT NULL,
            child_schema text NOT NULL,
            child_table text NOT NULL,
            child_column text NOT NULL,
            via_table text,
            via_column text,
            step integer NOT NULL,
            number_column text,
            PRIMARY KEY (
                record_schema, record_table, child_schema, child_table, child_column
            ),
            CHECK ((via_table IS NULL) = (via_column IS NULL))
        );
        ALTER TABLE public.record_removal_tables OWNER TO app_admin;
        REVOKE ALL ON public.record_removal_tables FROM PUBLIC;
        CREATE TABLE public.record_removal_guards (
            guard_schema text NOT NULL,
            guard_function text NOT NULL,
            PRIMARY KEY (guard_schema, guard_function)
        );
        ALTER TABLE public.record_removal_guards OWNER TO app_admin;
        REVOKE ALL ON public.record_removal_guards FROM PUBLIC;
        """
    )
    op.execute(
        """
        CREATE FUNCTION public.remove_binned_record(
            p_schema text, p_table text, p_tenant uuid, p_record uuid,
            p_source text
        ) RETURNS void
            LANGUAGE plpgsql SECURITY DEFINER
            SET search_path = pg_catalog, pg_temp AS $fn$
        DECLARE
            r public.record_removal_tables%ROWTYPE;
            binned boolean;
            entry uuid;
            g public.record_removal_guards%ROWTYPE;
            ids uuid[] := ARRAY[p_record];
            row_ids uuid[];
            answer record;
            number_from text;
            record_number text;
        BEGIN
            IF p_tenant IS NULL
               OR p_tenant IS DISTINCT FROM public.app_current_tenant_id() THEN
                RAISE EXCEPTION 'the record belongs to another organisation'
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
            SELECT t.number_column INTO number_from
              FROM public.record_removal_tables t
             WHERE t.record_schema = p_schema AND t.record_table = p_table
               AND t.child_table = '';
            IF NOT FOUND THEN
                RAISE EXCEPTION 'removal of %.% is not declared', p_schema, p_table
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
            IF COALESCE(p_source, '') = '' THEN
                RAISE EXCEPTION 'the audit line needs a source application'
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
            EXECUTE pg_catalog.format(
                'SELECT deleted_at IS NOT NULL AND bin_entry_id IS NOT NULL, '
                'bin_entry_id FROM %I.%I '
                'WHERE tenant_id = $1 AND id = $2 FOR UPDATE',
                p_schema, p_table)
                INTO binned, entry USING p_tenant, p_record;
            IF binned IS NOT TRUE THEN
                RAISE EXCEPTION 'only a record in the recycle bin is removed'
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
            -- The record and its own rows: what a hold may cover.
            FOR r IN
                SELECT * FROM public.record_removal_tables t
                 WHERE t.record_schema = p_schema AND t.record_table = p_table
                   AND t.child_table <> '' AND t.via_table IS NULL
            LOOP
                EXECUTE pg_catalog.format(
                    'SELECT pg_catalog.array_agg(id) FROM %I.%I '
                    'WHERE tenant_id = $1 AND %I = %L',
                    r.child_schema, r.child_table, r.child_column, p_record)
                    INTO row_ids USING p_tenant;
                ids := ids || COALESCE(row_ids, ARRAY[]::uuid[]);
            END LOOP;
            IF NOT EXISTS (SELECT 1 FROM public.record_removal_guards) THEN
                RAISE EXCEPTION 'no module answers for the recycle bin'
                    USING ERRCODE = 'insufficient_privilege';
            END IF;
            FOR g IN SELECT * FROM public.record_removal_guards LOOP
                EXECUTE pg_catalog.format(
                    'SELECT * FROM %I.%I($1, $2, $3, $4)',
                    g.guard_schema, g.guard_function)
                    INTO answer USING p_tenant, entry, p_record, ids;
                IF answer IS NULL THEN
                    RAISE EXCEPTION 'the recycle bin gave no answer'
                        USING ERRCODE = 'insufficient_privilege';
                END IF;
                IF answer.refusal IS NOT NULL THEN
                    RAISE EXCEPTION '%', answer.refusal
                        USING ERRCODE = 'insufficient_privilege';
                END IF;
            END LOOP;
            IF number_from IS NOT NULL THEN
                EXECUTE pg_catalog.format(
                    'SELECT %I::text FROM %I.%I '
                    'WHERE tenant_id = $1 AND id = $2',
                    number_from, p_schema, p_table)
                    INTO record_number USING p_tenant, p_record;
            END IF;
            INSERT INTO public.audit_events (
                id, tenant_id, actor_type, actor_id, actor_party_id,
                source_application, action, entity_type, entity_id, details
            ) VALUES (
                pg_catalog.gen_random_uuid(), p_tenant,
                CASE WHEN answer.actor IS NULL THEN 'system' ELSE 'user' END,
                answer.actor::text, answer.actor, p_source, answer.action,
                answer.entity_type, answer.entity_id,
                CASE WHEN record_number IS NULL THEN '{}'::jsonb
                     ELSE pg_catalog.jsonb_build_object('number', record_number)
                END
            );
            -- What a child table's own delete guard looks for.
            PERFORM pg_catalog.set_config(
                'app.removing_record', p_record::text, true);
            FOR r IN
                SELECT * FROM public.record_removal_tables t
                 WHERE t.child_table <> ''
                   AND (t.record_schema = ''
                        OR (t.record_schema = p_schema AND t.record_table = p_table))
                 ORDER BY (t.record_schema <> ''), t.step, t.child_table
            LOOP
                IF r.via_table IS NULL THEN
                    EXECUTE pg_catalog.format(
                        'DELETE FROM %I.%I WHERE tenant_id = $1 AND %I = %L',
                        r.child_schema, r.child_table, r.child_column, p_record)
                        USING p_tenant;
                ELSE
                    EXECUTE pg_catalog.format(
                        'DELETE FROM %I.%I WHERE tenant_id = $1 AND %I IN '
                        '(SELECT id FROM %I.%I WHERE tenant_id = $1 AND %I = %L)',
                        r.child_schema, r.child_table, r.child_column,
                        r.child_schema, r.via_table, r.via_column, p_record)
                        USING p_tenant;
                END IF;
            END LOOP;
            EXECUTE pg_catalog.format(
                'DELETE FROM %I.%I WHERE tenant_id = $1 AND id = $2',
                p_schema, p_table) USING p_tenant, p_record;
            PERFORM pg_catalog.set_config('app.removing_record', '', true);
        END
        $fn$;
        """
    )
    op.execute("GRANT INSERT ON public.audit_events TO app_admin;")
    op.execute(f"ALTER FUNCTION {_SIGNATURE} OWNER TO app_admin;")
    op.execute(f"REVOKE ALL ON FUNCTION {_SIGNATURE} FROM PUBLIC;")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_SIGNATURE} TO app_user;")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION {_SIGNATURE};")
    op.execute("DROP TABLE public.record_removal_tables;")
    op.execute("DROP TABLE public.record_removal_guards;")
