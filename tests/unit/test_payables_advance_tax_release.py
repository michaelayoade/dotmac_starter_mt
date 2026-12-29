"""D-721: an advance taken off a bill whose tax waits releases that tax as a
payment would, and putting it back takes the same amounts back."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payables import service
from dotmac_payables.contracts import InvalidTransition

NOW = datetime(2026, 12, 27, tzinfo=UTC)
TENANT = uuid4()


class Db:
    def __init__(self, owed: str) -> None:
        self.owed = Decimal(owed)
        self.added: list = []

    def scalar(self, _query):
        return self.owed

    def add_all(self, rows) -> None:
        self.added.extend(rows)

    def flush(self) -> None:
        pass


def _wired(monkeypatch, waiting: str, made=()):
    policy = SimpleNamespace(
        id=uuid4(),
        deferral_account_ref="waiting",
        release_account_ref="claimed",
        minor_units=2,
    )
    invoice = SimpleNamespace(id=uuid4())
    monkeypatch.setattr(
        service,
        "_deferral_policies",
        stand_in(service._deferral_policies, lambda *a: {"waiting": policy}),
    )
    monkeypatch.setattr(
        service,
        "_advance_tax_releases",
        stand_in(service._advance_tax_releases, lambda *a: list(made)),
    )
    monkeypatch.setattr(
        service, "_invoice", stand_in(service._invoice, lambda *a, **k: invoice)
    )
    monkeypatch.setattr(
        service,
        "_require_historical_deferral_proven",
        stand_in(service._require_historical_deferral_proven, lambda *a: None),
    )
    position = SimpleNamespace(
        deferral_account_ref="waiting", remaining=Decimal(waiting)
    )
    monkeypatch.setattr(
        service,
        "invoice_deferred_tax_position",
        stand_in(service.invoice_deferred_tax_position, lambda *a: (position,)),
    )
    return invoice


def _release(db, invoice, taken: str):
    return service.release_advance_tax(
        db,
        tenant_id=TENANT,
        use_id=uuid4(),
        invoice_id=invoice.id,
        taken=Decimal(taken),
        day=date(2026, 12, 27),
        at=NOW,
    )


def test_the_advance_releases_its_share_and_the_last_part_the_rest(
    monkeypatch,
) -> None:
    # bill 1,075 with 75 of tax waiting; 500 was paid ahead, 575 is still owed
    invoice = _wired(monkeypatch, "75.00")
    (row,) = _release(Db("575.00"), invoice, "500.00")
    assert row.amount == Decimal("34.88") and not row.reverses
    # the rest: what is taken is all that was owed, so the remainder exactly
    invoice = _wired(monkeypatch, "40.12")
    (row,) = _release(Db("0"), invoice, "575.00")
    assert row.amount == Decimal("40.12")


def test_put_back_takes_the_same_amounts_back(monkeypatch) -> None:
    made = SimpleNamespace(
        invoice_id=uuid4(),
        policy_id=uuid4(),
        deferral_account_ref="waiting",
        release_account_ref="claimed",
        amount=Decimal("34.88"),
        reverses=False,
        released_on=date(2026, 12, 27),
    )
    _wired(monkeypatch, "40.12", made=(made,))
    monkeypatch.setattr(
        service,
        "_invoice_has_credit_vat_decision",
        stand_in(service._invoice_has_credit_vat_decision, lambda *a: False),
    )
    db = Db("575.00")
    (row,) = service.take_back_advance_tax(
        db, tenant_id=TENANT, use_id=uuid4(), day=date(2026, 12, 28), at=NOW
    )
    assert row.amount == Decimal("-34.88") and row.reverses
    assert row.released_on == date(2026, 12, 28)


def test_put_back_is_refused_beside_a_credit_note_on_that_tax(monkeypatch) -> None:
    made = SimpleNamespace(invoice_id=uuid4(), reverses=False)
    _wired(monkeypatch, "40.12", made=(made,))
    monkeypatch.setattr(
        service,
        "_invoice_has_credit_vat_decision",
        stand_in(service._invoice_has_credit_vat_decision, lambda *a: True),
    )
    with pytest.raises(InvalidTransition):
        service.take_back_advance_tax(
            Db("0"), tenant_id=TENANT, use_id=uuid4(), day=date(2026, 12, 28), at=NOW
        )
