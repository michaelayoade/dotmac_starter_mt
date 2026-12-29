"""Customers gained, lost and returned, with why they left as it was said.

Revision ID: su_0009_movements
Revises: su_0008_discounts_paid_days

Tenant plane only.
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.planes import ModulePlane, selected_module_planes
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "su_0009_movements"
down_revision = "su_0008_discounts_paid_days"
branch_labels = None
#: The area points at the kernel's places; customers is asked for by su_0007.
_TENANT_REQUIRES = ("places.v1",)
depends_on = resolve_depends_on((), module="subscriptions", tenant=_TENANT_REQUIRES)

_SCHEMA = "mod_subscriptions"
_TABLE = "subscription_movements"


def _moment(name: str) -> sa.Column[object]:
    return sa.Column(
        name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


def _to(column: str, target: str, ondelete: str | None) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{target}.tenant_id", f"{target}.id"],
        ondelete=ondelete,
        name=f"fk_{_TABLE}_{column}",
    )


def _tenant_plane() -> bool:
    return ModulePlane.TENANT in selected_module_planes("subscriptions")


def upgrade() -> None:
    if not _tenant_plane():
        return
    require_prerequisites(op.get_bind(), _TENANT_REQUIRES)
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        _moment("created_at"),
        _moment("updated_at"),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("happened", sa.String(8), nullable=False),
        sa.Column("handed_over", sa.Boolean(), nullable=False),
        sa.Column("happened_on", sa.Date(), nullable=False),
        sa.Column("counted_on", sa.Date(), nullable=False),
        sa.Column("month", sa.String(7), nullable=False),
        sa.Column("lapsed", sa.Boolean(), nullable=False),
        sa.Column("reason", sa.String(200), nullable=False),
        sa.Column("plan_id", sa.Uuid()),
        sa.Column("area_id", sa.Uuid()),
        sa.Column("days_stayed", sa.Integer()),
        sa.Column("months_stayed", sa.Integer()),
        sa.Column("history_from", sa.Date(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{_TABLE}_tenant",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_TABLE}_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id", "customer_id", "number", name=f"uq_{_TABLE}_number"
        ),
        _to("customer_id", "mod_customers.customer_accounts", "CASCADE"),
        _to("plan_id", f"{_SCHEMA}.offers", None),
        _to("area_id", "public.places", "RESTRICT"),
        schema=_SCHEMA,
    )
    op.create_index(
        f"ix_{_TABLE}_customer",
        _TABLE,
        ["tenant_id", "customer_id"],
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{_TABLE}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same});"
    )
    # rows are only added: no change and no removal by the app
    op.execute(f"GRANT SELECT, INSERT ON {where} TO app_user;")


def downgrade() -> None:
    if not _tenant_plane():
        return
    op.drop_table(_TABLE, schema=_SCHEMA)
