"""The key check of an application's main key. GRANT: SELECT to app_user.

`app_key_checks` holds, per main key, its id, a check value (HMAC of a fixed
text under the derived settings key) and the PUBLIC half of the sealing pair. No
key material: a web process or worker compares what it holds with this row and
refuses to start when they differ (`dotmac_kernel.app_keys.start_check`).

Platform catalog posture: no tenant_id, no RLS. `app_user` and `platform_api`
may READ (the start check runs as the online login) and never write; rows are
written by the offline `dotmac-app-key` command as `app_admin`.

`app` and `installation` name whose key this is; key files carry the same.
`exported_at` is set only after a copy was written and opened again; without it
`rewrite` and `retire` refuse.

`database_mark` holds the cluster, database and table numbers from when the key
was last confirmed here. A dump restored elsewhere, or over this database, has
others, and `pause` overwrites it, so outside work stays paused until
`confirm-restore`.

`app_key_guard()` refuses a NEW value written under an app key that is not the
active one, so a process still running with an old key cannot write something
`retire` would leave unreadable. It holds a shared advisory lock to the end of
the writing transaction; the command takes the exclusive one to switch keys, so
every old-key write is either committed before the switch (and rewritten) or
refused after it. It runs as the CALLER: no definer, no new privilege. A module
with a `sealed_value` column attaches it to its own table.

Revision ID: 0042_app_key_check
Revises: 0043_record_removal
Create Date: 2026-12-22
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "0042_app_key_check"
down_revision = "0043_record_removal"
branch_labels = None
depends_on = None

_TABLE = "public.app_key_checks"

# The column to guard is the trigger's argument. The two stored forms are
# `enc:<key_id>:...` and `sealed:v1:<key_id>:...`; app key ids start `ak-`.
_GUARD = r"""
CREATE FUNCTION public.app_key_guard() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $fn$
DECLARE
    value pg_catalog.text := pg_catalog.to_jsonb(NEW) OPERATOR(pg_catalog.->>) TG_ARGV[0];
    found pg_catalog.text[];
BEGIN
    IF TG_OP = 'UPDATE' AND value IS NOT DISTINCT FROM
            (pg_catalog.to_jsonb(OLD) OPERATOR(pg_catalog.->>) TG_ARGV[0]) THEN
        RETURN NEW;
    END IF;
    found := pg_catalog.regexp_match(value, '^(enc|sealed:v1):(ak-[^:]*):');
    IF found IS NULL THEN
        RETURN NEW;
    END IF;
    IF pg_catalog.current_setting('transaction_isolation') <> 'read committed' THEN
        RAISE EXCEPTION 'a value under an app key is written at read committed only'
            USING ERRCODE = 'check_violation';
    END IF;
    PERFORM pg_catalog.pg_advisory_xact_lock_shared(
        pg_catalog.hashtext('dotmac.app_key'));
    IF NOT EXISTS (SELECT 1 FROM public.app_key_checks c
                    WHERE c.key_id = found[2] AND c.status = 'active') THEN
        RAISE EXCEPTION 'app key % is not the active key: restart this process', found[2]
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$fn$;
"""


def upgrade() -> None:
    op.create_table(
        "app_key_checks",
        sa.Column("key_id", sa.String(length=64), nullable=False),
        sa.Column("app", sa.String(length=40), nullable=False),
        sa.Column("installation", sa.String(length=32), nullable=False),
        sa.Column("exported_at", sa.DateTime(timezone=True)),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("settings_check", sa.String(length=64), nullable=False),
        sa.Column("outside_public", sa.String(length=64), nullable=False),
        sa.Column("database_mark", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("key_id", name="pk_app_key_checks"),
        sa.CheckConstraint(
            "status IN ('active', 'retired')", name="ck_app_key_checks_status"
        ),
        schema="public",
    )
    op.create_index(
        "uq_app_key_checks_one_active",
        "app_key_checks",
        ["status"],
        unique=True,
        schema="public",
        postgresql_where=sa.text("status = 'active'"),
    )
    op.execute(f"REVOKE ALL ON {_TABLE} FROM PUBLIC, app_user, platform_api;")
    op.execute(f"GRANT SELECT ON {_TABLE} TO app_user, platform_api;")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_TABLE} TO app_admin;")
    op.execute(_GUARD)
    op.execute(
        "CREATE TRIGGER app_key_guard BEFORE INSERT OR UPDATE ON "
        "public.domain_settings FOR EACH ROW "
        "EXECUTE FUNCTION public.app_key_guard('value_text');"
    )


def downgrade() -> None:
    # Holds no key and no secret: without it the start check has nothing to
    # compare against, and nothing becomes readable or unreadable.
    op.execute("DROP TRIGGER app_key_guard ON public.domain_settings;")
    op.execute("DROP FUNCTION public.app_key_guard();")
    op.drop_table("app_key_checks", schema="public")
