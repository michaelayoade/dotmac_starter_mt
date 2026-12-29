"""A type-scoped claim of the platform outbox, and families kept for it.

======================  FOR MICHAEL TO APPROVE AT MERGE  ======================
One new function and one new grant: EXECUTE on
``public.claim_platform_outbox_batch_by_type(text, integer, integer, text[])``
for ``platform_outbox_dispatcher``. NARROWER than what the role holds: it claims
a subset of the rows ``claim_platform_outbox_batch`` already claims. No table
privilege, no role change, nothing for PUBLIC, app_user or platform_api.
And the two claims of everything, ``claim_platform_outbox_batch`` and
``claim_outbox_batch``, now claim LESS: they leave out every event type under a
prefix in ``public.claimed_event_prefixes`` (names only, written by migrations,
no grant to any role). Prerequisite ``outbox_kept_families.v1``.
An app's own relay is stopped before this is applied.
===============================================================================

The platform peer of ``claim_outbox_batch_by_type`` (0035/0036), so that the
job runner never leases another consumer's platform event, and the reverse: a
family a module consumes with its own claimer is taken only by a claim naming it.

Revision ID: 0045_platform_typed_claim
Revises: 0042_app_key_check
Create Date: 2026-12-23
"""

from __future__ import annotations

from alembic import op

revision = "0045_platform_typed_claim"
down_revision = "0042_app_key_check"
branch_labels = None
depends_on = None

_SIG = "public.claim_platform_outbox_batch_by_type(text, integer, integer, text[])"

_UNTYPED = """
    CREATE OR REPLACE FUNCTION public.claim_platform_outbox_batch(
        p_worker text, p_batch integer, p_stale_seconds integer)
    RETURNS SETOF public.platform_outbox_events
    LANGUAGE sql
    SECURITY DEFINER
    SET search_path = pg_catalog, pg_temp
    AS $fn$
        UPDATE public.platform_outbox_events
           SET status = 'claimed', leased_by = p_worker, leased_at = now()
         WHERE id IN (
           SELECT e.id FROM public.platform_outbox_events e
            WHERE ((e.status = 'pending' AND e.available_at <= now())
                OR (e.status = 'claimed'
                    AND e.leased_at < now()
                        - make_interval(secs => p_stale_seconds))){kept}
            ORDER BY e.available_at
            FOR UPDATE SKIP LOCKED
            LIMIT p_batch
         )
         RETURNING *;
    $fn$;
"""
_TENANT_UNTYPED = """
    CREATE OR REPLACE FUNCTION public.claim_outbox_batch(
        p_worker pg_catalog.text, p_batch pg_catalog.int4,
        p_stale_seconds pg_catalog.int4)
    RETURNS SETOF public.outbox_events
    LANGUAGE sql
    SECURITY DEFINER
    SET search_path = pg_catalog, pg_temp
    AS $fn$
        UPDATE public.outbox_events
           SET status = 'claimed', leased_by = p_worker,
               leased_at = pg_catalog.now()
         WHERE id IN (
           SELECT e.id FROM public.outbox_events e
            WHERE ((e.status = 'pending' AND e.available_at <= pg_catalog.now())
                OR (e.status = 'claimed'
                    AND e.leased_at < pg_catalog.now()
                        - pg_catalog.make_interval(secs => p_stale_seconds))){kept}
            ORDER BY e.available_at
            FOR UPDATE SKIP LOCKED
            LIMIT p_batch
         )
         RETURNING *;
    $fn$;
"""
_KEPT = """
              AND NOT EXISTS (
                    SELECT 1 FROM public.claimed_event_prefixes c
                     WHERE starts_with(e.event_type, c.prefix))"""


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE public.claimed_event_prefixes (
            prefix text PRIMARY KEY CHECK (prefix <> '')
        );
        ALTER TABLE public.claimed_event_prefixes OWNER TO app_admin;
        REVOKE ALL ON public.claimed_event_prefixes FROM PUBLIC;
        """
    )
    # CREATE OR REPLACE keeps the owner and the grants of 0012.
    op.execute(_UNTYPED.replace("{kept}", _KEPT))
    op.execute(_TENANT_UNTYPED.replace("{kept}", _KEPT))
    op.create_index(
        "ix_platform_outbox_events_type_available",
        "platform_outbox_events",
        ["event_type", "available_at"],
        postgresql_where="status IN ('pending', 'claimed')",
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.claim_platform_outbox_batch_by_type(
            p_worker text, p_batch integer, p_stale_seconds integer,
            p_event_types text[])
        RETURNS SETOF public.platform_outbox_events
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $fn$
            UPDATE public.platform_outbox_events
               SET status = 'claimed', leased_by = p_worker, leased_at = now()
             WHERE id IN (
               SELECT id FROM public.platform_outbox_events
                WHERE event_type = ANY (p_event_types)
                  AND ((status = 'pending' AND available_at <= now())
                    OR (status = 'claimed'
                        AND leased_at < now()
                            - make_interval(secs => p_stale_seconds)))
                ORDER BY available_at
                FOR UPDATE SKIP LOCKED
                LIMIT p_batch
             )
             RETURNING *;
        $fn$;
        """
    )
    op.execute(f"ALTER FUNCTION {_SIG} OWNER TO app_admin;")
    op.execute(f"REVOKE ALL ON FUNCTION {_SIG} FROM PUBLIC;")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_SIG} TO platform_outbox_dispatcher;")


def downgrade() -> None:
    op.execute(_UNTYPED.replace("{kept}", ""))
    op.execute(_TENANT_UNTYPED.replace("{kept}", ""))
    op.execute("DROP TABLE public.claimed_event_prefixes;")
    op.execute(f"DROP FUNCTION IF EXISTS {_SIG};")
    op.drop_index(
        "ix_platform_outbox_events_type_available",
        table_name="platform_outbox_events",
    )
