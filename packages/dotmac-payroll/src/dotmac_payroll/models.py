"""Tenant-scoped payroll configuration, calculations and liabilities."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from dotmac_kernel import table_words
from dotmac_kernel.doctype import reference
from dotmac_kernel.doctype import reference as no_link
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import holds, ignored, says
from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

SCHEMA = module_schema("payroll")
MONEY = Numeric(20, 6)
RATE = Numeric(12, 8)
SETTLEMENT_MODES = ("external", "internal_recovery")
SETTLEMENT_MODE_CHECK = "settlement_mode IN ('external','internal_recovery')"
CANCEL_PRESENT_CHECK = (
    "status <> 'cancelled' OR (cancelled_by_id IS NOT NULL "
    "AND cancelled_at IS NOT NULL AND cancel_reason IS NOT NULL)"
)
CANCEL_ABSENT_CHECK = (
    "status = 'cancelled' OR (cancelled_by_id IS NULL "
    "AND cancelled_at IS NULL AND cancel_reason IS NULL)"
)


class PayComponent(Base, TimestampMixin):
    __tablename__ = "pay_components"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_pay_components_tenant_id_id"),
        UniqueConstraint("tenant_id", "component_code", name="uq_pay_components_code"),
        CheckConstraint(
            "kind IN ('earning','deduction','employer_liability','information')",
            name="ck_pay_components_kind",
        ),
        CheckConstraint(
            "status IN ('active','retired')", name="ck_pay_components_status"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    component_code: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(240), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    expense_account_ref: Mapped[str | None] = mapped_column(String(240))
    liability_account_ref: Mapped[str | None] = mapped_column(String(240))
    liability_destination_ref: Mapped[str | None] = mapped_column(String(240))
    status: Mapped[str] = mapped_column(String(20), nullable=False)


class PayStructure(Base, TimestampMixin):
    __tablename__ = "pay_structures"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_pay_structures_tenant_id_id"),
        UniqueConstraint("tenant_id", "code", name="uq_pay_structures_code"),
        CheckConstraint(
            "minor_units BETWEEN 0 AND 6", name="ck_pay_structures_minor_units"
        ),
        CheckConstraint(
            "status IN ('active','retired')", name="ck_pay_structures_status"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(240), nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)


class PayStructureRevision(Base):
    __tablename__ = "pay_structure_revisions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_pay_structure_revisions_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "structure_id",
            "version",
            name="uq_pay_structure_revisions_version",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "structure_id"],
            [f"{SCHEMA}.pay_structures.tenant_id", f"{SCHEMA}.pay_structures.id"],
            ondelete="RESTRICT",
            name="fk_pay_structure_revisions_structure",
        ),
        CheckConstraint("version > 0", name="ck_pay_structure_revisions_version"),
        CheckConstraint(
            "effective_to IS NULL OR effective_to >= effective_from",
            name="ck_pay_structure_revisions_effective",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    structure_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    effective_to: Mapped[date | None] = mapped_column(Date)
    net_payable_account_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    published_by_id: Mapped[UUID] = reference(
        "Published by", why="who did it, kept as history"
    )
    published_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )

    rules: Mapped[list[PayStructureRule]] = relationship(
        back_populates="revision",
        cascade="all, delete-orphan",
        order_by="PayStructureRule.sequence",
    )


class PayStructureRule(Base):
    __tablename__ = "pay_structure_rules"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_pay_structure_rules_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "revision_id",
            "component_id",
            name="uq_pay_structure_rules_component",
        ),
        UniqueConstraint(
            "tenant_id",
            "revision_id",
            "sequence",
            name="uq_pay_structure_rules_sequence",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "revision_id"],
            [
                f"{SCHEMA}.pay_structure_revisions.tenant_id",
                f"{SCHEMA}.pay_structure_revisions.id",
            ],
            ondelete="CASCADE",
            name="fk_pay_structure_rules_revision",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "component_id"],
            [f"{SCHEMA}.pay_components.tenant_id", f"{SCHEMA}.pay_components.id"],
            ondelete="RESTRICT",
            name="fk_pay_structure_rules_component",
        ),
        CheckConstraint(
            "calculation_method IN ('input','fixed','percentage')",
            name="ck_pay_structure_rules_method",
        ),
        CheckConstraint(
            "rate IS NULL OR rate >= 0", name="ck_pay_structure_rules_rate"
        ),
        CheckConstraint(
            "fixed_amount IS NULL OR fixed_amount >= 0",
            name="ck_pay_structure_rules_fixed_amount",
        ),
        CheckConstraint(
            SETTLEMENT_MODE_CHECK, name="ck_pay_structure_rules_settlement_mode"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    revision_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    component_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    component_code: Mapped[str] = mapped_column(String(80), nullable=False)
    component_name: Mapped[str] = mapped_column(String(240), nullable=False)
    component_kind: Mapped[str] = mapped_column(String(30), nullable=False)
    expense_account_ref: Mapped[str | None] = mapped_column(String(240))
    liability_account_ref: Mapped[str | None] = mapped_column(String(240))
    liability_destination_ref: Mapped[str | None] = mapped_column(String(240))
    calculation_method: Mapped[str] = mapped_column(String(24), nullable=False)
    fixed_amount: Mapped[Decimal | None] = mapped_column(MONEY)
    rate: Mapped[Decimal | None] = mapped_column(RATE)
    prorates: Mapped[bool] = mapped_column(Boolean, nullable=False)
    settlement_mode: Mapped[str] = mapped_column(
        String(24), nullable=False, default="external", server_default="external"
    )

    revision: Mapped[PayStructureRevision] = relationship(back_populates="rules")
    bases: Mapped[list[PayRuleBasis]] = relationship(
        back_populates="rule", cascade="all, delete-orphan"
    )


class PayRuleBasis(Base):
    __tablename__ = "pay_rule_bases"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_pay_rule_bases_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "rule_id", "component_id", name="uq_pay_rule_bases_component"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "rule_id"],
            [
                f"{SCHEMA}.pay_structure_rules.tenant_id",
                f"{SCHEMA}.pay_structure_rules.id",
            ],
            ondelete="CASCADE",
            name="fk_pay_rule_bases_rule",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "component_id"],
            [f"{SCHEMA}.pay_components.tenant_id", f"{SCHEMA}.pay_components.id"],
            ondelete="RESTRICT",
            name="fk_pay_rule_bases_component",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    rule_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    component_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)

    rule: Mapped[PayStructureRule] = relationship(back_populates="bases")


class EmployeePayAssignment(Base, TimestampMixin):
    __tablename__ = "employee_pay_assignments"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_employee_pay_assignments_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "employee_ref",
            "effective_from",
            name="uq_employee_pay_assignments_effective",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "revision_id"],
            [
                f"{SCHEMA}.pay_structure_revisions.tenant_id",
                f"{SCHEMA}.pay_structure_revisions.id",
            ],
            ondelete="RESTRICT",
            name="fk_employee_pay_assignments_revision",
        ),
        CheckConstraint(
            "effective_to IS NULL OR effective_to >= effective_from",
            name="ck_employee_pay_assignments_effective",
        ),
        CheckConstraint(
            "status IN ('active','ended')", name="ck_employee_pay_assignments_status"
        ),
        Index(
            "ix_employee_pay_assignments_lookup",
            "tenant_id",
            "employee_ref",
            "effective_from",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    employee_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    revision_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    effective_to: Mapped[date | None] = mapped_column(Date)
    source_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    source_version: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)


class PayrollRun(Base):
    __tablename__ = "payroll_runs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_payroll_runs_tenant_id_id"),
        UniqueConstraint("tenant_id", "run_ref", name="uq_payroll_runs_ref"),
        CheckConstraint("period_end >= period_start", name="ck_payroll_runs_period"),
        CheckConstraint(
            "status IN ('draft','approved','finalized','cancelled')",
            name="ck_payroll_runs_status",
        ),
        CheckConstraint(
            "minor_units BETWEEN 0 AND 6", name="ck_payroll_runs_minor_units"
        ),
        CheckConstraint(CANCEL_PRESENT_CHECK, name="ck_payroll_runs_cancel_present"),
        CheckConstraint(CANCEL_ABSENT_CHECK, name="ck_payroll_runs_cancel_absent"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    run_ref: Mapped[str] = mapped_column(String(160), nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    created_by_id: Mapped[UUID] = reference(
        "Proposed by", why="who did it, kept as history"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    checked_by_id: Mapped[UUID | None] = reference(
        "Checked by", why="who did it, kept as history"
    )
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approved_by_id: Mapped[UUID | None] = reference(
        "Approved by", why="who did it, kept as history"
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finalized_by_id: Mapped[UUID | None] = reference(
        "Posted by", why="who did it, kept as history"
    )
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_by_id: Mapped[UUID | None] = reference(
        "Cancelled by", why="who did it, kept as history"
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_reason: Mapped[str | None] = mapped_column(Text)
    #: Whoever got no payslip, as ``[person, why]``.
    left_out: Mapped[list[list[str]] | None] = mapped_column(JSON)


class PayrollCalculation(Base):
    __tablename__ = "payroll_calculations"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_payroll_calculations_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "run_id",
            "employee_ref",
            name="uq_payroll_calculations_employee",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            [f"{SCHEMA}.payroll_runs.tenant_id", f"{SCHEMA}.payroll_runs.id"],
            ondelete="RESTRICT",
            name="fk_payroll_calculations_run",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "assignment_id"],
            [
                f"{SCHEMA}.employee_pay_assignments.tenant_id",
                f"{SCHEMA}.employee_pay_assignments.id",
            ],
            ondelete="RESTRICT",
            name="fk_payroll_calculations_assignment",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "revision_id"],
            [
                f"{SCHEMA}.pay_structure_revisions.tenant_id",
                f"{SCHEMA}.pay_structure_revisions.id",
            ],
            ondelete="RESTRICT",
            name="fk_payroll_calculations_revision",
        ),
        CheckConstraint(
            "gross_amount >= 0 AND deduction_amount >= 0 AND net_amount >= 0 AND "
            "employer_liability_amount >= 0",
            name="ck_payroll_calculations_amounts",
        ),
        CheckConstraint(
            "proration_factor BETWEEN 0 AND 1",
            name="ck_payroll_calculations_proration",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    employee_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    assignment_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    revision_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    revision_version: Mapped[int] = mapped_column(Integer, nullable=False)
    proration_factor: Mapped[Decimal] = mapped_column(RATE, nullable=False)
    gross_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    deduction_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    net_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    employer_liability_amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    calculated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )

    run: Mapped[PayrollRun] = relationship(viewonly=True)

    @property
    def currency_code(self) -> str:
        """A calculation is in its run's currency."""
        return self.run.currency_code


