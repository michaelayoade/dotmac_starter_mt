"""Assets keep their money and history; vehicles; the monthly write-off.

Revision ID: as_0002_books_vehicles
Revises: as_0001_assets
Create Date: 2026-12-26

Drafted from the definitions, offline; not run against a database.
"""

from __future__ import annotations

from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "as_0002_books_vehicles"
down_revision = "as_0001_assets"
branch_labels = None
REQUIRES = (
    "tenant_scope_catalog.v1",
    "module_database_roles.v1",
    "tenant_audit_log.v1",
    "tenant_settings.v1",
    "idempotency_ledger.v1",
)
#: Only the need the others come before: named twice, Alembic takes a head away
#: that isn't there (D-2606, scripts/step_heads.py). All are asked for below.
depends_on = resolve_depends_on(
    ("tenant_scope_catalog.v1", "module_database_roles.v1", "tenant_audit_log.v1")
)

_STATES = (
    "'registered', 'in_service', 'in_store', 'faulty', 'under_repair', "
    "'fully_written_off', 'out_of_service', 'retired', 'disposed'"
)
_OLD_STATES = "'registered', 'in_service', 'out_of_service', 'retired', 'disposed'"
_DISPOSAL = "'requested', 'approved', 'completed', 'cancelled', 'booked', 'reversed'"
_OLD_DISPOSAL = "'requested', 'approved', 'completed', 'cancelled'"


