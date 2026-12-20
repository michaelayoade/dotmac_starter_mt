"""Pin the lookup path of the six timer functions that run with owner rights.

Each timer plane exposes three functions that execute as their owner so the
online roles never receive history-rewrite rights. They were created with an
empty lookup path, which still lets a session's temporary schema resolve type
and relation names ahead of the system catalogue. This revision pins every one
of them to ``pg_catalog, pg_temp`` (system catalogue first, temporary schema
last), written unquoted so it is two schema names rather than one.

Scope is deliberately narrow:

* only the lookup-path setting of each function changes;
* owner, privileges, signatures and bodies are untouched, and no row or table
  is locked;
* the work is a server-side ``DO`` block driven by the database's own catalog,
  never by the plane selection, so a function that exists is pinned even when
  the assembly's selection was later narrowed;
* the block refuses to run, and refuses to finish, when the catalog is not in
  the expected state (an unrecognised owner-rights function in ``mod_timers``,
  a known function in an unexpected state, or any owner-rights function left
  unpinned afterwards), and it re-reads owner, privileges and bodies to prove
  they did not move.

It imports nothing from the Kernel and requires no Kernel revision, so the
module's Kernel floor is unchanged.

Downgrade restores the previous empty path. That restores the earlier, weaker
state; production is build-forward.

Revision ID: dt_0004_definer_pg_temp
Revises: dt_0003_typed_claim
Create Date: 2026-12-19
"""

from __future__ import annotations

from alembic import op

revision = "dt_0004_definer_pg_temp"
down_revision = "dt_0003_typed_claim"
branch_labels = None
depends_on = None

MODULE_CODE = "durable_timers"
COMMON_REQUIRES: tuple[str, ...] = ()
TENANT_REQUIRES: tuple[str, ...] = ()
PLATFORM_REQUIRES: tuple[str, ...] = ()

# The six signatures created by dt_0001, spelled exactly as dt_0001 spells them.
SIGNATURES: tuple[str, ...] = (
    "mod_timers.transition_timer(uuid,uuid,text,text,timestamp with time zone)",
    "mod_timers.transition_platform_timer(uuid,text,text,timestamp with time zone)",
    "mod_timers.lock_timer_identity(uuid,text,text,text,text)",
    "mod_timers.lock_platform_timer_identity(text,text,text,text)",
    "mod_timers.purge_timer_history(uuid,timestamp with time zone,integer)",
    "mod_timers.purge_platform_timer_history(timestamp with time zone,integer)",
)

