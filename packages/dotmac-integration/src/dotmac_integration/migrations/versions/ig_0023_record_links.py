"""Which record here is which record in the other app.

One table for every connection and kind of record, under forced row security.
NEW RIGHTS: ``app_user`` reads and adds links and changes only the four columns
that end one; it deletes none. Two unique indexes allow one live partner on each
side, and two triggers keep an ended link as it is and refuse a new link for a
removed record unless it is a correction. A removal is remembered with or without
a link (such a row has one id); the second trigger takes a lock on the list, so
a removal and a link made at the same time are judged one after the other. Going
back is refused while a link exists.

Revision ID: ig_0023_record_links
Revises: ig_0024_organisation_engine
Create Date: 2026-12-24
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "ig_0023_record_links"
down_revision = "ig_0024_organisation_engine"
branch_labels = None
depends_on = None

_SCHEMA = "mod_intg"
_TABLE = "tenant_record_links"
_ENDING = "ended_at, ended_as, end_reason, ended_by"
_FUNCTIONS = (
    "mod_intg.keep_ended_record_link()",
    "mod_intg.refuse_removed_record_link()",
)


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("installation_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(80), nullable=False),
        sa.Column("own_id", sa.String(240), nullable=True),
        sa.Column("other_id", sa.String(240), nullable=True),
        sa.Column(
            "by_correction", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column(
            "linked_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_as", sa.String(20), nullable=True),
        sa.Column("end_reason", sa.String(240), nullable=True),
        sa.Column("ended_by", sa.String(160), nullable=True),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_tenant_record_links_tenant",
        ),
        # No cascade: a connection that has links is not deleted from under them.
        sa.ForeignKeyConstraint(
            ["tenant_id", "installation_id"],
            [
                f"{_SCHEMA}.tenant_connector_installations.tenant_id",
                f"{_SCHEMA}.tenant_connector_installations.id",
            ],
            name="fk_tenant_record_links_installation",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_tenant_record_links_id"),
        sa.CheckConstraint(
            "(ended_at IS NULL AND ended_as IS NULL AND end_reason IS NULL "
            "AND ended_by IS NULL) OR (ended_at IS NOT NULL AND ended_as IS NOT "
            "NULL AND ended_as IN ('removed_own', 'removed_other', 'corrected') "
            "AND end_reason IS NOT NULL)",
            name="ck_tenant_record_links_ended",
        ),
        sa.CheckConstraint(
            "kind <> '' AND own_id IS DISTINCT FROM '' "
            "AND other_id IS DISTINCT FROM '' "
            "AND (own_id IS NOT NULL OR ended_as IS NOT DISTINCT FROM "
            "'removed_other') "
            "AND (other_id IS NOT NULL OR ended_as IS NOT DISTINCT FROM "
            "'removed_own')",
            name="ck_tenant_record_links_given",
        ),
        schema=_SCHEMA,
    )
    for side in ("own", "other"):
        op.create_index(
            f"uq_tenant_record_links_{side}",
            _TABLE,
            ["tenant_id", "installation_id", "kind", f"{side}_id"],
            unique=True,
            schema=_SCHEMA,
            postgresql_where=sa.text("ended_at IS NULL"),
        )
        # What every new link is checked against.
        op.create_index(
            f"ix_tenant_record_links_removed_{side}",
            _TABLE,
            ["tenant_id", "installation_id", "kind", f"{side}_id"],
            schema=_SCHEMA,
            postgresql_where=sa.text(f"ended_as = 'removed_{side}'"),
        )
    op.execute(
        """
        CREATE FUNCTION mod_intg.keep_ended_record_link()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF OLD.ended_at IS NOT NULL THEN
                RAISE EXCEPTION 'record_link_ended_stays'
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        "CREATE TRIGGER trg_record_link_ended_stays BEFORE UPDATE ON "
        "mod_intg.tenant_record_links FOR EACH ROW "
        "EXECUTE FUNCTION mod_intg.keep_ended_record_link();"
    )
    # AFTER the insert: by then it has waited on the unique index for whoever
    # was ending the old link. The lock makes a removal and links of the same
    # list wait for each other, and the queries that follow see how that ended.
    op.execute(
        """
        CREATE FUNCTION mod_intg.refuse_removed_record_link()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            list text := concat_ws('/', NEW.tenant_id, NEW.installation_id,
                                   NEW.kind);
        BEGIN
            -- Born ended: only the memory of a removal, with its one id.
            IF NEW.ended_at IS NOT NULL AND NOT (
                (NEW.ended_as = 'removed_own' AND NEW.other_id IS NULL)
                OR (NEW.ended_as = 'removed_other' AND NEW.own_id IS NULL)
            ) THEN
                RAISE EXCEPTION 'record_link_born_ended'
                    USING ERRCODE = 'check_violation';
            END IF;
            -- One lock per list, however many rows a save adds: links share
            -- it, the memory of a removal takes it alone.
            IF NEW.ended_at IS NULL THEN
                PERFORM pg_advisory_xact_lock_shared(hashtextextended(list, 0));
            ELSE
                PERFORM pg_advisory_xact_lock(hashtextextended(list, 0));
            END IF;
            IF NEW.ended_at IS NULL AND NOT NEW.by_correction AND (
                EXISTS (
                    SELECT 1 FROM mod_intg.tenant_record_links
                    WHERE tenant_id = NEW.tenant_id
                      AND installation_id = NEW.installation_id
                      AND kind = NEW.kind
                      AND own_id = NEW.own_id AND ended_as = 'removed_own'
                ) OR EXISTS (
                    SELECT 1 FROM mod_intg.tenant_record_links
                    WHERE tenant_id = NEW.tenant_id
                      AND installation_id = NEW.installation_id
                      AND kind = NEW.kind
                      AND other_id = NEW.other_id AND ended_as = 'removed_other'
                )
            ) THEN
                RAISE EXCEPTION 'record_link_removed'
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        "CREATE TRIGGER trg_record_link_removed AFTER INSERT ON "
        "mod_intg.tenant_record_links FOR EACH ROW "
        "EXECUTE FUNCTION mod_intg.refuse_removed_record_link();"
    )
    for function in _FUNCTIONS:
        op.execute(f"REVOKE ALL ON FUNCTION {function} FROM PUBLIC;")
    table = f"{_SCHEMA}.{_TABLE}"
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"""
        CREATE POLICY {_TABLE}_tenant_isolation ON {table}
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        """
    )
    for login in ("PUBLIC", "platform_api", "app_user"):
        op.execute(f"REVOKE ALL ON {table} FROM {login};")
    op.execute(f"GRANT SELECT, INSERT, UPDATE ({_ENDING}) ON {table} TO app_user;")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO app_admin;")


def downgrade() -> None:
    # Row security is forced, so it is lifted first: otherwise a login without
    # BYPASSRLS would see the table as empty. A refusal undoes that too.
    op.execute(
        """
        DO $$
        BEGIN
            ALTER TABLE mod_intg.tenant_record_links NO FORCE ROW LEVEL SECURITY;
            IF EXISTS (SELECT 1 FROM mod_intg.tenant_record_links) THEN
                RAISE EXCEPTION 'ig_0023 downgrade refuses while record links '
                    'exist';
            END IF;
        END $$;
        """
    )
    op.drop_table(_TABLE, schema=_SCHEMA)
    for function in _FUNCTIONS:
        op.execute(f"DROP FUNCTION {function};")