class PayrollCalculationLine(Base):
    __tablename__ = "payroll_calculation_lines"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_payroll_calculation_lines_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "calculation_id",
            "sequence",
            name="uq_payroll_calculation_lines_sequence",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "calculation_id"],
            [
                f"{SCHEMA}.payroll_calculations.tenant_id",
                f"{SCHEMA}.payroll_calculations.id",
            ],
            ondelete="CASCADE",
            name="fk_payroll_calculation_lines_calculation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "component_id"],
            [f"{SCHEMA}.pay_components.tenant_id", f"{SCHEMA}.pay_components.id"],
            ondelete="RESTRICT",
            name="fk_payroll_calculation_lines_component",
        ),
        CheckConstraint("amount >= 0", name="ck_payroll_calculation_lines_amount"),
        CheckConstraint(
            SETTLEMENT_MODE_CHECK, name="ck_payroll_calculation_lines_settlement_mode"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    calculation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    component_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    component_code: Mapped[str] = mapped_column(String(80), nullable=False)
    component_name: Mapped[str] = mapped_column(String(240), nullable=False)
    component_kind: Mapped[str] = mapped_column(String(30), nullable=False)
    calculation_method: Mapped[str] = mapped_column(String(24), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    evidence_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    expense_account_ref: Mapped[str | None] = mapped_column(String(240))
    liability_account_ref: Mapped[str | None] = mapped_column(String(240))
    liability_destination_ref: Mapped[str | None] = mapped_column(String(240))
    settlement_mode: Mapped[str] = mapped_column(
        String(24), nullable=False, default="external", server_default="external"
    )


class PayrollLiability(Base):
    __tablename__ = "payroll_liabilities"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_payroll_liabilities_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "calculation_id",
            "liability_key",
            name="uq_payroll_liabilities_key",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            [f"{SCHEMA}.payroll_runs.tenant_id", f"{SCHEMA}.payroll_runs.id"],
            ondelete="RESTRICT",
            name="fk_payroll_liabilities_run",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "calculation_id"],
            [
                f"{SCHEMA}.payroll_calculations.tenant_id",
                f"{SCHEMA}.payroll_calculations.id",
            ],
            ondelete="RESTRICT",
            name="fk_payroll_liabilities_calculation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "component_id"],
            [f"{SCHEMA}.pay_components.tenant_id", f"{SCHEMA}.pay_components.id"],
            ondelete="RESTRICT",
            name="fk_payroll_liabilities_component",
        ),
        CheckConstraint(
            "beneficiary_type IN ('employee','external')",
            name="ck_payroll_liabilities_beneficiary",
        ),
        CheckConstraint(
            "status IN ('outstanding','partially_settled','settled')",
            name="ck_payroll_liabilities_status",
        ),
        CheckConstraint(
            "amount >= 0 AND amount_settled >= 0 "
            "AND amount + amount_adjusted >= 0 "
            "AND amount_settled <= amount + amount_adjusted",
            name="ck_payroll_liabilities_amounts",
        ),
        CheckConstraint(
            "minor_units BETWEEN 0 AND 6", name="ck_payroll_liabilities_minor_units"
        ),
        CheckConstraint(
            SETTLEMENT_MODE_CHECK, name="ck_payroll_liabilities_settlement_mode"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    calculation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    liability_key: Mapped[str] = mapped_column(String(180), nullable=False)
    beneficiary_type: Mapped[str] = mapped_column(String(20), nullable=False)
    beneficiary_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    component_id: Mapped[UUID | None] = mapped_column(Uuid())
    liability_account_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    amount_settled: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    # a6: signed sum of the audited adjustment rows; ``amount`` never changes.
    amount_adjusted: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal("0"), server_default="0"
    )
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    settlement_mode: Mapped[str] = mapped_column(
        String(24), nullable=False, default="external", server_default="external"
    )


