"""py_0005_payslips_loans_rates: payslips, parts, loans, dated rates, agreed
pay and salary accounts.

One person has one standing payslip for any day: the database refuses a second
one, whatever road writes it. Loan repayments are added and never changed.
Nothing released is altered.

Revision ID: py_0005_payslips_loans
Revises: py_0004_liability_adjustments
"""

from __future__ import annotations

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import require_prerequisites
from dotmac_kernel.prerequisites import resolve_depends_on

from alembic import op

revision = "py_0005_payslips_loans"
down_revision = "py_0004_liability_adjustments"
branch_labels = None

REQUIRES = (
    "tenant_scope_catalog.v1",
    "module_database_roles.v1",
    "app_key_guard.v1",
)
depends_on = resolve_depends_on(REQUIRES)

_ONE_PER_DAY = """
CREATE FUNCTION mod_payroll.one_payslip_per_day() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(
        hashtextextended('payslip:' || NEW.tenant_id || ':' || NEW.employee_ref, 0));
    IF EXISTS (
        SELECT 1 FROM mod_payroll.payslips s
        JOIN mod_payroll.payroll_calculations c
          ON c.tenant_id = s.tenant_id AND c.id = s.calculation_id
        JOIN mod_payroll.payroll_runs r
          ON r.tenant_id = c.tenant_id AND r.id = c.run_id
        WHERE s.tenant_id = NEW.tenant_id AND s.employee_ref = NEW.employee_ref
          AND s.reversed_at IS NULL AND r.status <> 'cancelled'
          AND s.period_start <= NEW.period_end AND s.period_end >= NEW.period_start
    ) THEN
        RAISE EXCEPTION USING ERRCODE = '23P01',
            MESSAGE = 'there is already a payslip for days of this period';
    END IF;
    RETURN NEW;
END $$
"""


