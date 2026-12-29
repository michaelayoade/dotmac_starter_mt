"""A settings change may name a person the kernel has no `parties` row for.

`domain_setting_history.changed_by_party_id` loses its foreign key to
`parties`. With an app's own sign-in (`ProductAssemblySpec.person_source`) the
person has no `parties` row, and the key refused every settings save. The column
and its values stay; `audit_events.actor_party_id` has no such key either.

Downgrade restores the key, and fails if history names people with no party.

Revision ID: 0039_role_rights
Revises: 0038_outbox_relay_process
Create Date: 2026-12-22
"""

from __future__ import annotations

from alembic import op

revision = "0039_role_rights"
down_revision = "0038_outbox_relay_process"
branch_labels = None
depends_on = None

_HISTORY_FK = "domain_setting_history_changed_by_party_id_fkey"


def upgrade() -> None:
    op.drop_constraint(_HISTORY_FK, "domain_setting_history", type_="foreignkey")


def downgrade() -> None:
    op.create_foreign_key(
        _HISTORY_FK,
        "domain_setting_history",
        "parties",
        ["changed_by_party_id"],
        ["id"],
        ondelete="SET NULL",
    )
