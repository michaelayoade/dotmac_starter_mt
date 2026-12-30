"""Two keys name the company they belong to.

A key is checked without row security. ``auth_push_addresses`` named a sign-in
by its id alone, so one company's row could stand on another's sign-in; it now
names both, and ``auth_sessions`` gets the unique that needs. The ended grants
were unique by the grant's id alone, so one company's line could stop another
from ending a grant; now within the company.

Nothing is copied, filled in or taken away. A row that already names another
company's sign-in stops this step: the program never made one.

Revision ID: 0082_keys_name_the_company
Revises: 0081_platform_first_link
"""

from __future__ import annotations

from alembic import op

revision = "0082_keys_name_the_company"
down_revision = "0081_platform_first_link"
branch_labels = None
depends_on = None

_SESSION = "uq_auth_sessions_tenant_id_id"
_ADDRESS = "fk_auth_push_addresses_tenant_session"
#: The name PostgreSQL gave the key of 0071.
_ADDRESS_BEFORE = "auth_push_addresses_session_id_fkey"
_ENDED = "uq_party_role_grant_history_grant"


def upgrade() -> None:
    op.create_unique_constraint(
        _SESSION, "auth_sessions", ["tenant_id", "id"], schema="public"
    )
    op.drop_constraint(
        _ADDRESS_BEFORE, "auth_push_addresses", type_="foreignkey", schema="public"
    )
    op.create_foreign_key(
        _ADDRESS,
        "auth_push_addresses",
        "auth_sessions",
        ["tenant_id", "session_id"],
        ["tenant_id", "id"],
        ondelete="CASCADE",
        source_schema="public",
        referent_schema="public",
    )
    op.drop_constraint(
        _ENDED, "party_role_grant_history", type_="unique", schema="public"
    )
    op.create_unique_constraint(
        _ENDED, "party_role_grant_history", ["tenant_id", "grant_id"], schema="public"
    )


def downgrade() -> None:
    op.drop_constraint(
        _ENDED, "party_role_grant_history", type_="unique", schema="public"
    )
    op.create_unique_constraint(
        _ENDED, "party_role_grant_history", ["grant_id"], schema="public"
    )
    op.drop_constraint(
        _ADDRESS, "auth_push_addresses", type_="foreignkey", schema="public"
    )
    op.create_foreign_key(
        _ADDRESS_BEFORE,
        "auth_push_addresses",
        "auth_sessions",
        ["session_id"],
        ["id"],
        ondelete="CASCADE",
        source_schema="public",
        referent_schema="public",
    )
    op.drop_constraint(_SESSION, "auth_sessions", type_="unique", schema="public")
