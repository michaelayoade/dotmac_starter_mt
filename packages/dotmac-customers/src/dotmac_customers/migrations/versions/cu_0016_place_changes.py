"""Changes of a customer's place that wait for a person.

Revision ID: cu_0016_place_changes
Revises: cu_0019_payer_named
"""

import sqlalchemy as sa

from alembic import op

revision = "cu_0016_place_changes"
down_revision = "cu_0019_payer_named"
branch_labels = None
depends_on = None

_SCHEMA = "mod_customers"
_TABLE = "customer_place_changes"


def _moment(name: str) -> sa.Column[object]:
    return sa.Column(
        name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )


def _text(name: str, size: int) -> sa.Column[object]:
    return sa.Column(name, sa.String(size), nullable=True)


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        _moment("created_at"),
        _moment("updated_at"),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("address_id", sa.Uuid(), nullable=False),
        sa.Column("reference", sa.String(80), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        _text("street", 200),
        _text("house_number", 40),
        _text("label", 80),
        _text("directions", 400),
        _text("postcode", 20),
        _text("note", 400),
        sa.Column("status", sa.String(24), nullable=False, server_default="proposed"),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        _text("refused_why", 500),
        sa.Column("area_id", sa.Uuid(), nullable=True),
        sa.Column("latitude", sa.Numeric(9, 6), nullable=True),
        sa.Column("longitude", sa.Numeric(9, 6), nullable=True),
        sa.Column("unpin", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("holder_party_id", sa.Uuid(), nullable=True),
        sa.Column("visit_id", sa.Uuid(), nullable=True),
        sa.Column("proposed_by", sa.Uuid(), nullable=True),
        sa.Column("decided_by", sa.Uuid(), nullable=True),
        sa.CheckConstraint(
            "(latitude IS NULL) = (longitude IS NULL) AND "
            "(latitude IS NULL OR latitude BETWEEN -90 AND 90) AND "
            "(longitude IS NULL OR longitude BETWEEN -180 AND 180)",
            name=f"ck_{_TABLE}_pin",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            ondelete="CASCADE",
            name=f"fk_{_TABLE}_tenant",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            [
                f"{_SCHEMA}.customer_accounts.tenant_id",
                f"{_SCHEMA}.customer_accounts.id",
            ],
            ondelete="RESTRICT",
            name=f"fk_{_TABLE}_account_id",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "address_id"],
            [
                f"{_SCHEMA}.customer_addresses.tenant_id",
                f"{_SCHEMA}.customer_addresses.id",
            ],
            ondelete="RESTRICT",
            name=f"fk_{_TABLE}_address_id",
        ),
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{_TABLE}_tenant_id_id"),
        schema=_SCHEMA,
    )
    for name, column in (("account", "account_id"), ("visit", "visit_id")):
        op.create_index(
            f"ix_{_TABLE}_{name}", _TABLE, ["tenant_id", column], schema=_SCHEMA
        )
    where = f"{_SCHEMA}.{_TABLE}"
    same = "tenant_id = public.app_current_tenant_id()"
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {_TABLE}_tenant_isolation ON {where} "
        f"USING ({same}) WITH CHECK ({same});"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON {where} TO app_user;")


def downgrade() -> None:
    op.drop_table(_TABLE, schema=_SCHEMA)
