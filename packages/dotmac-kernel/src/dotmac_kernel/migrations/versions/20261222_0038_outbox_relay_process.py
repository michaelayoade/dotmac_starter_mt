"""A reclaimed lease counts as an attempt, and claiming reads the index. NO GRANT.

`claim_outbox_batch_by_type` (0035, re-pinned by 0037) took over an expired
lease without touching `attempts`, so an event whose handler killed the process
was delivered again for ever. It now adds one to `attempts` when the row it
claims was still `claimed`. It also looks each wanted type up on its own in
`ix_outbox_events_type_available` instead of sorting the whole due backlog.
Signature unchanged, and `CREATE OR REPLACE` keeps its owner and ACL. The caller settles an event whose
claimed `attempts` has reached its limit (`messaging.worker`).

The unfiltered `claim_outbox_batch` and the platform claim are NOT changed:
their callers lease whole batches, so charging a reclaim would also charge the
rows that were leased but never started.

Same hardening as 0037: SECURITY DEFINER, `search_path = pg_catalog, pg_temp`,
schema-qualified, owned by `app_admin`, EXECUTE revoked from PUBLIC.

Revision ID: 0038_outbox_relay_process
Revises: 0037_definer_search_path_pg_temp
Create Date: 2026-12-22
"""

from __future__ import annotations

from alembic import op

revision = "0038_outbox_relay_process"
down_revision = "0037_definer_search_path_pg_temp"
branch_labels = None
depends_on = None

_TYPED_CLAIM_SIG = "public.claim_outbox_batch_by_type(text, integer, integer, text[])"

_CHARGE = (
    ",\n                   attempts = attempts\n"
    "                       + CASE WHEN status = 'claimed' THEN 1 ELSE 0 END"
)


def _typed_claim(charge: str) -> str:
    """The body as 0037 left it; `downgrade` restores it."""
    return f"""
        CREATE OR REPLACE FUNCTION public.claim_outbox_batch_by_type(
            p_worker pg_catalog.text, p_batch pg_catalog.int4,
            p_stale_seconds pg_catalog.int4, p_event_types pg_catalog.text[])
        RETURNS SETOF public.outbox_events
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $fn$
            UPDATE public.outbox_events
               SET status = 'claimed', leased_by = p_worker,
                   leased_at = pg_catalog.now(){charge}
             WHERE id IN (
               SELECT id FROM public.outbox_events
                WHERE event_type = ANY (p_event_types)
                  AND ((status = 'pending'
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


def _claim_by_index(charge: str) -> str:
    """One index range per wanted type, so a large backlog is not sorted on
    every claim: at most `p_batch` rows are read per type, then the oldest
    `p_batch` of those are taken."""
    return f"""
        CREATE OR REPLACE FUNCTION public.claim_outbox_batch_by_type(
            p_worker pg_catalog.text, p_batch pg_catalog.int4,
            p_stale_seconds pg_catalog.int4, p_event_types pg_catalog.text[])
        RETURNS SETOF public.outbox_events
        LANGUAGE sql
        SECURITY DEFINER
        SET search_path = pg_catalog, pg_temp
        AS $fn$
            UPDATE public.outbox_events
               SET status = 'claimed', leased_by = p_worker,
                   leased_at = pg_catalog.now(){charge}
             WHERE id = ANY (ARRAY(
               SELECT r.id
                 FROM (SELECT DISTINCT pg_catalog.unnest(p_event_types) AS et) k
                CROSS JOIN LATERAL (
                  SELECT e.id, e.available_at FROM public.outbox_events e
                   WHERE e.event_type = k.et
                     AND e.available_at <= pg_catalog.now()
                     AND e.status IN ('pending', 'claimed')
                     AND (e.status = 'pending'
                          OR e.leased_at < pg_catalog.now()
                             - pg_catalog.make_interval(secs => p_stale_seconds))
                   ORDER BY e.available_at
                   LIMIT p_batch
                     FOR UPDATE SKIP LOCKED
                ) r
                ORDER BY r.available_at
                LIMIT p_batch
             ))
             RETURNING *;
        $fn$;
        """  # noqa: S608 - module constants only, no input


def upgrade() -> None:
    op.execute(_claim_by_index(_CHARGE))
    op.execute(f"ALTER FUNCTION {_TYPED_CLAIM_SIG} OWNER TO app_admin;")
    op.execute(f"REVOKE ALL ON FUNCTION {_TYPED_CLAIM_SIG} FROM PUBLIC;")


def downgrade() -> None:
    op.execute(_typed_claim(""))
