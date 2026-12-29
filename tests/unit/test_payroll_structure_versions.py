"""Pay set up through its definitions gives the figures it gave before, and a
change never works out a run again. Made-up figures. Not run."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.audit_record import _steps_by_action
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.money import Currency, Money, registered_currency
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payroll import pay, service, setup
from dotmac_payroll.contracts import PayComponentInput, PayRuleInput
from dotmac_payroll.manifest import module
from dotmac_payroll.models import (
    PayrollCalculation,
    PayrollCalculationLine,
    PayrollRun,
    PayStructureRevision,
)
from dotmac_payroll.records import Loan, Payslip
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

_NGN = registered_currency("NGN") or Currency("NGN", 2)


@pytest.fixture(autouse=True)
def _as_an_action() -> Iterator[None]:
    tables = [PayrollRun.__table__, Loan.__table__, Payslip.__table__]
    with _steps_by_action(tables, tables):
        yield


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_payroll": None}},
    )
    Base.metadata.create_all(
        engine,
        tables=[
            table
            for table in Base.metadata.sorted_tables
            if table.schema == "mod_payroll" or table.name in ("tenants", "parties")
        ],
    )
    monkeypatch.setattr(
        pay, "_record", stand_in(pay._record, lambda *args, **kwargs: None)
    )
    monkeypatch.setattr(pay, "resolve", lambda db, spec, **kwargs: spec.default)
    with Session(engine) as session:
        yield session
    engine.dispose()


class _Company:
    def __init__(self, db: Session) -> None:
        tenant = Tenant(slug=f"tenant-{uuid4().hex[:8]}", name="Tenant")
        db.add(tenant)
        db.flush()
        self.db, self.id, self.actor = db, tenant.id, uuid4()
        self.basic, self.allowance = (
            service.create_pay_component(
                db,
                tenant_id=self.id,
                command=PayComponentInput(
                    component_code=code,
                    name=code,
                    kind="earning",
                    expense_account_ref="made-up",
                    liability_account_ref=None,
                    liability_destination_ref=None,
                ),
            )
            for code in ("basic", "allowance")
        )
        self.ctx = SimpleNamespace(
            db=db,
            tenant_id=self.id,
            actor_id=str(self.actor),
            now=datetime(2030, 1, 1, tzinfo=UTC),
            can=lambda right: True,
        )

    def structure(self, code: str):
        return service.create_pay_structure(
            self.db, tenant_id=self.id, code=code, name=code, currency=_NGN
        )

    def at_once(self, code: str) -> PayStructureRevision:
        """As the old page said it: every rule in one go."""
        return service.publish_pay_structure_revision(
            self.db,
            tenant_id=self.id,
            structure_id=self.structure(code).id,
            version=1,
            effective_from=date(2030, 1, 1),
            effective_to=None,
            net_payable_account_ref="net",
            rules=(
                PayRuleInput(
                    component_id=self.basic.id,
                    sequence=1,
                    calculation_method="fixed",
                    fixed_amount=Money(Decimal("1000.00"), _NGN),
                    rate=None,
                    basis_component_ids=(),
                    prorates=False,
                ),
                PayRuleInput(
                    component_id=self.allowance.id,
                    sequence=2,
                    calculation_method="percentage",
                    fixed_amount=None,
                    rate=Decimal("0.10"),
                    basis_component_ids=(self.basic.id,),
                    prorates=False,
                ),
            ),
            published_by_id=self.actor,
            published_at=self.ctx.now,
        )

    def one_by_one(self, code: str) -> PayStructureRevision:
        """Through the definitions: a version, then one component at a time."""
        structure = self.structure(code)
        row = setup.add_version(
            self.ctx,
            uuid4(),
            {
                "of_structure": str(structure.id),
                "first": "2030-01-01",
                "net_account": "net",
                "component": str(self.basic.id),
                "method": "fixed",
                "value": "1000.00",
            },
        )
        setup.set_component(
            self.ctx,
            str(row),
            {
                "component": str(self.allowance.id),
                "method": "percentage",
                "value": "10",
                "bases": "basic",
            },
        )
        version = self.db.get(PayStructureRevision, row)
        assert version is not None
        return version

    def on(self, person: str, version: PayStructureRevision):
        return service.assign_employee_pay_structure(
            self.db,
            tenant_id=self.id,
            employee_ref=person,
            revision_id=version.id,
            effective_from=date(2030, 1, 1),
            effective_to=None,
            source_ref="made-up",
            source_version="1",
        )

    def run(self, month: int) -> None:
        pay.propose_run(
            self.db,
            tenant_id=self.id,
            actor=self.actor,
            run_ref=f"made-up-{month}",
            period_start=date(2030, month, 1),
            period_end=date(2030, month, 28),
            currency=_NGN,
        )

    def figures(self, person: str) -> list[tuple[str, Decimal]]:
        rows = self.db.execute(
            select(PayrollCalculationLine.component_code, PayrollCalculationLine.amount)
            .join(
                PayrollCalculation,
                PayrollCalculation.id == PayrollCalculationLine.calculation_id,
            )
            .where(PayrollCalculation.employee_ref == person)
            .order_by(PayrollCalculationLine.component_code)
        ).all()
        return [tuple(row) for row in rows]


def test_the_same_figures_before_and_after(db: Session) -> None:
    company = _Company(db)
    before, after = str(uuid4()), str(uuid4())
    company.on(before, company.at_once("at-once"))
    company.on(after, company.one_by_one("one-by-one"))
    company.run(1)
    assert company.figures(before) == company.figures(after)
    assert dict(company.figures(after)) == {
        "basic": Decimal("1000.00"),
        "allowance": Decimal("100.00"),
    }


def test_a_change_from_a_day_leaves_what_was_worked_out(db: Session) -> None:
    company = _Company(db)
    person = str(uuid4())
    first = company.one_by_one("made-up")
    row = company.on(person, first)
    company.run(1)
    worked_out = company.figures(person)
    with pytest.raises(ConflictError):
        setup.set_component(
            company.ctx,
            str(first.id),
            {"component": str(company.basic.id), "method": "fixed", "value": "2000"},
        )
    second = setup.add_version(
        company.ctx,
        uuid4(),
        {
            "of_structure": str(first.structure_id),
            "first": "2030-02-01",
            "component": str(company.basic.id),
            "method": "fixed",
            "value": "2000.00",
        },
    )
    setup.move(
        company.ctx, str(row.id), {"version_of": str(second), "first": "2030-02-01"}
    )
    assert company.figures(person) == worked_out
    assert (row.effective_from, row.effective_to) == (
        date(2030, 1, 1),
        date(2030, 1, 31),
    )


def test_amounts_are_said_only_to_whoever_may_see_salaries(db: Session) -> None:
    company = _Company(db)
    version = company.one_by_one("made-up")
    blind = SimpleNamespace(**{**vars(company.ctx), "can": lambda right: False})
    words = [
        entry.text
        for entry in setup._on_this_version(blind, str(version.id), limit=10, offset=0)
    ]
    assert words and not any("1000" in line for line in words)


def test_whoever_held_the_one_setup_right_holds_the_new_ones() -> None:
    held = {p.code: p.default_roles for p in module.permissions}
    for kind in (
        "pay_component",
        "pay_structure",
        "pay_structure_version",
        "pay_assignment",
    ):
        for verb in ("read", "change"):
            assert f"payroll.setup.{verb}" in held[f"payroll.{kind}.{verb}"]


def test_the_buttons_refuse_what_a_run_would(db: Session) -> None:
    company = _Company(db)
    version = company.one_by_one("made-up")
    with pytest.raises(ConflictError, match="starts on"):
        setup._fits(company.ctx, version, date(2029, 12, 1), None)
    setup.retire(company.ctx, str(company.allowance.id), {})
    again = {"of_structure": str(version.structure_id), "first": "2030-02-01"}
    with pytest.raises(ConflictError, match="allowance"):
        setup.add_version(company.ctx, uuid4(), again)
    assert setup.add_version(company.ctx, uuid4(), {**again, "leave_out": "true"})


def test_posting_looks_once_more_at_the_version(db: Session) -> None:
    company = _Company(db)
    person = str(uuid4())
    first = company.one_by_one("made-up")
    row = company.on(person, first)
    company.run(1)
    run_id = db.scalar(select(PayrollCalculation.run_id))
    pay._still_the_versions(db, company.id, run_id)
    second = company.one_by_one("other")
    row.revision_id = second.id
    db.flush()
    with pytest.raises(pay.Refused, match="Pay setup changed"):
        pay._still_the_versions(db, company.id, run_id)
