"""The oldest unfinished save, for the resource API's change list.

One new function, ``public.dotmac_oldest_unfinished_save()``: the start time
(whole seconds) of the oldest unfinished transaction of this database that has
saved a stamped row, or the current clock time when there is none. It returns
nothing else: no login, query text, process or count.

On a standby it returns NULL, so the reader refuses: the writers' locks are on
the primary and are not visible there.

It reads only the advisory locks the stamping trigger takes, from ``pg_locks``,
which every role can already see. So it is SECURITY INVOKER with a fixed
``search_path``, and needs no ``pg_read_all_stats``, superuser or role change.
EXECUTE for the two roles that serve reads, ``app_user`` and ``platform_api``;
nothing for PUBLIC.

Revision ID: 0053_settle_save_mark
Revises: 0052_road_only
Create Date: 2026-12-24
"""

from __future__ import annotations

from alembic import op

revision = "0053_settle_save_mark"
down_revision = "0052_road_only"
branch_labels = None
depends_on = None

_SIG = "public.dotmac_oldest_unfinished_save()"


def upgrade() -> None:
    # 1148015478 and 1577836800: resource_api._MARK_CLASS and _MARK_EPOCH.
    op.execute(
        """
        CREATE FUNCTION public.dotmac_oldest_unfinished_save()
        RETURNS pg_catalog.timestamptz
        LANGUAGE sql
        VOLATILE
        SECURITY INVOKER
        SET search_path = pg_catalog, pg_temp
        AS $fn$
            SELECT CASE WHEN NOT pg_catalog.pg_is_in_recovery() THEN COALESCE(
                     pg_catalog.to_timestamp(
                       1577836800 + min(l.objid::pg_catalog.int8)),
                     pg_catalog.clock_timestamp()) END
              FROM pg_catalog.pg_locks l
             WHERE l.locktype = 'advisory'
               AND l.classid = 1148015478::pg_catalog.oid
               AND l.objsubid = 2
               AND l.database = (
                     SELECT d.oid FROM pg_catalog.pg_database d
                      WHERE d.datname = pg_catalog.current_database())
        $fn$
        """
    )
    op.execute(f"REVOKE ALL ON FUNCTION {_SIG} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_SIG} TO app_user, platform_api")


def downgrade() -> None:
    op.execute(f"DROP FUNCTION {_SIG}")
