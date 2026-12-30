"""A priority the requester asked for is told apart from one staff chose.

Revision ID: tk_0021_requester_priority
Revises: tk_0020_customer_text
"""

from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "tk_0021_requester_priority"
down_revision = "tk_0020_customer_text"
branch_labels = None
depends_on = None

_NAME = "ck_tickets_priority_source"


def _allow(values: str) -> None:
    op.drop_constraint(_NAME, "tickets", schema="mod_tkt", type_="check")
    op.create_check_constraint(
        _NAME, "tickets", f"priority_source IN ({values})", schema="mod_tkt"
    )


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("ticketing"):
        return
    _allow("'chosen', 'category', 'default', 'requester'")


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("ticketing"):
        return
    op.execute(
        """
        DO $guard$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM mod_tkt.tickets WHERE priority_source = 'requester'
            ) THEN
                RAISE EXCEPTION 'refusing to downgrade: requested priorities exist'
                    USING ERRCODE = 'feature_not_supported';
            END IF;
        END
        $guard$;
        """
    )
    _allow("'chosen', 'category', 'default'")
