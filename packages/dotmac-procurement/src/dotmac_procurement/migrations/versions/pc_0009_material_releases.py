"""Material a vendor asks for.

Revision ID: pc_0009_material_releases
Revises: pc_0008_low_stock
"""

from __future__ import annotations

from alembic import op

revision = "pc_0009_material_releases"
down_revision = "pc_0008_low_stock"
branch_labels = None
depends_on = None

_TABLE = "mod_procurement.material_releases"


def upgrade() -> None:
    op.execute(f"""CREATE TABLE {_TABLE} (
        order_id UUID NOT NULL,
        supplier_party_id UUID NOT NULL,
        asked_by_id UUID NOT NULL,
        project_name VARCHAR(200),
        what TEXT NOT NULL,
        released TEXT,
        status VARCHAR(8) DEFAULT 'asked' NOT NULL,
        id UUID NOT NULL,
        tenant_id UUID NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT fk_material_releases_tenant FOREIGN KEY (tenant_id)
            REFERENCES public.tenants (id) ON DELETE CASCADE,
        CONSTRAINT uq_material_releases_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT ck_material_releases_status CHECK (status IN ('asked',
            'released', 'refused')),
        CONSTRAINT fk_material_releases_order_id FOREIGN KEY (tenant_id, order_id)
            REFERENCES mod_procurement.purchase_orders (tenant_id, id)
            ON DELETE RESTRICT,
        CONSTRAINT fk_material_releases_supplier_party_id
            FOREIGN KEY (tenant_id, supplier_party_id)
            REFERENCES public.parties (tenant_id, id) ON DELETE RESTRICT,
        CONSTRAINT fk_material_releases_asked_by_id
            FOREIGN KEY (tenant_id, asked_by_id)
            REFERENCES public.parties (tenant_id, id) ON DELETE RESTRICT
    )""")
    for column in ("order_id", "supplier_party_id", "asked_by_id"):
        op.execute(
            f"CREATE INDEX ix_material_releases_{column} "
            f"ON {_TABLE} (tenant_id, {column})"
        )
    op.execute(f"ALTER TABLE {_TABLE} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY material_releases_tenant_isolation ON {_TABLE} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_TABLE} TO app_user;")


def downgrade() -> None:
    op.execute(f"DROP TABLE {_TABLE};")
