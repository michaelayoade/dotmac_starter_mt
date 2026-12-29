"""Supplier approvals with their proofs, supplier contracts, and the contract
an order is placed under.

Revision ID: pc_0012_supplier_contracts
Revises: pc_0011_evaluation_rounds
"""

from __future__ import annotations

from alembic import op

revision = "pc_0012_supplier_contracts"
down_revision = "pc_0011_evaluation_rounds"
branch_labels = None
depends_on = None

_SCHEMA = "mod_procurement"


def _common(table: str) -> str:
    return f"""id UUID NOT NULL,
        tenant_id UUID NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT fk_{table}_tenant FOREIGN KEY (tenant_id)
            REFERENCES public.tenants (id) ON DELETE CASCADE,
        CONSTRAINT uq_{table}_tenant_id_id UNIQUE (tenant_id, id)"""


def _party(table: str) -> str:
    return f"""CONSTRAINT fk_{table}_supplier FOREIGN KEY (tenant_id, supplier)
            REFERENCES public.parties (tenant_id, id) ON DELETE RESTRICT"""


def _guard(table: str, *indexed: str) -> None:
    name = f"{_SCHEMA}.{table}"
    for column in indexed:
        op.execute(f"CREATE INDEX ix_{table}_{column} ON {name} (tenant_id, {column})")
    op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {table}_tenant_isolation ON {name} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {name} TO app_user;")


def _guard_orders(contract: bool) -> None:
    """The guard on sent orders as pc_0002 left it, a change order's way through
    included, with or without the contract."""
    held = "OR NEW.contract_id IS DISTINCT FROM OLD.contract_id" if contract else ""
    op.execute(f"""
        CREATE OR REPLACE FUNCTION mod_procurement.protect_purchase_order_snapshot()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP <> 'DELETE' AND current_setting(
             'dotmac.purchase_order_change', true) = NEW.id::text
             AND EXISTS (
               SELECT 1 FROM mod_procurement.purchase_order_changes c
               WHERE c.tenant_id = NEW.tenant_id AND c.purchase_order = NEW.id
                 AND c.status IN ('waiting', 'approved')
             )
          THEN
            RETURN NEW;
          END IF;
          IF TG_OP = 'DELETE' THEN
            IF OLD.status <> 'draft' THEN
              RAISE EXCEPTION 'submitted purchase order is immutable';
            END IF;
            RETURN OLD;
          END IF;
          IF OLD.status <> 'draft' AND (
             NEW.id IS DISTINCT FROM OLD.id OR
             NEW.tenant_id IS DISTINCT FROM OLD.tenant_id OR
             NEW.order_number IS DISTINCT FROM OLD.order_number OR
             NEW.supplier_ref IS DISTINCT FROM OLD.supplier_ref OR
             NEW.ordered_on IS DISTINCT FROM OLD.ordered_on OR
             NEW.expected_delivery_date IS DISTINCT FROM OLD.expected_delivery_date OR
             NEW.currency_code IS DISTINCT FROM OLD.currency_code OR
             NEW.subtotal IS DISTINCT FROM OLD.subtotal OR
             NEW.tax_amount IS DISTINCT FROM OLD.tax_amount OR
             NEW.total_amount IS DISTINCT FROM OLD.total_amount OR
             NEW.source_requisition_id IS DISTINCT FROM OLD.source_requisition_id OR
             NEW.source_evaluation_id IS DISTINCT FROM OLD.source_evaluation_id OR
             NEW.created_by_ref IS DISTINCT FROM OLD.created_by_ref OR
             NEW.ship_to_ref IS DISTINCT FROM OLD.ship_to_ref OR
             NEW.terms IS DISTINCT FROM OLD.terms {held} OR
             NEW.content_sha256 IS DISTINCT FROM OLD.content_sha256 OR
             NEW.submitted_at IS DISTINCT FROM OLD.submitted_at OR
             NEW.created_at IS DISTINCT FROM OLD.created_at
          ) THEN
            RAISE EXCEPTION 'submitted purchase order is immutable';
          END IF;
          RETURN NEW;
        END;
        $$;
    """)


