"""A list can be paused as "source restored" (D-2508).

The check on the paused words of an organisation's lists takes one more; no row is
changed. A list a restored sender stopped before this step is paused as "answer
unusable": "Resume" reads it once and pauses it under the right word. Going back is
refused while a list is paused under that word: confirm it first.

Revision ID: ig_0036_pause_source_restored
Revises: ig_0035_source_compared
Create Date: 2026-12-29
"""

from __future__ import annotations

from alembic import op

revision = "ig_0036_pause_source_restored"
down_revision = "ig_0035_source_compared"
branch_labels = None
depends_on = None

_SCHEMA = "mod_intg"
_TABLE = "tenant_polling_checkpoints"
_CHECK = "ck_tenant_checkpoints_paused"
_BEFORE = (
    "handler_unavailable",
    "contract_violated",
    "refused",
    "access_refused",
    "secrets_unavailable",
    "cursor_invalid",
    "answer_unusable",
)
_AFTER = (*_BEFORE, "source_restored")


def _allow(codes: tuple[str, ...]) -> None:
    listed = ", ".join(f"'{code}'" for code in codes)
    op.drop_constraint(_CHECK, _TABLE, schema=_SCHEMA)
    op.create_check_constraint(
        _CHECK,
        _TABLE,
        "(paused_as IS NULL AND paused_code IS NULL AND paused_at IS NULL) OR "
        "(paused_as IS NOT NULL AND paused_as IN ('stop', 'ask_person') "
        f"AND paused_code IS NOT NULL AND paused_code IN ({listed}) "
        "AND paused_at IS NOT NULL)",
        schema=_SCHEMA,
    )


def upgrade() -> None:
    _allow(_AFTER)


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            ALTER TABLE mod_intg.tenant_polling_checkpoints
                NO FORCE ROW LEVEL SECURITY;
            IF EXISTS (
                SELECT 1 FROM mod_intg.tenant_polling_checkpoints
                WHERE paused_code = 'source_restored'
            ) THEN
                RAISE EXCEPTION
                    'ig_0036 downgrade refuses while a restored sender waits';
            END IF;
            ALTER TABLE mod_intg.tenant_polling_checkpoints
                FORCE ROW LEVEL SECURITY;
        END $$;
        """
    )
    _allow(_BEFORE)