class PayrollLiabilitySettlement(Base):
    __tablename__ = "payroll_liability_settlements"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_payroll_liability_settlements_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "liability_id",
            "settlement_ref",
            name="uq_payroll_liability_settlements_ref",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "liability_id"],
            [
                f"{SCHEMA}.payroll_liabilities.tenant_id",
                f"{SCHEMA}.payroll_liabilities.id",
            ],
            ondelete="RESTRICT",
            name="fk_payroll_liability_settlements_liability",
        ),
        CheckConstraint("amount > 0", name="ck_payroll_liability_settlements_amount"),
        ForeignKeyConstraint(
            ["tenant_id", "payment_id"],
            [
                f"{SCHEMA}.payroll_payments.tenant_id",
                f"{SCHEMA}.payroll_payments.id",
            ],
            ondelete="RESTRICT",
            name="fk_payroll_liability_settlements_payment",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "used_by_id"],
            [
                f"{SCHEMA}.payroll_payments.tenant_id",
                f"{SCHEMA}.payroll_payments.id",
            ],
            ondelete="RESTRICT",
            name="fk_payroll_liability_settlements_used_by",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    liability_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    settlement_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    evidence_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    recorded_by_id: Mapped[UUID] = reference(
        "Recorded by", why="who did it, kept as history"
    )
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    #: Whose money paid it; empty for one noted before payments were records.
    payment_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: The later payment that used another's unused money for it.
    used_by_id: Mapped[UUID | None] = mapped_column(Uuid())