# The two statements are written out in full (not assembled at import) so a
# reviewer, and the migration gate, read exactly the SQL that runs. They differ
# only in the value set, the previous state accepted and the final state
# asserted. How PostgreSQL stores each setting in pg_proc.proconfig:
#   previous (empty path): search_path=""
#   final (this revision): search_path=pg_catalog, pg_temp
_UPGRADE_SQL = """
DO $dt0004$
DECLARE
    sigs pg_catalog.text[] := ARRAY['mod_timers.transition_timer(uuid,uuid,text,text,timestamp with time zone)', 'mod_timers.transition_platform_timer(uuid,text,text,timestamp with time zone)', 'mod_timers.lock_timer_identity(uuid,text,text,text,text)', 'mod_timers.lock_platform_timer_identity(text,text,text,text)', 'mod_timers.purge_timer_history(uuid,timestamp with time zone,integer)', 'mod_timers.purge_platform_timer_history(timestamp with time zone,integer)'];
    sig pg_catalog.text;
    fingerprint_before pg_catalog.text;
    fingerprint_after pg_catalog.text;
    n pg_catalog.int8;
BEGIN
    SELECT COALESCE(pg_catalog.md5(pg_catalog.string_agg(
                   p.oid::pg_catalog.text || '|' || p.proowner::pg_catalog.text
                   || '|' || COALESCE(p.proacl::pg_catalog.text, '')
                   || '|' || pg_catalog.md5(p.prosrc),
                   ',' ORDER BY p.oid)), '') INTO fingerprint_before
      FROM pg_catalog.pg_proc p
      JOIN pg_catalog.pg_namespace s ON s.oid = p.pronamespace
     WHERE s.nspname = 'mod_timers';

    -- Pre-assertion 1: the schema holds no owner-rights function we do not know.
    SELECT pg_catalog.count(*) INTO n
      FROM pg_catalog.pg_proc p
      JOIN pg_catalog.pg_namespace s ON s.oid = p.pronamespace
     WHERE s.nspname = 'mod_timers'
       AND p.prosecdef
       AND p.oid NOT IN (
           SELECT pg_catalog.to_regprocedure(k)::pg_catalog.oid
             FROM pg_catalog.unnest(sigs) AS k
            WHERE pg_catalog.to_regprocedure(k) IS NOT NULL);
    IF n <> 0 THEN
        RAISE EXCEPTION USING
            MESSAGE = 'dt_0004 refused: unrecognised owner-rights function(s) in mod_timers: '
                      || n::pg_catalog.text,
            ERRCODE = 'integrity_constraint_violation';
    END IF;

    FOREACH sig IN ARRAY sigs LOOP
        IF pg_catalog.to_regprocedure(sig) IS NOT NULL THEN
            -- Pre-assertion 2: each function that exists is an owner-rights
            -- function with no setting, the previous setting or the final one;
            -- any other setting is refused rather than overwritten.
            SELECT pg_catalog.count(*) INTO n
              FROM pg_catalog.pg_proc p
             WHERE p.oid = pg_catalog.to_regprocedure(sig)::pg_catalog.oid
               AND p.prosecdef
               AND (p.proconfig IS NULL
                    OR p.proconfig = ARRAY['search_path=""']::pg_catalog.text[]
                    OR p.proconfig = ARRAY['search_path=pg_catalog, pg_temp']::pg_catalog.text[]);
            IF n <> 1 THEN
                RAISE EXCEPTION USING
                    MESSAGE = 'dt_0004 refused: unexpected state for ' || sig,
                    ERRCODE = 'integrity_constraint_violation';
            END IF;
            EXECUTE 'ALTER FUNCTION ' || sig || $q$ SET search_path = pg_catalog, pg_temp$q$;
        END IF;
    END LOOP;

    -- Post-assertion 1: every owner-rights function is pinned exactly.
    SELECT pg_catalog.count(*) INTO n
      FROM pg_catalog.pg_proc p
      JOIN pg_catalog.pg_namespace s ON s.oid = p.pronamespace
     WHERE s.nspname = 'mod_timers'
       AND p.prosecdef
       AND p.proconfig IS DISTINCT FROM ARRAY['search_path=pg_catalog, pg_temp']::pg_catalog.text[];
    IF n <> 0 THEN
        RAISE EXCEPTION USING
            MESSAGE = 'dt_0004 failed: owner-rights function(s) not pinned: '
                      || n::pg_catalog.text,
            ERRCODE = 'integrity_constraint_violation';
    END IF;

    -- Post-assertion 2: identity, owner, privileges and bodies did not move.
    SELECT COALESCE(pg_catalog.md5(pg_catalog.string_agg(
                   p.oid::pg_catalog.text || '|' || p.proowner::pg_catalog.text
                   || '|' || COALESCE(p.proacl::pg_catalog.text, '')
                   || '|' || pg_catalog.md5(p.prosrc),
                   ',' ORDER BY p.oid)), '') INTO fingerprint_after
      FROM pg_catalog.pg_proc p
      JOIN pg_catalog.pg_namespace s ON s.oid = p.pronamespace
     WHERE s.nspname = 'mod_timers';
    IF fingerprint_after IS DISTINCT FROM fingerprint_before THEN
        RAISE EXCEPTION USING
            MESSAGE = 'dt_0004 failed: owner, privileges or body changed',
            ERRCODE = 'integrity_constraint_violation';
    END IF;
END
$dt0004$;
"""

