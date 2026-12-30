"""A line of a bank file is asked of its source again before it is sent."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_banking import bankfile
from dotmac_banking.paying import NotReadyV1, ReadyToPayV1
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.money import Currency, Money


def _line():
    return SimpleNamespace(
        line_number=1,
        payee_name="A Payee",
        source_kind="k",
        source_id=uuid4(),
        amount=Decimal("100.00"),
        currency_code="NGN",
        bank_code="058",
    )


def _ready(amount: str = "100.00", bank: str = "058") -> ReadyToPayV1:
    return ReadyToPayV1(
        source_kind="k",
        source_id=uuid4(),
        payee_ref="p",
        payee_name="A Payee",
        bank_code=bank,
        account_row=None,
        account_column="c",
        check_subject=("a", "b", "number"),
        amount=Money(Decimal(amount), Currency("NGN", 2)),
        reference="r",
        due_on=None,
    )


def _says(monkeypatch, answer) -> None:
    source = SimpleNamespace(read=lambda *a: answer)
    monkeypatch.setattr(bankfile, "_source", lambda kind: source)


def test_a_line_that_still_stands_is_sent(monkeypatch) -> None:
    _says(monkeypatch, _ready())
    bankfile._all_stand(None, uuid4(), [_line()], "No")


@pytest.mark.parametrize(
    "answer",
    [None, NotReadyV1("voided"), _ready(amount="90.00"), _ready(bank="011")],
)
def test_a_line_that_no_longer_stands_is_named_and_not_sent(
    monkeypatch, answer
) -> None:
    _says(monkeypatch, answer)
    with pytest.raises(ConflictError, match="A Payee"):
        bankfile._all_stand(None, uuid4(), [_line()], "No")