class PayrollSettlementReversal(Base):
    """Append-only reversal of one recorded liability settlement (a5).

    A bank-returned salary credit: the money never reached the payee. The
    settlement row is never updated; this row is the audited correction.
    """

    __tablename__ = "payroll_settlement_reversals"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_payroll_settlement_reversals_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "settlement_id",
            name="uq_payroll_settlement_reversals_settlement",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "settlement_id"],
            [
                f"{SCHEMA}.payroll_liability_settlements.tenant_id",
                f"{SCHEMA}.payroll_liability_settlements.id",
            ],
            ondelete="RESTRICT",
            name="fk_payroll_settlement_reversals_settlement",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "liability_id"],
            [
                f"{SCHEMA}.payroll_liabilities.tenant_id",
                f"{SCHEMA}.payroll_liabilities.id",
            ],
            ondelete="RESTRICT",
            name="fk_payroll_settlement_reversals_liability",
        ),
        CheckConstraint("amount > 0", name="ck_payroll_settlement_reversals_amount"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    settlement_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    liability_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    return_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    reversed_by_id: Mapped[UUID] = reference(
        "Reversed by", why="who did it, kept as history"
    )
    reversed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class PayrollLiabilityAdjustment(Base):
    """Append-only signed adjustment of one liability (a6).

    ``payroll_liabilities.amount`` is the calculation-bound original and is
    never changed; the signed sum of these rows is ``amount_adjusted``.
    """

    __tablename__ = "payroll_liability_adjustments"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_payroll_liability_adjustments_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "liability_id",
            "adjustment_ref",
            name="uq_payroll_liability_adjustments_ref",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "liability_id"],
            [
                f"{SCHEMA}.payroll_liabilities.tenant_id",
                f"{SCHEMA}.payroll_liabilities.id",
            ],
            ondelete="RESTRICT",
            name="fk_payroll_liability_adjustments_liability",
        ),
        CheckConstraint("amount <> 0", name="ck_payroll_liability_adjustments_amount"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    liability_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    adjustment_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    offset_account_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    adjusted_by_id: Mapped[UUID] = reference(
        "Adjusted by", why="who did it, kept as history"
    )
    adjusted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class PayrollPayment(Base):
    """One press that paid salaries or one statutory account: what left the
    bank, and its entry. Never a person's name."""

    __tablename__ = "payroll_payments"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_payroll_payments_tenant_id_id"),
        CheckConstraint(
            "kind IN ('salaries','statutory')", name="ck_payroll_payments_kind"
        ),
        CheckConstraint(
            "status IN ('recorded','reversed')", name="ck_payroll_payments_status"
        ),
        CheckConstraint(
            "amount >= 0 AND unused >= 0", name="ck_payroll_payments_amounts"
        ),
        # one standing payment per statutory account and reference
        Index(
            "uq_payroll_payments_live_ref",
            "tenant_id",
            "account_ref",
            "beneficiary_ref",
            "reference",
            unique=True,
            postgresql_where=text("status = 'recorded' AND kind = 'statutory'"),
            sqlite_where=text("status = 'recorded' AND kind = 'statutory'"),
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(12), nullable=False)
    #: Statutory only; empty for salaries.
    account_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    beneficiary_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    #: Both empty: paid by hand where no bank accounts are kept.
    bank_account_id: Mapped[UUID | None] = no_link(
        "Bank account", why="banking's record, as paid from"
    )
    cash_account_id: Mapped[UUID | None] = no_link(
        "Ledger account", why="as it was booked, whatever the bank account names now"
    )
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    minor_units: Mapped[int] = mapped_column(Integer, nullable=False)
    paid_on: Mapped[date] = mapped_column(Date, nullable=False)
    amount: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    #: Paid for a payslip that was reversed later; the next payment uses it.
    unused: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    reference: Mapped[str] = mapped_column(String(200), nullable=False)
    request_key: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False)
    recorded_by_id: Mapped[UUID] = no_link(
        "Recorded by", why="who did it, kept as history"
    )
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    reversed_on: Mapped[date | None] = mapped_column(Date)
    reversed_by_id: Mapped[UUID | None] = no_link(
        "Taken back by", why="who did it, kept as history"
    )
    reverse_reason: Mapped[str | None] = mapped_column(String(500))


