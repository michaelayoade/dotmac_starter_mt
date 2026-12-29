"""A binding can end (kept as history); reseller requests.

Revision ID: rm_0002_requests_and_ending
Revises: rm_0001_reseller_management
"""

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "rm_0002_requests_and_ending"
down_revision = "rm_0001_reseller_management"
branch_labels = None
_NEEDS = ("customer_catalog.v1",)
depends_on = resolve_depends_on(_NEEDS)

_SCHEMA = "mod_reseller"
_BINDINGS = (
    ("reseller_member_bindings", "member_ref"),
    ("reseller_customer_account_bindings", "customer_account_ref"),
)


def upgrade() -> None:
    require_prerequisites(op.get_bind(), _NEEDS)
    op.add_column(
        "reseller_customer_account_bindings",
        sa.Column("customer_id", sa.Uuid(), nullable=True),
        schema=_SCHEMA,
    )
    # The migration role bypasses row security. A reference that names no
    # customer stays without a link.
    op.execute(
        """
        UPDATE mod_reseller.reseller_customer_account_bindings b
           SET customer_id = c.id
          FROM mod_customers.customer_accounts c
         WHERE c.tenant_id = b.tenant_id
           AND c.id::text = lower(b.customer_account_ref);
        """
    )
    op.create_foreign_key(
        "fk_reseller_customer_account_bindings_customer",
        "reseller_customer_account_bindings",
        "customer_accounts",
        ["tenant_id", "customer_id"],
        ["tenant_id", "id"],
        source_schema=_SCHEMA,
        referent_schema="mod_customers",
        ondelete="RESTRICT",
    )
    for table, column in _BINDINGS:
        op.add_column(
            table,
            sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
            schema=_SCHEMA,
        )
        op.add_column(
            table,
            sa.Column("end_evidence_ref", sa.String(255), nullable=True),
            schema=_SCHEMA,
        )
        op.drop_constraint(f"uq_{table}_tenant_ref", table, schema=_SCHEMA)
        op.create_index(
            f"uq_{table}_tenant_ref",
            table,
            ["tenant_id", column],
            unique=True,
            schema=_SCHEMA,
            postgresql_where=sa.text("ended_at IS NULL"),
        )
    op.create_table(
        "reseller_requests",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.String(40), nullable=False),
        sa.Column("account_id", sa.Uuid(), nullable=False),
        sa.Column("sent_by_ref", sa.String(255), nullable=False),
        sa.Column("customer_account_ref", sa.String(255), nullable=True),
        sa.Column("customer_number", sa.String(40), nullable=True),
        sa.Column("contact_name", sa.String(200), nullable=True),
        sa.Column("contact_phone", sa.String(60), nullable=True),
        sa.Column("contact_email", sa.String(320), nullable=True),
        sa.Column("address", sa.String(500), nullable=True),
        sa.Column("latitude", sa.Numeric(9, 6), nullable=True),
        sa.Column("longitude", sa.Numeric(9, 6), nullable=True),
        sa.Column("reseller_note", sa.Text(), nullable=True),
        sa.Column("staff_note", sa.Text(), nullable=True),
        sa.Column("status", sa.String(24), nullable=False, server_default="new"),
        sa.Column("coverage", sa.String(24), nullable=False, server_default="unknown"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            [
                "mod_reseller.reseller_accounts.tenant_id",
                "mod_reseller.reseller_accounts.id",
            ],
            ondelete="RESTRICT",
            name="fk_reseller_requests_account",
        ),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_reseller_requests_tenant_id_id"
        ),
        sa.UniqueConstraint("tenant_id", "number", name="uq_reseller_requests_number"),
        sa.CheckConstraint(
            "status IN ('new', 'reviewing', 'scheduled', 'completed', 'rejected')",
            name="ck_reseller_requests_status",
        ),
        sa.CheckConstraint(
            "coverage IN ('yes', 'no', 'unknown')",
            name="ck_reseller_requests_coverage",
        ),
        schema=_SCHEMA,
    )
    op.execute("ALTER TABLE mod_reseller.reseller_requests ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_reseller.reseller_requests FORCE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY reseller_requests_tenant_isolation "
        "ON mod_reseller.reseller_requests "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON mod_reseller.reseller_requests TO app_user;"
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_reseller_customer_account_bindings_customer",
        "reseller_customer_account_bindings",
        schema=_SCHEMA,
    )
    op.drop_column("reseller_customer_account_bindings", "customer_id", schema=_SCHEMA)
    op.drop_table("reseller_requests", schema=_SCHEMA)
    for table, column in _BINDINGS:
        op.drop_index(f"uq_{table}_tenant_ref", table_name=table, schema=_SCHEMA)
        # fails, and should, once a reference has been bound a second time
        op.create_unique_constraint(
            f"uq_{table}_tenant_ref", table, ["tenant_id", column], schema=_SCHEMA
        )
        op.drop_column(table, "end_evidence_ref", schema=_SCHEMA)
        op.drop_column(table, "ended_at", schema=_SCHEMA)
