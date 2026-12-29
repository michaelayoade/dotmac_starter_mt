"""A customer's tax treatment takes other codes for its days only, needs its
proof where the company says so, and never leaves a sale with no code.

Written, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.models import Tenant
from dotmac_tax import treatments
from dotmac_tax.models import TaxCode, TaxRule, TaxSubjectClassification
from dotmac_tax.positions import FiscalPosition, FiscalPositionMap
from dotmac_tax.service import WITHHELD_FROM_US, TaxRuleViolation, withheld_codes
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session

TENANT, CUSTOMER = uuid4(), uuid4()
USUAL, EXEMPT = uuid4(), uuid4()
DAY = date(2027, 2, 1)


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_tax": None}},
    )
    for model in (
        Tenant,
        FiscalPosition,
        FiscalPositionMap,
        treatments.CustomerTaxTreatment,
        TaxSubjectClassification,
    ):
        model.__table__.create(engine)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="a", name="A"))
        session.flush()
        yield session
    engine.dispose()


def _settings(monkeypatch, *, proof=True) -> None:
    values = {
        "treatment_proof_required": proof,
        "exempt_price_without_tax": True,
    }
    monkeypatch.setattr(treatments, "resolve", lambda db, spec, **_: values[spec.key])
    monkeypatch.setattr(treatments, "company_day", lambda *_: DAY)


def _held(db: Session, *, files: int | None = 1, no_tax: bool = False) -> None:
    position = FiscalPosition(tenant_id=TENANT, name="Exempt", active=True)
    db.add(position)
    db.flush()
    db.add(
        FiscalPositionMap(
            tenant_id=TENANT,
            position_id=position.id,
            line_number=1,
            from_code_id=USUAL,
            to_code_id=EXEMPT,
        )
    )
    db.add(
        treatments.CustomerTaxTreatment(
            tenant_id=TENANT,
            customer_id=CUSTOMER,
            position_id=position.id,
            proof="certificate",
            starts_on=date(2027, 1, 1),
            ends_on=date(2027, 3, 31),
            proof_files=files,
        )
    )
    db.flush()
    if no_tax:  # a line that got there past the rule: the sale still refuses
        db.execute(update(FiscalPositionMap).values(to_code_id=None, no_tax=True))
        db.expire_all()


def _codes(db: Session, on: date = DAY) -> treatments.Treated:
    return treatments.treated_codes(
        db, tenant_id=TENANT, customer_id=CUSTOMER, codes=(USUAL,), on=on
    )


def test_the_treatment_counts_for_its_days_only(db, monkeypatch) -> None:
    _settings(monkeypatch)
    _held(db)
    assert _codes(db).codes == (EXEMPT,)
    assert _codes(db).evidence.startswith("treatment:")
    assert _codes(db, date(2027, 4, 1)) == treatments.Treated((USUAL,))
    assert _codes(db, date(2026, 12, 31)) == treatments.Treated((USUAL,))


@pytest.mark.parametrize(("required", "codes"), [(True, (USUAL,)), (False, (EXEMPT,))])
def test_without_the_proof_file(db, monkeypatch, required, codes) -> None:
    _settings(monkeypatch, proof=required)
    _held(db, files=None)
    assert _codes(db).codes == codes


def test_a_sale_is_never_left_without_a_code(db, monkeypatch) -> None:
    _settings(monkeypatch)
    _held(db, no_tax=True)
    with pytest.raises(TaxRuleViolation):
        _codes(db)


def test_a_held_position_is_not_switched_off(db, monkeypatch) -> None:
    monkeypatch.setattr(treatments, "company_day", lambda *_: DAY)
    _held(db)
    position = db.query(FiscalPosition).one()
    position.active = False
    with pytest.raises(ConflictError):
        db.flush()


def test_a_held_position_takes_no_line_without_tax(db, monkeypatch) -> None:
    monkeypatch.setattr(treatments, "company_day", lambda *_: DAY)
    _held(db)
    line = db.query(FiscalPositionMap).one()
    line.no_tax, line.to_code_id = True, None
    with pytest.raises(ConflictError):
        db.flush()


def test_a_held_customer_is_known_for_the_days_held(db) -> None:
    _held(db)
    who = str(CUSTOMER)
    assert treatments.held_by(db, TENANT, who, date(2027, 3, 31))
    assert not treatments.held_by(db, TENANT, who, date(2027, 4, 1))
    assert not treatments.held_by(db, TENANT, who, date(2026, 1, 1), date(2026, 12, 31))


def test_d675_a_kept_back_treatment_writes_the_classification(monkeypatch) -> None:
    """Billing counts a part only where the determination names a party
    classification: the treatment writes it, and it counts as long as the
    treatment does."""
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_tax": None}},
    )
    for model in (
        Tenant,
        TaxCode,
        TaxRule,
        FiscalPosition,
        treatments.CustomerTaxTreatment,
        TaxSubjectClassification,
    ):
        model.__table__.create(engine)
    _settings(monkeypatch)
    jurisdiction, code = uuid4(), uuid4()
    with Session(engine) as db:
        db.add(Tenant(id=TENANT, slug="a", name="A"))
        db.add(
            TaxCode(
                id=code,
                tenant_id=TENANT,
                jurisdiction_id=jurisdiction,
                code="KEPT",
                name="Kept",
                tax_kind_code="withholding",
                status="active",
            )
        )
        db.add(
            TaxRule(
                tenant_id=TENANT,
                tax_code_id=code,
                is_published=True,
                version=1,
                effective_from=date(2026, 1, 1),
                priority=1,
                fact_kind="sale",
                recognition_basis_code="invoice",
                transaction_side=WITHHELD_FROM_US,
                calculation_method="percentage",
                rate=Decimal("0.05"),
                inclusive=False,
                recoverable_rate=Decimal("0"),
                treatment_code="standard",
                calculation_sequence=1,
                calculation_base_code="base",
                published_at=datetime(2026, 1, 1, tzinfo=UTC),
            )
        )
        db.flush()
        said = treatments.CustomerTaxTreatment(
            tenant_id=TENANT,
            customer_id=CUSTOMER,
            keeps_back_code_id=code,
            proof="certificate",
            starts_on=date(2027, 1, 1),
            ends_on=date(2027, 3, 31),
            proof_files=1,
        )
        db.add(said)
        db.flush()

        def expected(on: date) -> tuple:
            return withheld_codes(
                db,
                tenant_id=TENANT,
                jurisdiction_id=jurisdiction,
                fact_kind="sale",
                recognition_basis_code="invoice",
                customer_ref=str(CUSTOMER),
                on=on,
            )

        rows = db.scalars(select(TaxSubjectClassification)).all()
        assert [(x.version, x.effective_to) for x in rows] == [(1, date(2027, 3, 31))]
        assert expected(DAY) == (code,)

        # shortened: the older version doesn't keep it expected
        said.ends_on = date(2027, 1, 31)
        db.flush()
        assert expected(DAY) == ()
        assert expected(date(2027, 1, 15)) == (code,)

        # without its proof it doesn't count
        said.proof_files = 0
        db.flush()
        assert expected(date(2027, 1, 15)) == ()
    engine.dispose()