def upgrade() -> None:
    table = "supplier_approvals"
    op.execute(f"""CREATE TABLE {_SCHEMA}.{table} (
        number VARCHAR(40) NOT NULL,
        supplier UUID NOT NULL,
        valid_from DATE NOT NULL,
        valid_to DATE NOT NULL,
        note VARCHAR(500),
        status VARCHAR(9) DEFAULT 'asked' NOT NULL,
        {_common(table)},
        CONSTRAINT ck_supplier_approvals_status CHECK (status IN ('asked',
            'approved', 'refused', 'withdrawn')),
        CONSTRAINT uq_supplier_approvals_number UNIQUE (tenant_id, number),
        CONSTRAINT ck_supplier_approvals_days CHECK (valid_to >= valid_from),
        {_party(table)}
    )""")
    _guard(table, "supplier")

    table = "supplier_approval_proofs"
    op.execute(f"""CREATE TABLE {_SCHEMA}.{table} (
        supplier_approval UUID NOT NULL,
        line INTEGER NOT NULL,
        proof VARCHAR(80) NOT NULL,
        valid_until DATE NOT NULL,
        certificate VARCHAR(120),
        {_common(table)},
        CONSTRAINT uq_{table}_line UNIQUE (tenant_id, supplier_approval, line),
        CONSTRAINT fk_{table}_supplier_approval
            FOREIGN KEY (tenant_id, supplier_approval)
            REFERENCES {_SCHEMA}.supplier_approvals (tenant_id, id)
            ON DELETE RESTRICT
    )""")
    _guard(table, "supplier_approval")

    table = "supplier_approval_categories"
    op.execute(f"""CREATE TABLE {_SCHEMA}.{table} (
        supplier_approval UUID NOT NULL,
        line INTEGER NOT NULL,
        category_id UUID,
        category VARCHAR(160),
        {_common(table)},
        CONSTRAINT uq_{table}_line UNIQUE (tenant_id, supplier_approval, line),
        CONSTRAINT fk_{table}_supplier_approval
            FOREIGN KEY (tenant_id, supplier_approval)
            REFERENCES {_SCHEMA}.supplier_approvals (tenant_id, id)
            ON DELETE RESTRICT
    )""")
    _guard(table, "supplier_approval")

    table = "supplier_contracts"
    op.execute(f"""CREATE TABLE {_SCHEMA}.{table} (
        number VARCHAR(40) NOT NULL,
        supplier UUID NOT NULL,
        title VARCHAR(200) NOT NULL,
        starts_on DATE NOT NULL,
        ends_on DATE NOT NULL,
        value NUMERIC(20, 6),
        value_currency VARCHAR(3),
        payment_terms VARCHAR(500),
        quote_request UUID,
        note VARCHAR(500),
        status VARCHAR(9) DEFAULT 'draft' NOT NULL,
        {_common(table)},
        CONSTRAINT uq_supplier_contracts_number UNIQUE (tenant_id, number),
        CONSTRAINT ck_supplier_contracts_status CHECK (status IN ('draft',
            'active', 'completed', 'ended')),
        CONSTRAINT ck_supplier_contracts_days CHECK (ends_on >= starts_on),
        CONSTRAINT ck_supplier_contracts_value
            CHECK (value IS NULL OR value_currency IS NOT NULL),
        CONSTRAINT ck_supplier_contracts_value_currency
            CHECK (value_currency ~ '^[A-Z]{{3}}$'),
        {_party(table)},
        CONSTRAINT fk_{table}_quote_request FOREIGN KEY (tenant_id, quote_request)
            REFERENCES {_SCHEMA}.sourcing_events (tenant_id, id)
            ON DELETE RESTRICT
    )""")
    _guard(table, "supplier", "quote_request")

    op.execute(f"ALTER TABLE {_SCHEMA}.purchase_orders ADD COLUMN contract_id UUID;")
    op.execute(f"""ALTER TABLE {_SCHEMA}.purchase_orders
        ADD CONSTRAINT fk_purchase_orders_contract
        FOREIGN KEY (tenant_id, contract_id)
        REFERENCES {_SCHEMA}.supplier_contracts (tenant_id, id)
        ON DELETE RESTRICT;""")
    op.execute(
        "CREATE INDEX ix_purchase_orders_contract_id "
        f"ON {_SCHEMA}.purchase_orders (tenant_id, contract_id)"
    )
    _guard_orders(True)


def downgrade() -> None:
    _guard_orders(False)
    op.execute(f"ALTER TABLE {_SCHEMA}.purchase_orders DROP COLUMN contract_id;")
    for table in (
        "supplier_contracts",
        "supplier_approval_categories",
        "supplier_approval_proofs",
        "supplier_approvals",
    ):
        op.execute(f"DROP TABLE {_SCHEMA}.{table};")
