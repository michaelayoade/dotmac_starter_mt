"""The trigger function that closes a table to everything but its commands.

A module migration puts it on a table (`command_guard.road_table_statements`).
A write then passes when the command road has named the table for this
transaction, or when the login is the table's owner or a member of it (the
migration role). The login is `session_user`: a cascade runs as the owner and
is still the app's. It stops mistakes, not an attacker: the setting can be set
by hand.

Revision ID: 0052_road_only
Revises: 0051_module_states
"""

from __future__ import annotations

from alembic import op

revision = "0052_road_only"
down_revision = "0051_module_states"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION public.dotmac_road_only() RETURNS trigger
        LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $function$
        BEGIN
          IF strpos(coalesce(current_setting('dotmac.road', true), ''),
                    ',' || TG_TABLE_SCHEMA || '.' || TG_TABLE_NAME || ',') = 0
             AND NOT pg_has_role(
               session_user,
               (SELECT relowner FROM pg_class WHERE oid = TG_RELID),
               'MEMBER')
          THEN
            RAISE EXCEPTION USING ERRCODE = 'insufficient_privilege',
              MESSAGE = format('%I.%I is written through its commands only',
                               TG_TABLE_SCHEMA, TG_TABLE_NAME);
          END IF;
          IF TG_LEVEL = 'STATEMENT' THEN RETURN NULL; END IF;
          IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
          RETURN NEW;
        END
        $function$
        """
    )


def downgrade() -> None:
    # Refused while a table still uses it.
    op.execute("DROP FUNCTION public.dotmac_road_only()")