def upgrade() -> None:
    require_prerequisites(op.get_bind(), REQUIRES)
    op.add_column(
        "payroll_runs",
        sa.Column("left_out", sa.JSON(), nullable=True),
        schema="mod_payroll",
    )
    op.create_table(
        "pay_rates",
        sa.Column("code", sa.String(length=40), nullable=False),
        sa.Column("from_day", sa.Date(), nullable=False),
        sa.Column(
            "method",
            sa.Enum("percent", "bands", name="method", native_enum=False),
            nullable=False,
        ),
        sa.Column("percent", sa.Numeric(precision=20, scale=6), nullable=True),
        sa.Column("base_codes", sa.String(length=400), nullable=True),
        sa.Column("less_codes", sa.String(length=400), nullable=True),
        sa.Column("periods_a_year", sa.Integer(), nullable=False),
        sa.Column(
            "takes_reliefs", sa.Boolean(), server_default=sa.false(), nullable=False
        ),
        sa.Column("is_tax", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "method IN ('percent', 'bands')", name="ck_pay_rates_method"
        ),
        sa.CheckConstraint("percent >= 0", name="ck_pay_rates_percent"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_pay_rates_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "code", "from_day", name="uq_pay_rates_from"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_pay_rates_tenant_id_id"),
        schema="mod_payroll",
    )
    op.create_table(
        "pay_rate_bands",
        sa.Column("rate_code", sa.String(length=40), nullable=False),
        sa.Column("from_day", sa.Date(), nullable=False),
        sa.Column("up_to", sa.Numeric(precision=20, scale=6), nullable=True),
        sa.Column("percent", sa.Numeric(precision=20, scale=6), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("percent >= 0", name="ck_pay_rate_bands_percent"),
        sa.CheckConstraint("up_to >= 0", name="ck_pay_rate_bands_up_to"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_pay_rate_bands_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_pay_rate_bands_tenant_id_id"),
        schema="mod_payroll",
    )
    op.create_table(
        "pay_reliefs",
        sa.Column("rate_code", sa.String(length=40), nullable=False),
        sa.Column("from_day", sa.Date(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column(
            "method",
            sa.Enum(
                "fixed", "percent", "higher", "lower", name="relief", native_enum=False
            ),
            nullable=False,
        ),
        sa.Column("amount", sa.Numeric(precision=20, scale=6), nullable=True),
        sa.Column("percent", sa.Numeric(precision=20, scale=6), nullable=True),
        sa.Column("base_codes", sa.String(length=400), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("amount >= 0", name="ck_pay_reliefs_amount"),
        sa.CheckConstraint("percent >= 0", name="ck_pay_reliefs_percent"),
        sa.CheckConstraint(
            "method IN ('fixed', 'percent', 'higher', 'lower')",
            name="ck_pay_reliefs_method",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_pay_reliefs_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_pay_reliefs_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id", "rate_code", "from_day", "name", name="uq_pay_reliefs_name"
        ),
        schema="mod_payroll",
    )
    op.create_table(
        "component_sources",
        sa.Column("component_code", sa.String(length=80), nullable=False),
        sa.Column(
            "source",
            sa.Enum("rate", "loans", "unused_leave", name="source", native_enum=False),
            nullable=False,
        ),
        sa.Column("rate_code", sa.String(length=40), nullable=True),
        sa.Column("ended_on", sa.Date(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "source IN ('rate', 'loans', 'unused_leave')",
            name="ck_component_sources_source",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_component_sources_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id", "component_code", name="uq_component_sources_code"
        ),
        sa.UniqueConstraint(
            "tenant_id", "id", name="uq_component_sources_tenant_id_id"
        ),
        schema="mod_payroll",
    )
    op.create_table(
        "agreed_amounts",
        sa.Column("employee_ref", sa.String(length=80), nullable=False),
        sa.Column("component_code", sa.String(length=80), nullable=False),
        sa.Column("amount", sa.Numeric(precision=20, scale=6), nullable=False),
        sa.Column("from_day", sa.Date(), nullable=False),
        sa.Column("contract_reference", sa.String(length=80), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("amount >= 0", name="ck_agreed_amounts_amount"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_agreed_amounts_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id",
            "employee_ref",
            "component_code",
            "from_day",
            name="uq_agreed_amounts_from",
        ),
        sa.UniqueConstraint("tenant_id", "id", name="uq_agreed_amounts_tenant_id_id"),
        schema="mod_payroll",
    )
    op.create_table(
        "pay_accounts",
        sa.Column("employee_ref", sa.String(length=80), nullable=False),
        sa.Column("account_name", sa.String(length=160), nullable=False),
        sa.Column("bank_code", sa.String(length=20), nullable=False),
        sa.Column("number_secret_sealed", sa.Text(), nullable=True),
        sa.Column("number_changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("number_changed_by", sa.Uuid(), nullable=True),
        sa.Column("number_approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("number_approved_by", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["public.tenants.id"],
            name="fk_pay_accounts_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "employee_ref", name="uq_pay_accounts_person"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_pay_accounts_tenant_id_id"),
        schema="mod_payroll",
    )
    op.create_table(
        "payslips",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column(
            "status", sa.String(length=12), server_default="made", nullable=False
        ),
        sa.Column("calculation_id", sa.Uuid(), nullable=False),
        sa.Column("employee_ref", sa.String(length=240), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("days_note", sa.Text(), nullable=False),
        sa.Column("final_day", sa.Date(), nullable=True),
        sa.Column("leave_days", sa.Numeric(20, 6), nullable=True),
        sa.Column("corrects_id", sa.Uuid(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("reversed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reversed_by", sa.Uuid(), nullable=True),
        sa.Column("reversal_reason", sa.Text(), nullable=True),
        sa.Column("released", sa.String(length=3), server_default="no", nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "calculation_id"],
            [
                "mod_payroll.payroll_calculations.tenant_id",
                "mod_payroll.payroll_calculations.id",
            ],
            name="fk_payslips_calculation_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            ["mod_payroll.payroll_runs.tenant_id", "mod_payroll.payroll_runs.id"],
            name="fk_payslips_run_id",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("status IN ('made','reversed')", name="ck_payslips_status"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "corrects_id"],
            ["mod_payroll.payslips.tenant_id", "mod_payroll.payslips.id"],
            name="fk_payslips_corrects_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "calculation_id", name="uq_payslips_calc"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_payslips_tenant_id_id"),
        schema="mod_payroll",
    )
    op.create_index(
        "ix_payslips_person",
        "payslips",
        ["tenant_id", "employee_ref", "period_start"],
        unique=False,
        schema="mod_payroll",
    )
    op.create_table(
        "pay_parts",
        sa.Column("liability_id", sa.Uuid(), nullable=False),
        sa.Column("amount", sa.Numeric(precision=20, scale=6), nullable=False),
        sa.Column("settlement_id", sa.Uuid(), nullable=True),
        sa.Column("made_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.CheckConstraint("amount > 0", name="ck_pay_parts_amount"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "liability_id"],
            [
                "mod_payroll.payroll_liabilities.tenant_id",
                "mod_payroll.payroll_liabilities.id",
            ],
            name="fk_pay_parts_liability_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_pay_parts_tenant_id_id"),
        schema="mod_payroll",
    )
    op.create_table(
        "loans",
        sa.Column("employee_ref", sa.String(length=240), nullable=False),
        sa.Column("purpose", sa.String(length=200), nullable=False),
        sa.Column("currency_code", sa.String(length=3), nullable=False),
        sa.Column("principal", sa.Numeric(precision=20, scale=6), nullable=False),
        sa.Column("interest", sa.String(length=12), nullable=False),
        sa.Column("yearly_percent", sa.Numeric(precision=20, scale=6), nullable=False),
        sa.Column("months", sa.Integer(), nullable=False),
        sa.Column(
            "written_off",
            sa.Numeric(precision=20, scale=6),
            server_default="0",
            nullable=False,
        ),
        sa.Column("written_off_on", sa.Date(), nullable=True),
        sa.Column("written_off_by", sa.Uuid(), nullable=True),
        sa.Column("written_off_reason", sa.String(length=400), nullable=True),
        sa.Column("over_payslip_id", sa.Uuid(), nullable=True),
        sa.Column("over_gross", sa.Numeric(precision=20, scale=6), nullable=True),
        sa.Column("corrected_payslip_id", sa.Uuid(), nullable=True),
        sa.Column("first_day", sa.Date(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("made_by", sa.Uuid(), nullable=False),
        sa.Column("approved_by", sa.Uuid(), nullable=True),
        sa.Column("paid_out_on", sa.Date(), nullable=True),
        sa.Column("paid_out_reference", sa.String(length=200), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.CheckConstraint("principal > 0 AND months > 0", name="ck_loans_terms"),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "over_payslip_id"],
            ["mod_payroll.payslips.tenant_id", "mod_payroll.payslips.id"],
            name="fk_loans_over_payslip_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "corrected_payslip_id"],
            ["mod_payroll.payslips.tenant_id", "mod_payroll.payslips.id"],
            name="fk_loans_corrected_payslip_id",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_loans_tenant_id_id"),
        schema="mod_payroll",
    )
    op.create_table(
        "loan_dues",
        sa.Column("loan_id", sa.Uuid(), nullable=False),
        sa.Column("payslip_id", sa.Uuid(), nullable=False),
        sa.Column("principal", sa.Numeric(precision=20, scale=6), nullable=False),
        sa.Column("interest", sa.Numeric(precision=20, scale=6), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "loan_id"],
            ["mod_payroll.loans.tenant_id", "mod_payroll.loans.id"],
            name="fk_loan_dues_loan_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "payslip_id"],
            ["mod_payroll.payslips.tenant_id", "mod_payroll.payslips.id"],
            name="fk_loan_dues_payslip_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_loan_dues_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "payslip_id", "loan_id", name="uq_loan_dues"),
        schema="mod_payroll",
    )
    op.create_table(
        "loan_repayments",
        sa.Column("loan_id", sa.Uuid(), nullable=False),
        sa.Column("payslip_id", sa.Uuid(), nullable=True),
        sa.Column("reverses_id", sa.Uuid(), nullable=True),
        sa.Column("principal", sa.Numeric(precision=20, scale=6), nullable=False),
        sa.Column("interest", sa.Numeric(precision=20, scale=6), nullable=False),
        sa.Column("reference", sa.String(length=200), nullable=False),
        sa.Column("recorded_by", sa.Uuid(), nullable=False),
        sa.Column("recorded_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "loan_id"],
            ["mod_payroll.loans.tenant_id", "mod_payroll.loans.id"],
            name="fk_loan_repayments_loan_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "payslip_id"],
            ["mod_payroll.payslips.tenant_id", "mod_payroll.payslips.id"],
            name="fk_loan_repayments_payslip_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "reverses_id"],
            ["mod_payroll.loan_repayments.tenant_id", "mod_payroll.loan_repayments.id"],
            name="fk_loan_repayments_reverses_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["public.tenants.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_loan_repayments_tenant_id_id"),
        sa.UniqueConstraint(
            "tenant_id", "reverses_id", name="uq_loan_repayments_reverses"
        ),
        schema="mod_payroll",
    )
    op.execute("ALTER TABLE mod_payroll.pay_rates ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_payroll.pay_rates FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY pay_rates_tenant_isolation ON mod_payroll.pay_rates USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_payroll.pay_rates TO app_user"
    )
    op.execute("ALTER TABLE mod_payroll.pay_rate_bands ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_payroll.pay_rate_bands FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY pay_rate_bands_tenant_isolation ON mod_payroll.pay_rate_bands USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_payroll.pay_rate_bands TO app_user"
    )
    op.execute("ALTER TABLE mod_payroll.pay_reliefs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_payroll.pay_reliefs FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY pay_reliefs_tenant_isolation ON mod_payroll.pay_reliefs USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_payroll.pay_reliefs TO app_user"
    )
    op.execute("ALTER TABLE mod_payroll.component_sources ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_payroll.component_sources FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY component_sources_tenant_isolation ON mod_payroll.component_sources USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_payroll.component_sources TO app_user"
    )
    op.execute("ALTER TABLE mod_payroll.agreed_amounts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_payroll.agreed_amounts FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY agreed_amounts_tenant_isolation ON mod_payroll.agreed_amounts USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_payroll.agreed_amounts TO app_user"
    )
    op.execute("ALTER TABLE mod_payroll.pay_accounts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_payroll.pay_accounts FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY pay_accounts_tenant_isolation ON mod_payroll.pay_accounts USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON mod_payroll.pay_accounts TO app_user"
    )
    op.execute(
        "CREATE TRIGGER app_key_guard_number_secret_sealed BEFORE INSERT OR UPDATE ON mod_payroll.pay_accounts FOR EACH ROW EXECUTE FUNCTION public.app_key_guard('number_secret_sealed')"
    )
    op.execute("ALTER TABLE mod_payroll.payslips ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_payroll.payslips FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY payslips_tenant_isolation ON mod_payroll.payslips USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON mod_payroll.payslips TO app_user")
    op.execute("ALTER TABLE mod_payroll.pay_parts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_payroll.pay_parts FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY pay_parts_tenant_isolation ON mod_payroll.pay_parts USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON mod_payroll.pay_parts TO app_user")
    op.execute("ALTER TABLE mod_payroll.loans ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_payroll.loans FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY loans_tenant_isolation ON mod_payroll.loans USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON mod_payroll.loans TO app_user")
    op.execute("ALTER TABLE mod_payroll.loan_dues ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_payroll.loan_dues FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY loan_dues_tenant_isolation ON mod_payroll.loan_dues USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute("GRANT SELECT, INSERT ON mod_payroll.loan_dues TO app_user")
    op.execute("ALTER TABLE mod_payroll.loan_repayments ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mod_payroll.loan_repayments FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY loan_repayments_tenant_isolation ON mod_payroll.loan_repayments USING (tenant_id = public.app_current_tenant_id()) WITH CHECK (tenant_id = public.app_current_tenant_id())"
    )
    op.execute("GRANT SELECT, INSERT ON mod_payroll.loan_repayments TO app_user")
    op.execute(_ONE_PER_DAY)
    op.execute(
        "CREATE TRIGGER payslips_one_per_day BEFORE INSERT ON mod_payroll.payslips "
        "FOR EACH ROW EXECUTE FUNCTION mod_payroll.one_payslip_per_day()"
    )


def downgrade() -> None:
    op.drop_column("payroll_runs", "left_out", schema="mod_payroll")
    op.drop_table("loan_repayments", schema="mod_payroll")
    op.drop_table("loan_dues", schema="mod_payroll")
    op.drop_table("loans", schema="mod_payroll")
    op.drop_table("pay_parts", schema="mod_payroll")
    op.drop_table("payslips", schema="mod_payroll")
    op.drop_table("pay_accounts", schema="mod_payroll")
    op.drop_table("agreed_amounts", schema="mod_payroll")
    op.drop_table("component_sources", schema="mod_payroll")
    op.drop_table("pay_reliefs", schema="mod_payroll")
    op.drop_table("pay_rate_bands", schema="mod_payroll")
    op.drop_table("pay_rates", schema="mod_payroll")
    op.execute("DROP FUNCTION mod_payroll.one_payslip_per_day()")