def _check(table: str, name: str, column: str, values: str) -> None:
    op.execute(f"ALTER TABLE mod_assets.{table} DROP CONSTRAINT {name};")
    op.execute(
        f"ALTER TABLE mod_assets.{table} ADD CONSTRAINT {name} "
        f"CHECK ({column} IN ({values}));"
    )


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    _check("assets", "ck_assets_state", "state", _STATES)
    _check("asset_disposals", "ck_asset_disposals_status", "status", _DISPOSAL)
    op.execute(
        "ALTER TABLE mod_assets.assets "
        "ADD COLUMN category_id UUID, "
        "ADD COLUMN custodian_id UUID, "
        "ADD COLUMN bought_ref VARCHAR(240);"
    )
    # Who holds each asset now, from the hand-outs already there. The forced row
    # policy also binds the owner, who has no tenant here: it is lifted for this
    # one statement, in the same transaction, or nothing would be filled.
    op.execute("ALTER TABLE mod_assets.assets NO FORCE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_assets.asset_assignments NO FORCE ROW LEVEL SECURITY;")
    op.execute(
        "UPDATE mod_assets.assets AS a SET custodian_id = h.custodian_id "
        "FROM mod_assets.asset_assignments AS h "
        "WHERE h.tenant_id = a.tenant_id AND h.asset_id = a.id "
        "AND h.status = 'active';"
    )
    op.execute("ALTER TABLE mod_assets.assets FORCE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_assets.asset_assignments FORCE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE UNIQUE INDEX uq_assets_bought_ref ON mod_assets.assets "
        "(tenant_id, bought_ref) WHERE bought_ref IS NOT NULL;"
    )
    op.execute(
        "ALTER TABLE mod_assets.asset_disposals "
        "ADD COLUMN proceeds NUMERIC(20, 6) NOT NULL DEFAULT 0, "
        "ADD COLUMN selling_costs NUMERIC(20, 6) NOT NULL DEFAULT 0, "
        "ADD COLUMN money_account_id UUID, "
        "ADD COLUMN invoice_ref VARCHAR(240), "
        "ADD COLUMN value_at_disposal NUMERIC(20, 6), "
        "ADD COLUMN gain_or_loss NUMERIC(20, 6), "
        "ADD COLUMN prior_state VARCHAR(24);"
    )

    op.execute(
        """
CREATE TABLE mod_assets.asset_categories (
    code VARCHAR(40) NOT NULL,
    name VARCHAR(200) NOT NULL,
    method VARCHAR(17) DEFAULT 'straight_line' NOT NULL,
    months INTEGER NOT NULL,
    residual_percent NUMERIC(9, 4) NOT NULL,
    active BOOLEAN DEFAULT true NOT NULL,
    asset_account_id UUID,
    written_off_account_id UUID,
    expense_account_id UUID,
    gain_loss_account_id UUID,
    id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_asset_categories_code UNIQUE (tenant_id, code),
    CONSTRAINT fk_asset_categories_tenant FOREIGN KEY(tenant_id) REFERENCES public.tenants (id) ON DELETE CASCADE,
    CONSTRAINT uq_asset_categories_tenant_id_id UNIQUE (tenant_id, id),
    CONSTRAINT ck_asset_categories_method CHECK (method IN ('straight_line', 'declining_balance', 'double_declining')),
    CONSTRAINT ck_asset_categories_months CHECK (months >= 1),
    CONSTRAINT ck_asset_categories_residual_percent CHECK (residual_percent >= 0 AND residual_percent <= 100)
)
        """
    )

    op.execute(
        """
CREATE TABLE mod_assets.asset_books (
    id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    asset_id UUID NOT NULL,
    status VARCHAR(24) NOT NULL,
    currency_code VARCHAR(3) NOT NULL,
    method VARCHAR(32) NOT NULL,
    months INTEGER NOT NULL,
    months_taken INTEGER NOT NULL,
    cost NUMERIC(20, 6) NOT NULL,
    residual_value NUMERIC(20, 6) NOT NULL,
    written_off NUMERIC(20, 6) NOT NULL,
    start_on DATE,
    written_through DATE,
    asset_account_id UUID,
    written_off_account_id UUID,
    expense_account_id UUID,
    gain_loss_account_id UUID,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_asset_books_tenant_id_id UNIQUE (tenant_id, id),
    CONSTRAINT uq_asset_books_asset UNIQUE (tenant_id, asset_id),
    CONSTRAINT fk_asset_books_asset FOREIGN KEY(tenant_id, asset_id) REFERENCES mod_assets.assets (tenant_id, id) ON DELETE RESTRICT,
    CONSTRAINT ck_asset_books_values CHECK (cost >= 0 AND residual_value >= 0 AND written_off >= 0 AND written_off <= cost AND residual_value <= cost),
    CONSTRAINT ck_asset_books_months CHECK (months > 0 AND months_taken >= 0 AND months_taken <= months),
    CONSTRAINT ck_asset_books_status CHECK (status IN ('active', 'derecognized')),
    CONSTRAINT fk_asset_books_tenant FOREIGN KEY(tenant_id) REFERENCES public.tenants (id) ON DELETE CASCADE
)
        """
    )

    op.execute(
        """
CREATE TABLE mod_assets.write_off_runs (
    month DATE NOT NULL,
    currency_code VARCHAR(3) NOT NULL,
    total NUMERIC(20, 6) NOT NULL,
    status VARCHAR(9) DEFAULT 'draft' NOT NULL,
    created_by_id UUID NOT NULL,
    id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_write_off_runs_tenant FOREIGN KEY(tenant_id) REFERENCES public.tenants (id) ON DELETE CASCADE,
    CONSTRAINT uq_write_off_runs_tenant_id_id UNIQUE (tenant_id, id),
    CONSTRAINT ck_write_off_runs_currency_code CHECK (currency_code ~ '^[A-Z]{3}$'),
    CONSTRAINT ck_write_off_runs_total CHECK (total IS NULL OR currency_code IS NOT NULL),
    CONSTRAINT ck_write_off_runs_status CHECK (status IN ('draft', 'booked', 'cancelled', 'reversed'))
)
        """
    )
    op.execute(
        """
CREATE UNIQUE INDEX uq_write_off_runs_month ON mod_assets.write_off_runs (tenant_id, month, currency_code) WHERE status IN ('draft', 'booked')
        """
    )

    op.execute(
        """
CREATE TABLE mod_assets.write_off_lines (
    id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    run_id UUID NOT NULL,
    book_id UUID NOT NULL,
    amount NUMERIC(20, 6) NOT NULL,
    months INTEGER NOT NULL,
    months_taken_before INTEGER NOT NULL,
    through_before DATE,
    expense_account_id UUID NOT NULL,
    written_off_account_id UUID NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_write_off_lines_tenant_id_id UNIQUE (tenant_id, id),
    CONSTRAINT uq_write_off_lines_book UNIQUE (tenant_id, run_id, book_id),
    CONSTRAINT fk_write_off_lines_run FOREIGN KEY(tenant_id, run_id) REFERENCES mod_assets.write_off_runs (tenant_id, id) ON DELETE CASCADE,
    CONSTRAINT fk_write_off_lines_book FOREIGN KEY(tenant_id, book_id) REFERENCES mod_assets.asset_books (tenant_id, id) ON DELETE RESTRICT,
    CONSTRAINT fk_write_off_lines_tenant FOREIGN KEY(tenant_id) REFERENCES public.tenants (id) ON DELETE CASCADE
)
        """
    )

    op.execute(
        """
CREATE TABLE mod_assets.vehicles (
    driver_id UUID,
    CONSTRAINT fk_vehicles_driver FOREIGN KEY (tenant_id, driver_id)
        REFERENCES public.parties (tenant_id, id) ON DELETE RESTRICT,
    plate VARCHAR(40) NOT NULL,
    code VARCHAR(40) NOT NULL,
    make VARCHAR(120) NOT NULL,
    model VARCHAR(120) NOT NULL,
    year INTEGER NOT NULL,
    ownership VARCHAR(6) DEFAULT 'owned' NOT NULL,
    asset_id UUID,
    status VARCHAR(14) DEFAULT 'active' NOT NULL,
    odometer_km INTEGER NOT NULL,
    odometer_read_on DATE,
    id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_vehicles_plate UNIQUE (tenant_id, plate),
    CONSTRAINT uq_vehicles_code UNIQUE (tenant_id, code),
    CONSTRAINT ck_vehicles_owned_asset CHECK (ownership <> 'owned' OR asset_id IS NOT NULL),
    CONSTRAINT fk_vehicles_tenant FOREIGN KEY(tenant_id) REFERENCES public.tenants (id) ON DELETE CASCADE,
    CONSTRAINT uq_vehicles_tenant_id_id UNIQUE (tenant_id, id),
    CONSTRAINT ck_vehicles_year CHECK (year >= 1900),
    CONSTRAINT ck_vehicles_ownership CHECK (ownership IN ('owned', 'leased', 'hired')),
    CONSTRAINT ck_vehicles_status CHECK (status IN ('active', 'maintenance', 'out_of_service', 'disposed')),
    CONSTRAINT ck_vehicles_odometer_km CHECK (odometer_km >= 0),
    CONSTRAINT fk_vehicles_asset_id FOREIGN KEY(tenant_id, asset_id) REFERENCES mod_assets.assets (tenant_id, id) ON DELETE RESTRICT
)
        """
    )
    op.execute(
        """
CREATE INDEX ix_vehicles_asset_id ON mod_assets.vehicles (tenant_id, asset_id)
        """
    )

    op.execute(
        """
CREATE TABLE mod_assets.vehicle_papers (
    vehicle_id UUID NOT NULL,
    paper VARCHAR(80) NOT NULL,
    number VARCHAR(120) NOT NULL,
    issued_on DATE,
    valid_until DATE NOT NULL,
    id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_vehicle_papers_tenant FOREIGN KEY(tenant_id) REFERENCES public.tenants (id) ON DELETE CASCADE,
    CONSTRAINT uq_vehicle_papers_tenant_id_id UNIQUE (tenant_id, id),
    CONSTRAINT fk_vehicle_papers_vehicle_id FOREIGN KEY(tenant_id, vehicle_id) REFERENCES mod_assets.vehicles (tenant_id, id) ON DELETE RESTRICT
)
        """
    )
    op.execute(
        """
CREATE INDEX ix_vehicle_papers_vehicle_id ON mod_assets.vehicle_papers (tenant_id, vehicle_id)
        """
    )

    op.execute(
        """
CREATE TABLE mod_assets.vehicle_services (
    vehicle_id UUID NOT NULL,
    summary VARCHAR(200) NOT NULL,
    done_on DATE NOT NULL,
    odometer_km INTEGER,
    next_on DATE,
    next_at_km INTEGER,
    id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT fk_vehicle_services_tenant FOREIGN KEY(tenant_id) REFERENCES public.tenants (id) ON DELETE CASCADE,
    CONSTRAINT uq_vehicle_services_tenant_id_id UNIQUE (tenant_id, id),
    CONSTRAINT ck_vehicle_services_odometer_km CHECK (odometer_km >= 0),
    CONSTRAINT fk_vehicle_services_vehicle_id FOREIGN KEY(tenant_id, vehicle_id) REFERENCES mod_assets.vehicles (tenant_id, id) ON DELETE RESTRICT
)
        """
    )
    op.execute(
        """
CREATE INDEX ix_vehicle_services_vehicle_id ON mod_assets.vehicle_services (tenant_id, vehicle_id)
        """
    )

    op.execute("ALTER TABLE mod_assets.asset_categories ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_assets.asset_categories FORCE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY asset_categories_tenant_isolation ON mod_assets.asset_categories "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_assets.asset_categories TO app_user;"
    )

    op.execute("ALTER TABLE mod_assets.asset_books ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_assets.asset_books FORCE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY asset_books_tenant_isolation ON mod_assets.asset_books "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_assets.asset_books TO app_user;"
    )

    op.execute("ALTER TABLE mod_assets.write_off_runs ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_assets.write_off_runs FORCE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY write_off_runs_tenant_isolation ON mod_assets.write_off_runs "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_assets.write_off_runs TO app_user;"
    )

    op.execute("ALTER TABLE mod_assets.write_off_lines ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_assets.write_off_lines FORCE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY write_off_lines_tenant_isolation ON mod_assets.write_off_lines "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_assets.write_off_lines TO app_user;"
    )

    op.execute("ALTER TABLE mod_assets.vehicles ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_assets.vehicles FORCE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY vehicles_tenant_isolation ON mod_assets.vehicles "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_assets.vehicles TO app_user;"
    )

    op.execute("ALTER TABLE mod_assets.vehicle_papers ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_assets.vehicle_papers FORCE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY vehicle_papers_tenant_isolation ON mod_assets.vehicle_papers "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_assets.vehicle_papers TO app_user;"
    )

    op.execute("ALTER TABLE mod_assets.vehicle_services ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_assets.vehicle_services FORCE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY vehicle_services_tenant_isolation ON mod_assets.vehicle_services "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_assets.vehicle_services TO app_user;"
    )

    op.execute(
        """
CREATE TABLE mod_assets.asset_counts (
    number VARCHAR(40),
    title VARCHAR(200) NOT NULL,
    planned_on DATE NOT NULL,
    status VARCHAR(9) DEFAULT 'draft' NOT NULL,
    id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_asset_counts_number UNIQUE (tenant_id, number),
    CONSTRAINT fk_asset_counts_tenant FOREIGN KEY(tenant_id) REFERENCES public.tenants (id) ON DELETE CASCADE,
    CONSTRAINT uq_asset_counts_tenant_id_id UNIQUE (tenant_id, id),
    CONSTRAINT ck_asset_counts_status CHECK (status IN ('draft', 'counting', 'finished', 'corrected', 'cancelled'))
)
        """
    )

    op.execute(
        """
CREATE TABLE mod_assets.asset_count_lines (
    id UUID NOT NULL,
    tenant_id UUID NOT NULL,
    count_id UUID NOT NULL,
    asset_id UUID NOT NULL,
    expected_holder_id UUID,
    expected_location_id UUID,
    found VARCHAR(16) NOT NULL,
    note TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_asset_count_lines_tenant_id_id UNIQUE (tenant_id, id),
    CONSTRAINT uq_asset_count_lines_asset UNIQUE (tenant_id, count_id, asset_id),
    CONSTRAINT fk_asset_count_lines_count FOREIGN KEY(tenant_id, count_id) REFERENCES mod_assets.asset_counts (tenant_id, id) ON DELETE CASCADE,
    CONSTRAINT fk_asset_count_lines_asset FOREIGN KEY(tenant_id, asset_id) REFERENCES mod_assets.assets (tenant_id, id) ON DELETE RESTRICT,
    CONSTRAINT ck_asset_count_lines_found CHECK (found IN ('to_do', 'found', 'missing', 'different', 'solved')),
    CONSTRAINT fk_asset_count_lines_tenant FOREIGN KEY(tenant_id) REFERENCES public.tenants (id) ON DELETE CASCADE
)
        """
    )

    op.execute("ALTER TABLE mod_assets.asset_counts ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_assets.asset_counts FORCE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY asset_counts_tenant_isolation ON mod_assets.asset_counts "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_assets.asset_counts TO app_user;"
    )

    op.execute("ALTER TABLE mod_assets.asset_count_lines ENABLE ROW LEVEL SECURITY;")
    op.execute("ALTER TABLE mod_assets.asset_count_lines FORCE ROW LEVEL SECURITY;")
    op.execute(
        "CREATE POLICY asset_count_lines_tenant_isolation ON mod_assets.asset_count_lines "
        "USING (tenant_id = public.app_current_tenant_id()) "
        "WITH CHECK (tenant_id = public.app_current_tenant_id());"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_assets.asset_count_lines TO app_user;"
    )


