"""Hand-outs the person answers; a vehicle's tracker and when it was last read.

Revision ID: as_0010_handouts
Revises: as_0009_incidents_bookings
"""

from __future__ import annotations

from alembic import op

revision = "as_0010_handouts"
down_revision = "as_0009_incidents_bookings"
branch_labels = None
depends_on = None

_TABLE = "mod_assets.asset_handouts"


def upgrade() -> None:
    op.execute(f"""CREATE TABLE {_TABLE} (
        id UUID NOT NULL,
        tenant_id UUID NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        holder_id UUID NOT NULL,
        asset_id UUID NOT NULL,
        assignment_id UUID NOT NULL,
        asset_name VARCHAR(200) NOT NULL,
        asset_code VARCHAR(80) NOT NULL,
        given_on DATE NOT NULL,
        note VARCHAR(500),
        status VARCHAR(12) DEFAULT 'waiting' NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT fk_asset_handouts_tenant FOREIGN KEY (tenant_id)
            REFERENCES public.tenants (id) ON DELETE CASCADE,
        CONSTRAINT uq_asset_handouts_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT fk_asset_handouts_holder_id FOREIGN KEY (tenant_id, holder_id)
            REFERENCES public.parties (tenant_id, id) ON DELETE RESTRICT,
        CONSTRAINT fk_asset_handouts_asset_id FOREIGN KEY (tenant_id, asset_id)
            REFERENCES mod_assets.assets (tenant_id, id) ON DELETE CASCADE,
        CONSTRAINT ck_asset_handouts_status CHECK (status IN ('waiting',
            'received', 'not_received'))
    )""")
    for column in ("holder_id", "asset_id"):
        op.execute(
            f"CREATE INDEX ix_asset_handouts_{column} ON {_TABLE} (tenant_id, {column})"
        )
    op.execute(f"ALTER TABLE {_TABLE} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY asset_handouts_tenant_isolation ON {_TABLE} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_TABLE} TO app_user;")

    op.execute(
        "ALTER TABLE mod_assets.vehicles ADD COLUMN tracker_ref VARCHAR(160), "
        "ADD COLUMN positions_read_at TIMESTAMP WITH TIME ZONE, "
        "ADD COLUMN positions_note VARCHAR(120)"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE mod_assets.vehicles DROP COLUMN tracker_ref, "
        "DROP COLUMN positions_read_at, DROP COLUMN positions_note"
    )
    op.execute(f"DROP TABLE {_TABLE};")
