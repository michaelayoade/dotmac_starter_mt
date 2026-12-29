"""Vehicle incidents and vehicle bookings.

Revision ID: as_0009_incidents_bookings
Revises: as_0008_booked_cost
"""

from __future__ import annotations

from alembic import op

revision = "as_0009_incidents_bookings"
down_revision = "as_0008_booked_cost"
branch_labels = None
depends_on = None


def _row(table: str) -> str:
    return f"""id UUID NOT NULL,
        tenant_id UUID NOT NULL,
        created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
        vehicle_id UUID NOT NULL,
        PRIMARY KEY (id),
        CONSTRAINT fk_{table}_tenant FOREIGN KEY (tenant_id)
            REFERENCES public.tenants (id) ON DELETE CASCADE,
        CONSTRAINT uq_{table}_tenant_id_id UNIQUE (tenant_id, id),
        CONSTRAINT fk_{table}_vehicle_id FOREIGN KEY (tenant_id, vehicle_id)
            REFERENCES mod_assets.vehicles (tenant_id, id) ON DELETE RESTRICT"""


def _person(table: str, column: str) -> str:
    return f"""CONSTRAINT fk_{table}_{column} FOREIGN KEY (tenant_id, {column})
            REFERENCES public.parties (tenant_id, id) ON DELETE RESTRICT"""


def _protect(table: str, people: tuple[str, ...]) -> None:
    where = f"mod_assets.{table}"
    for column in ("vehicle_id", *people):
        op.execute(f"CREATE INDEX ix_{table}_{column} ON {where} (tenant_id, {column})")
    op.execute(f"ALTER TABLE {where} ENABLE ROW LEVEL SECURITY;")
    op.execute(f"ALTER TABLE {where} FORCE ROW LEVEL SECURITY;")
    op.execute(
        f"CREATE POLICY {table}_tenant_isolation ON {where} "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {where} TO app_user;")


def upgrade() -> None:
    table = "vehicle_incidents"
    op.execute(f"""CREATE TABLE mod_assets.{table} (
        {_row(table)},
        what VARCHAR(17) NOT NULL,
        severity VARCHAR(10) NOT NULL,
        happened_on DATE NOT NULL,
        place VARCHAR(300),
        description TEXT NOT NULL,
        reported_by_id UUID NOT NULL,
        driver_id UUID,
        status VARCHAR(15) DEFAULT 'reported' NOT NULL,
        police_report_number VARCHAR(50),
        police_report_on DATE,
        third_party BOOLEAN DEFAULT false NOT NULL,
        third_party_details TEXT,
        claim_number VARCHAR(50),
        claimed_on DATE,
        claim_state VARCHAR(8),
        currency_code VARCHAR(3),
        estimated_repair NUMERIC(20, 6),
        actual_repair NUMERIC(20, 6),
        other_costs NUMERIC(20, 6),
        payout NUMERIC(20, 6),
        resolved_on DATE,
        resolution TEXT,
        notes TEXT,
        CONSTRAINT ck_{table}_what CHECK (what IN ('accident', 'theft',
            'vandalism', 'breakdown', 'traffic_violation', 'other')),
        CONSTRAINT ck_{table}_severity CHECK (severity IN ('minor', 'moderate',
            'major', 'total_loss')),
        CONSTRAINT ck_{table}_status CHECK (status IN ('reported',
            'investigating', 'insurance_filed', 'resolved', 'closed')),
        CONSTRAINT ck_{table}_claim_state CHECK (claim_state IN ('pending',
            'approved', 'rejected', 'settled')),
        CONSTRAINT ck_{table}_currency_code CHECK (currency_code ~ '^[A-Z]{{3}}$'),
        CONSTRAINT ck_{table}_priced CHECK (currency_code IS NOT NULL OR
            (estimated_repair IS NULL AND actual_repair IS NULL
            AND other_costs IS NULL AND payout IS NULL)),
        {_person(table, "reported_by_id")},
        {_person(table, "driver_id")}
    )""")
    _protect(table, ("reported_by_id", "driver_id"))

    table = "vehicle_bookings"
    op.execute(f"""CREATE TABLE mod_assets.{table} (
        {_row(table)},
        person_id UUID NOT NULL,
        starts_at TIMESTAMP WITH TIME ZONE NOT NULL,
        ends_at TIMESTAMP WITH TIME ZONE NOT NULL,
        purpose VARCHAR(500) NOT NULL,
        destination VARCHAR(300),
        expected_km INTEGER,
        status VARCHAR(9) DEFAULT 'pending' NOT NULL,
        start_km INTEGER,
        end_km INTEGER,
        taken_at TIMESTAMP WITH TIME ZONE,
        returned_at TIMESTAMP WITH TIME ZONE,
        return_note TEXT,
        CONSTRAINT ck_{table}_status CHECK (status IN ('pending', 'approved',
            'rejected', 'out', 'returned', 'cancelled', 'no_show')),
        CONSTRAINT ck_{table}_order CHECK (ends_at > starts_at),
        CONSTRAINT ck_{table}_expected_km CHECK (expected_km >= 0),
        CONSTRAINT ck_{table}_start_km CHECK (start_km >= 0),
        CONSTRAINT ck_{table}_end_km CHECK (end_km >= 0),
        {_person(table, "person_id")}
    )""")
    _protect(table, ("person_id",))


def downgrade() -> None:
    op.execute("DROP TABLE mod_assets.vehicle_bookings;")
    op.execute("DROP TABLE mod_assets.vehicle_incidents;")
