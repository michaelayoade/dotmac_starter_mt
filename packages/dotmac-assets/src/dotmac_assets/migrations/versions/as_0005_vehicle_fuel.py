"""Fuel filled into a vehicle.

Revision ID: as_0005_vehicle_fuel
Revises: as_0004_disposal_reason
"""

from __future__ import annotations

from alembic import op

revision = "as_0005_vehicle_fuel"
down_revision = "as_0004_disposal_reason"
branch_labels = None
depends_on = None

_TABLE = "mod_assets.vehicle_fuel"


def upgrade() -> None:
    op.execute(f"""CREATE TABLE {_TABLE} (
        vehicle_id UUID NOT NULL,
        filled_on DATE NOT NULL,
        litres NUMERIC(20, 6) NOT NULL,
        odometer_km INTEGER,
        station VARCHAR(200),
        id UUID NOT NULL,
        tenant_id UUID NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT fk_vehicle_fuel_tenant FOREIGN KEY (tenant_id)
            REFERENCES public.tenants (id) ON DELETE CASCADE,
        CONSTRAINT uq_vehicle_fuel_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT ck_vehicle_fuel_litres CHECK (litres >= 0),
        CONSTRAINT ck_vehicle_fuel_odometer_km CHECK (odometer_km >= 0),
        CONSTRAINT fk_vehicle_fuel_vehicle_id FOREIGN KEY (tenant_id, vehicle_id)
            REFERENCES mod_assets.vehicles (tenant_id, id) ON DELETE RESTRICT
    )""")
    op.execute(
        f"CREATE INDEX ix_vehicle_fuel_vehicle_id ON {_TABLE} (tenant_id, vehicle_id)"
    )
    op.execute(f"ALTER TABLE {_TABLE} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {_TABLE} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY vehicle_fuel_tenant_isolation ON {_TABLE} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {_TABLE} TO app_user;")


def downgrade() -> None:
    op.execute(f"DROP TABLE {_TABLE};")
