"""The class a complaint is filed under, and which sorts of tickets count.

ADDS ONLY. `ticket_complaint_classes`: the company's own list. A ticket may name
one; a category may say its tickets need one. Nothing is filled.

Revision ID: tk_0023_complaint_classes
Revises: tk_0022_unanswered_since
Create Date: 2026-12-27
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "tk_0023_complaint_classes"
down_revision = "tk_0022_unanswered_since"
branch_labels = None
depends_on = None

_SCHEMA = "mod_tkt"


def _moment(name: str) -> sa.Column:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("ticketing"):
        return
    require_prerequisites(op.get_bind(), ("tenant_scope_catalog.v1",))
    op.create_table(
        "ticket_complaint_classes",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        _moment("created_at"),
        _moment("updated_at"),
        sa.Column("code", sa.String(40), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("group_code", sa.String(40), nullable=False, server_default=""),
        sa.Column("group_name", sa.String(200), nullable=False, server_default=""),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name="fk_ticket_complaint_classes_tenant",
        ),
        sa.UniqueConstraint(
            "tenant_id", "code", name="uq_ticket_complaint_classes_code"
        ),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_ticket_complaint_classes_tenant_id_id"
        ),
        schema=_SCHEMA,
    )
    op.execute("ALTER TABLE mod_tkt.ticket_complaint_classes ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_tkt.ticket_complaint_classes FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY ticket_complaint_classes_tenant_isolation
            ON mod_tkt.ticket_complaint_classes
            USING (tenant_id = public.app_current_tenant_id())
            WITH CHECK (tenant_id = public.app_current_tenant_id());
        """
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON mod_tkt.ticket_complaint_classes TO app_user"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE "
        "ON mod_tkt.ticket_complaint_classes TO platform_api"
    )
    op.add_column(
        "tickets",
        sa.Column("complaint_class_id", sa.Uuid(), nullable=True),
        schema=_SCHEMA,
    )
    op.create_foreign_key(
        "fk_tickets_complaint_class",
        "tickets",
        "ticket_complaint_classes",
        ["tenant_id", "complaint_class_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema=_SCHEMA,
    )
    op.add_column(
        "ticket_categories",
        sa.Column(
            "counts_as_complaint",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        schema=_SCHEMA,
    )


def downgrade() -> None:
    op.execute(
        """
        DO $guard$
        BEGIN
        IF to_regclass('mod_tkt.ticket_complaint_classes') IS NOT NULL
           AND EXISTS (SELECT 1 FROM mod_tkt.ticket_complaint_classes) THEN
            RAISE EXCEPTION 'refusing to downgrade: complaint classes exist'
                USING ERRCODE = 'feature_not_supported';
        END IF;
        END
        $guard$;
        """
    )
    op.drop_column("ticket_categories", "counts_as_complaint", schema=_SCHEMA)
    op.drop_constraint("fk_tickets_complaint_class", "tickets", schema=_SCHEMA)
    op.drop_column("tickets", "complaint_class_id", schema=_SCHEMA)
    op.drop_table("ticket_complaint_classes", schema=_SCHEMA)
