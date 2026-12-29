"""A request says whose service it is, what it costs and where it stands, and
there is one open one per service.

Older rows keep their data with the new columns empty. The downgrade refuses
while a request made with a price exists.

Revision ID: sch_0002_requests_price
Revises: sch_0001_service_changes
Create Date: 2026-12-26
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "sch_0002_requests_price"
down_revision = "sch_0001_service_changes"
branch_labels = None
REQUIRES = ("customer_catalog.v1",)
depends_on = resolve_depends_on(REQUIRES)

_SCHEMA = "mod_servicechanges"
_TABLE = "service_change_requests"
_COLUMNS = (
    ("customer_id", sa.Uuid()),
    ("service_id", sa.Uuid()),
    ("label", sa.String(160)),
    ("service_said", sa.String(160)),
    ("price_said", sa.String(255)),
    ("stands", sa.String(255)),
    ("visit_done_at", sa.DateTime(timezone=True)),
    ("old_device", sa.String(16)),
    ("move_fee_tax", sa.String(40)),
    ("move_fee_includes_tax", sa.Boolean()),
    ("target_address_id", sa.Uuid()),
    ("proposed_address", sa.String(200)),
    ("old_device_ref", sa.String(200)),
    ("old_vlan", sa.Integer()),
    ("new_site", sa.Uuid()),
    ("move_fee", sa.Numeric(18, 2)),
    ("move_fee_currency", sa.String(3)),
)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    for name, kind in _COLUMNS:
        op.add_column(_TABLE, sa.Column(name, kind, nullable=True), schema=_SCHEMA)
    op.create_foreign_key(
        "fk_service_change_requests_address",
        _TABLE,
        "customer_addresses",
        ["tenant_id", "target_address_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema="mod_customers",
    )
    op.create_foreign_key(
        "fk_service_change_requests_customer",
        _TABLE,
        "customer_accounts",
        ["tenant_id", "customer_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema="mod_customers",
    )
    op.create_index(
        "uq_service_change_requests_open",
        _TABLE,
        ["tenant_id", "service_id", "change_type"],
        unique=True,
        schema=_SCHEMA,
        postgresql_where=sa.text("status IN ('PENDING', 'APPROVED')"),
    )


def downgrade() -> None:
    bind = op.get_bind()
    bind.execute(sa.text("SET LOCAL row_security = off"))
    used = bind.execute(
        sa.text(
            "SELECT count(*) FROM mod_servicechanges.service_change_requests "
            "WHERE service_id IS NOT NULL"
        )
    ).scalar_one()
    if used:
        raise RuntimeError(f"{used} request(s) would lose what was agreed")
    op.drop_index("uq_service_change_requests_open", _TABLE, schema=_SCHEMA)
    op.drop_constraint("fk_service_change_requests_address", _TABLE, schema=_SCHEMA)
    op.drop_constraint("fk_service_change_requests_customer", _TABLE, schema=_SCHEMA)
    for name, _kind in reversed(_COLUMNS):
        op.drop_column(_TABLE, name, schema=_SCHEMA)
