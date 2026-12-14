"""Close the temp-schema (`pg_temp`) capture of every kernel SECURITY DEFINER path.

PostgreSQL searches the session's temporary schema FIRST for relation and type
names unless `pg_temp` is listed explicitly, and it does so even under
`SET search_path = ''`. Any role that holds TEMP on the database (PUBLIC does,
by default) can therefore shadow a non-`pg_catalog` TYPE or RELATION name that
a definer function resolves, and have the shadow's code run as the function's
owner (`app_admin`, BYPASSRLS). `pg_temp` is never searched for unqualified
FUNCTIONS or OPERATORS, wherever it sits in the path.

Two consequences, both fixed here:

1. `public.app_current_tenant_id()` (0001) was an unqualified `::uuid` with no
   pinned path. It is called from RLS policies, and so from every definer that
   touches a FORCEd table (and from product definers that call it directly). A
   temp domain named `uuid` captured the cast and ran as the definer. It is now
   `pg_catalog.current_setting(...)::pg_catalog.uuid` AND carries
   `SET search_path = pg_catalog, pg_temp`. The SET is needed beyond the
   qualification (E-3): a plpgsql INVOKER function with no SET is compiled
   against the caller's path, so an attacker who calls it first in its own
   session leaves a plan built against the attacker's temp type, which a pinned
   definer later reuses. (It stays INVOKER; the SET costs a GUC save/restore per
   call, which is accepted: it is a plpgsql function, so nothing is inlined
   away.) Behaviour for legitimate callers is identical (same result, same
   NULL-on-invalid handling).
   `public.communication_dispatches_guard()` (0032, an INVOKER trigger with a
   `text[]` DECLARE) gets the same SET, for the same reason.

2. The five relay SECURITY DEFINER functions (0011, 0012, 0035) were pinned to
   the EMPTY `search_path`, which does not protect type or relation names from
   `pg_temp`. They are re-created with `SET search_path = pg_catalog, pg_temp`
   (pg_temp explicitly LAST, so `pg_catalog` always wins), every relation,
   type and function schema-qualified, so the bodies no longer depend on the
   path at all. Qualifying keeps them safe even if a later edit forgets the
   path, and the pinned path keeps them safe if a later edit forgets to
   qualify a catalog name.

Owner, EXECUTE grants and signatures are unchanged: `CREATE OR REPLACE`
preserves the owner and ACL, the revision re-asserts the owner and the
PUBLIC revoke, and it grants nothing. No table is locked and no row is touched.

CONTRACT CHANGE: the verifier (`dotmac_kernel.migrations.verify`) used to
require an EMPTY `search_path` on these functions; it now requires exactly
`pg_catalog, pg_temp`, and refuses `''`. The `outbox_relay.v1` and
`outbox_typed_claim.v1` prerequisites are therefore bound to this revision
(see `app/migration_bindings.py`), because a database stopped at 0036 has the
old path and would be refused.

Revision ID: 0037_definer_search_path_pg_temp
Revises: 0036_typed_claim_grant
Create Date: 2026-12-12
"""

from __future__ import annotations

from alembic import op

revision = "0037_definer_search_path_pg_temp"
down_revision = "0036_typed_claim_grant"
branch_labels = None
depends_on = None

_TENANT_CLAIM_SIG = "public.claim_outbox_batch(text, integer, integer)"
_TENANT_SETTLE_SIG = (
    "public.settle_outbox_event(uuid, text, text, timestamptz, integer, text)"
)
_TYPED_CLAIM_SIG = "public.claim_outbox_batch_by_type(text, integer, integer, text[])"
_PLATFORM_CLAIM_SIG = "public.claim_platform_outbox_batch(text, integer, integer)"
_PLATFORM_SETTLE_SIG = (
    "public.settle_platform_outbox_event(uuid, text, text, timestamptz, integer, text)"
)

_ALL_SIGS = (
    _TENANT_CLAIM_SIG,
    _TENANT_SETTLE_SIG,
    _TYPED_CLAIM_SIG,
    _PLATFORM_CLAIM_SIG,
    _PLATFORM_SETTLE_SIG,
)

_PATH_NEW = "pg_catalog, pg_temp"


def _claim(name: str, table: str, extra_args: str, extra_pred: str, path: str) -> str:
    return f"""
        CREATE OR REPLACE FUNCTION public.{name}(
            p_worker pg_catalog.text, p_batch pg_catalog.int4,
            p_stale_seconds pg_catalog.int4{extra_args})
        RETURNS SETOF public.{table}
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = {path}
        AS $fn$
            UPDATE public.{table}
               SET status = 'claimed', leased_by = p_worker,
                   leased_at = pg_catalog.now()
             WHERE id IN (
               SELECT id FROM public.{table}
                WHERE {extra_pred}((status = 'pending'
                                    AND available_at <= pg_catalog.now())
                   OR (status = 'claimed'
                       AND leased_at < pg_catalog.now()
                           - pg_catalog.make_interval(secs => p_stale_seconds)))
                ORDER BY available_at
                FOR UPDATE SKIP LOCKED
                LIMIT p_batch
             )
             RETURNING *;
        $fn$;
        """  # noqa: S608 - module constants only, no input