def downgrade() -> None:
    """Refused by the database while a row holds a new status."""
    op.execute("DROP TABLE mod_assets.asset_count_lines;")
    op.execute("DROP TABLE mod_assets.asset_counts;")
    op.execute("DROP TABLE mod_assets.vehicle_services;")
    op.execute("DROP TABLE mod_assets.vehicle_papers;")
    op.execute("DROP TABLE mod_assets.vehicles;")
    op.execute("DROP TABLE mod_assets.write_off_lines;")
    op.execute("DROP TABLE mod_assets.write_off_runs;")
    op.execute("DROP TABLE mod_assets.asset_books;")
    op.execute("DROP TABLE mod_assets.asset_categories;")
    op.execute(
        "ALTER TABLE mod_assets.asset_disposals DROP COLUMN proceeds, "
        "DROP COLUMN selling_costs, DROP COLUMN money_account_id, "
        "DROP COLUMN invoice_ref, DROP COLUMN value_at_disposal, "
        "DROP COLUMN gain_or_loss, DROP COLUMN prior_state;"
    )
    op.execute("DROP INDEX mod_assets.uq_assets_bought_ref;")
    op.execute(
        "ALTER TABLE mod_assets.assets DROP COLUMN category_id, "
        "DROP COLUMN custodian_id, DROP COLUMN bought_ref;"
    )
    _check("asset_disposals", "ck_asset_disposals_status", "status", _OLD_DISPOSAL)
    _check("assets", "ck_assets_state", "state", _OLD_STATES)