TENANT_MODELS = (
    PayComponent,
    PayStructure,
    PayStructureRevision,
    PayStructureRule,
    PayRuleBasis,
    EmployeePayAssignment,
    PayrollRun,
    PayrollCalculation,
    PayrollCalculationLine,
    PayrollLiability,
    PayrollLiabilitySettlement,
    PayrollSettlementReversal,
    PayrollLiabilityAdjustment,
    PayrollPayment,
)
TENANT_TABLES = tuple(model.__tablename__ for model in TENANT_MODELS)

# Who writes and who sees what was worked out and what is owed and paid.
_OWN_PAY = "a person their own payslip once posted"
_SERVICE = "dotmac_payroll.service:"
table_words.say(
    PayrollCalculation,
    read=(
        "payroll.payslip.read",
        "payroll.payslip.own",
        "payroll.run.read",
        "payroll.statutory.read",
    ),
    written_by=(_SERVICE + "calculate_employee_payroll",),
    sees=_OWN_PAY,
)
table_words.say(
    PayrollCalculationLine,
    read=(
        "payroll.payslip.read",
        "payroll.payslip.own",
        "payroll.run.read",
        "payroll.statutory.read",
    ),
    written_by=(_SERVICE + "calculate_employee_payroll",),
    sees=_OWN_PAY,
)
table_words.say(
    PayrollLiability,
    read=(
        "payroll.payslip.read",
        "payroll.payslip.own",
        "payroll.run.pay",
        "payroll.statutory.pay",
    ),
    written_by=(
        "payroll.payment.record",
        "payroll.payment.take_back",
        "payroll.payment.part_back",
        "payroll.payroll_run.post",
        "payroll.payslip.reverse",
        _SERVICE + "finalize_payroll_run",
        _SERVICE + "record_liability_settlement",
        _SERVICE + "reverse_liability_settlement",
        _SERVICE + "adjust_liability",
    ),
    sees=_OWN_PAY,
)
# shown only as the sum paid on the person's own payslip
table_words.say(
    PayrollLiabilitySettlement,
    # also read by the money check of payments, shown with the exceptions
    read=("payroll.payslip.own", "accounting.exception.read"),
    written_by=(
        "payroll.payment.record",
        _SERVICE + "record_liability_settlement",
    ),
    sees="a person what was paid of their own pay",
)
table_words.say(
    PayrollSettlementReversal,
    # also read by the money check of payments, shown with the exceptions
    read=("payroll.payslip.own", "accounting.exception.read"),
    written_by=(
        "payroll.payment.take_back",
        "payroll.payment.part_back",
        "payroll.payslip.reverse",
        _SERVICE + "reverse_liability_settlement",
    ),
    sees="a person what was paid of their own pay",
)
table_words.say(
    PayStructureRule,
    read=("payroll.pay_structure_version.read", "payroll.run.read"),
    written_by=(
        _SERVICE + "publish_pay_structure_revision",
        _SERVICE + "replace_revision_rules",
    ),
    sees=table_words.STAFF,
)
table_words.say(
    PayRuleBasis,
    read=("payroll.pay_structure_version.read", "payroll.run.read"),
    written_by=(
        _SERVICE + "publish_pay_structure_revision",
        _SERVICE + "replace_revision_rules",
    ),
    sees=table_words.STAFF,
)
# Only the booking of a payslip taken back reads it (consequences.py).
table_words.say(
    PayrollLiabilityAdjustment,
    written_by=("payroll.payslip.reverse",),
    shown=False,
)

__all__ = [
    "TENANT_MODELS",
    "TENANT_TABLES",
    "EmployeePayAssignment",
    "PayComponent",
    "PayRuleBasis",
    "PayStructure",
    "PayStructureRevision",
    "PayStructureRule",
    "PayrollCalculation",
    "PayrollCalculationLine",
    "PayrollLiability",
    "PayrollLiabilityAdjustment",
    "PayrollLiabilitySettlement",
    "PayrollPayment",
    "PayrollRun",
    "PayrollSettlementReversal",
]


# what a merge and a retiring do with each column that may name a person
says(EmployeePayAssignment.employee_ref, holds("pay assignment", "status <> 'ended'"))
says(PayrollCalculation.employee_ref, ignored("money, kept in the name it was made in"))

# who these name when two are put together or one is retired (party_held)
says(
    PayrollLiability.beneficiary_ref,
    holds(
        "money owed from payroll",
        "beneficiary_type = 'employee' AND status <> 'settled'",
    ),
)
says(PayrollPayment.beneficiary_ref, ignored("money as it was paid"))
