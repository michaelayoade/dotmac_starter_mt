"""Customer contracts, their services and versions, on the tenant plane only.

Revision ID: cg_0004_customer_contracts
Revises: cg_0003_signed_agreements
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.planes import ModulePlane, selected_module_planes

from alembic import op

revision = "cg_0004_customer_contracts"
down_revision = "cg_0003_signed_agreements"
branch_labels = None
depends_on = None

_SCHEMA = "mod_agreements"


def _moment(name: str) -> sa.Column[object]:
    return sa.Column(
        name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


def _table(table: str, *columns: sa.schema.SchemaItem, of_contract: bool) -> None:
    held: list[sa.schema.SchemaItem] = [
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id"),
    ]
    if of_contract:
        held.append(
            sa.ForeignKeyConstraint(
                ["tenant_id", "contract_id"],
                [
                    f"{_SCHEMA}.customer_contracts.tenant_id",
                    f"{_SCHEMA}.customer_contracts.id",
                ],
                ondelete="CASCADE",
                name=f"fk_{table}_contract",
            )
        )
    op.create_table(
        table,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        *columns,
        _moment("created_at"),
        _moment("updated_at"),
        *held,
        schema=_SCHEMA,
    )
    where = f"{_SCHEMA}.{table}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same})"
    )
    op.execute(f"REVOKE ALL ON TABLE {where} FROM platform_api")
    op.execute(f"GRANT SELECT, INSERT ON {where} TO app_user")


def _text(
    name: str, length: int | None = None, *, null: bool = False
) -> sa.Column[str]:
    kind = sa.Text() if length is None else sa.String(length)
    return sa.Column(name, kind, nullable=null)


def upgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("commercial_agreements"):
        return
    _table(
        "customer_contracts",
        _text("number", 40),
        sa.Column("customer_id", sa.Uuid()),
        _text("title", 200),
        sa.Column("starts_on", sa.Date(), nullable=False),
        sa.Column("ends_on", sa.Date()),
        sa.Column("renews_months", sa.Integer(), nullable=False),
        sa.Column("notice_days", sa.Integer(), nullable=False),
        _text("status", 16),
        sa.Column("notice_on", sa.Date()),
        _text("notice_by", 16, null=True),
        _text("notice_ref", 300, null=True),
        sa.Column("last_day", sa.Date()),
        sa.Column("reminded_for", sa.Date()),
        sa.Column("told_for", sa.Date()),
        of_contract=False,
    )
    op.execute(f"GRANT UPDATE ON {_SCHEMA}.customer_contracts TO app_user")
    op.create_index(
        "uq_customer_contracts_number",
        "customer_contracts",
        ["tenant_id", "number"],
        unique=True,
        schema=_SCHEMA,
    )
    _table(
        "contract_services",
        sa.Column("contract_id", sa.Uuid(), nullable=False),
        sa.Column("subscription_id", sa.Uuid()),
        _text("description", 300),
        sa.Column("removed_on", sa.Date()),
        of_contract=True,
    )
    op.execute(
        f"GRANT UPDATE (removed_on, updated_at) ON {_SCHEMA}.contract_services "
        "TO app_user"
    )
    _table(
        "contract_versions",
        sa.Column("contract_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        _text("wording"),
        _text("body"),
        sa.Column("ends_on", sa.Date()),
        sa.Column("renews_months", sa.Integer(), nullable=False),
        sa.Column("notice_days", sa.Integer(), nullable=False),
        sa.Column("signed_at", sa.DateTime(timezone=True)),
        _text("signed_name", 200, null=True),
        of_contract=True,
    )
    op.create_index(
        "uq_contract_versions_number",
        "contract_versions",
        ["tenant_id", "contract_id", "version"],
        unique=True,
        schema=_SCHEMA,
    )
    # the text never changes; only the signature is written later
    op.execute(
        f"GRANT UPDATE (signed_at, signed_name, updated_at) ON "
        f"{_SCHEMA}.contract_versions TO app_user"
    )


def downgrade() -> None:
    if ModulePlane.TENANT not in selected_module_planes("commercial_agreements"):
        return
    for table in ("contract_versions", "contract_services", "customer_contracts"):
        op.drop_table(table, schema=_SCHEMA)