def _settle(name: str, table: str, path: str) -> str:
    return f"""
        CREATE OR REPLACE FUNCTION public.{name}(
            p_id pg_catalog.uuid, p_worker pg_catalog.text,
            p_status pg_catalog.text, p_available_at pg_catalog.timestamptz,
            p_attempts pg_catalog.int4, p_last_error pg_catalog.text)
        RETURNS pg_catalog.bool
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = {path}
        AS $fn$
        DECLARE n pg_catalog.int4;
        BEGIN
            UPDATE public.{table}
               SET status = p_status,
                   attempts = p_attempts,
                   last_error = p_last_error,
                   available_at = COALESCE(p_available_at, available_at),
                   sent_at = CASE WHEN p_status = 'sent'
                                  THEN pg_catalog.now() ELSE sent_at END,
                   leased_by = CASE WHEN p_status IN ('sent', 'dead')
                                    THEN NULL ELSE leased_by END,
                   leased_at = CASE WHEN p_status IN ('sent', 'dead')
                                    THEN NULL ELSE leased_at END
             WHERE id = p_id AND leased_by = p_worker AND status = 'claimed';
            GET DIAGNOSTICS n = ROW_COUNT;
            RETURN n = 1;
        END
        $fn$;
        """  # noqa: S608 - module constants only, no input


def _install(path: str, *, tenant_fn: str) -> None:
    op.execute(_claim("claim_outbox_batch", "outbox_events", "", "", path))
    op.execute(_settle("settle_outbox_event", "outbox_events", path))
    op.execute(
        _claim(
            "claim_outbox_batch_by_type",
            "outbox_events",
            ", p_event_types pg_catalog.text[]",
            "event_type = ANY (p_event_types) AND ",
            path,
        )
    )
    op.execute(
        _claim("claim_platform_outbox_batch", "platform_outbox_events", "", "", path)
    )
    op.execute(_settle("settle_platform_outbox_event", "platform_outbox_events", path))
    op.execute(tenant_fn)
    # CREATE OR REPLACE keeps owner and ACL; re-assert the two invariants that
    # matter and grant NOTHING (the existing grants are the contract).
    for sig in _ALL_SIGS:
        op.execute(f"ALTER FUNCTION {sig} OWNER TO app_admin;")
        op.execute(f"REVOKE ALL ON FUNCTION {sig} FROM PUBLIC;")


_TENANT_ID_QUALIFIED = """
    CREATE OR REPLACE FUNCTION public.app_current_tenant_id()
    RETURNS pg_catalog.uuid
    LANGUAGE plpgsql
    STABLE
    SET search_path = pg_catalog, pg_temp
    AS $$
    BEGIN
        RETURN NULLIF(pg_catalog.current_setting('app.current_tenant', true), '')
               ::pg_catalog.uuid;
    EXCEPTION
        WHEN invalid_text_representation THEN
            RETURN NULL;
    END;
    $$;
    """

# The pre-0037 body, verbatim from 0001, restored by `downgrade`.
_TENANT_ID_ORIGINAL = """
    CREATE OR REPLACE FUNCTION public.app_current_tenant_id()
    RETURNS uuid
    LANGUAGE plpgsql
    STABLE
    AS $$
    BEGIN
        RETURN NULLIF(current_setting('app.current_tenant', true), '')::uuid;
    EXCEPTION
        WHEN invalid_text_representation THEN
            RETURN NULL;
    END;
    $$;
    """


_GUARD_SIG = "public.communication_dispatches_guard()"


def upgrade() -> None:
    _install(_PATH_NEW, tenant_fn=_TENANT_ID_QUALIFIED)
    op.execute(f"ALTER FUNCTION {_GUARD_SIG} SET search_path = pg_catalog, pg_temp;")


def downgrade() -> None:
    # Restores the empty path and the unqualified tenant-id body. The relay
    # bodies stay schema-qualified (behaviourally identical to 0011/0012/0035).
    # This reopens the temp-schema capture; it exists so the chain stays
    # reversible.
    _install("''", tenant_fn=_TENANT_ID_ORIGINAL)
    op.execute(f"ALTER FUNCTION {_GUARD_SIG} RESET search_path;")