_DOWNGRADE_SQL = """
DO $dt0004$
DECLARE
    sigs pg_catalog.text[] := ARRAY['mod_timers.transition_timer(uuid,uuid,text,text,timestamp with time zone)', 'mod_timers.transition_platform_timer(uuid,text,text,timestamp with time zone)', 'mod_timers.lock_timer_identity(uuid,text,text,text,text)', 'mod_timers.lock_platform_timer_identity(text,text,text,text)', 'mod_timers.purge_timer_history(uuid,timestamp with time zone,integer)', 'mod_timers.purge_platform_timer_history(timestamp with time zone,integer)'];
    sig pg_catalog.text;
    fingerprint_before pg_catalog.text;
    fingerprint_after pg_catalog.text;
    n pg_catalog.int8;
BEGIN
    SELECT COALESCE(pg_catalog.md5(pg_catalog.string_agg(
                   p.oid::pg_catalog.text || '|' || p.proowner::pg_catalog.text
                   || '|' || COALESCE(p.proacl::pg_catalog.text, '')
                   || '|' || pg_catalog.md5(p.prosrc),
                   ',' ORDER BY p.oid)), '') INTO fingerprint_before
      FROM pg_catalog.pg_proc p
      JOIN pg_catalog.pg_namespace s ON s.oid = p.pronamespace
     WHERE s.nspname = 'mod_timers';

    -- Pre-assertion 1: the schema holds no owner-rights function we do not know.
    SELECT pg_catalog.count(*) INTO n
      FROM pg_catalog.pg_proc p
      JOIN pg_catalog.pg_namespace s ON s.oid = p.pronamespace
     WHERE s.nspname = 'mod_timers'
       AND p.prosecdef
       AND p.oid NOT IN (
           SELECT pg_catalog.to_regprocedure(k)::pg_catalog.oid
             FROM pg_catalog.unnest(sigs) AS k
            WHERE pg_catalog.to_regprocedure(k) IS NOT NULL);
    IF n <> 0 THEN
        RAISE EXCEPTION USING
            MESSAGE = 'dt_0004 refused: unrecognised owner-rights function(s) in mod_timers: '
                      || n::pg_catalog.text,
            ERRCODE = 'integrity_constraint_violation';
    END IF;

    FOREACH sig IN ARRAY sigs LOOP
        IF pg_catalog.to_regprocedure(sig) IS NOT NULL THEN
            -- Pre-assertion 2: each function that exists is an owner-rights
            -- function with no setting, the previous setting or the final one;
            -- any other setting is refused rather than overwritten.
            SELECT pg_catalog.count(*) INTO n
              FROM pg_catalog.pg_proc p
             WHERE p.oid = pg_catalog.to_regprocedure(sig)::pg_catalog.oid
               AND p.prosecdef
               AND (p.proconfig IS NULL
                    OR p.proconfig = ARRAY['search_path=pg_catalog, pg_temp']::pg_catalog.text[]
                    OR p.proconfig = ARRAY['search_path=""']::pg_catalog.text[]);
            IF n <> 1 THEN
                RAISE EXCEPTION USING
                    MESSAGE = 'dt_0004 refused: unexpected state for ' || sig,
                    ERRCODE = 'integrity_constraint_violation';
            END IF;
            EXECUTE 'ALTER FUNCTION ' || sig || $q$ SET search_path = ''$q$;
        END IF;
    END LOOP;

    -- Post-assertion 1: every owner-rights function is pinned exactly.
    SELECT pg_catalog.count(*) INTO n
      FROM pg_catalog.pg_proc p
      JOIN pg_catalog.pg_namespace s ON s.oid = p.pronamespace
     WHERE s.nspname = 'mod_timers'
       AND p.prosecdef
       AND p.proconfig IS DISTINCT FROM ARRAY['search_path=""']::pg_catalog.text[];
    IF n <> 0 THEN
        RAISE EXCEPTION USING
            MESSAGE = 'dt_0004 failed: owner-rights function(s) not pinned: '
                      || n::pg_catalog.text,
            ERRCODE = 'integrity_constraint_violation';
    END IF;

    -- Post-assertion 2: identity, owner, privileges and bodies did not move.
    SELECT COALESCE(pg_catalog.md5(pg_catalog.string_agg(
                   p.oid::pg_catalog.text || '|' || p.proowner::pg_catalog.text
                   || '|' || COALESCE(p.proacl::pg_catalog.text, '')
                   || '|' || pg_catalog.md5(p.prosrc),
                   ',' ORDER BY p.oid)), '') INTO fingerprint_after
      FROM pg_catalog.pg_proc p
      JOIN pg_catalog.pg_namespace s ON s.oid = p.pronamespace
     WHERE s.nspname = 'mod_timers';
    IF fingerprint_after IS DISTINCT FROM fingerprint_before THEN
        RAISE EXCEPTION USING
            MESSAGE = 'dt_0004 failed: owner, privileges or body changed',
            ERRCODE = 'integrity_constraint_violation';
    END IF;
END
$dt0004$;
"""


def upgrade_sql() -> str:
    """The one statement the upgrade emits."""
    return _UPGRADE_SQL


def downgrade_sql() -> str:
    """The one statement the downgrade emits (restores the previous path)."""
    return _DOWNGRADE_SQL


def upgrade() -> None:
    op.execute(_UPGRADE_SQL)


def downgrade() -> None:
    op.execute(_DOWNGRADE_SQL)
