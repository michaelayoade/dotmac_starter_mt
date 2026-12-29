"""A draft advance's amount is corrected by its person, and by nobody after it
left draft (after "Send back"). The approval then starts afresh: the next
hand-in names the run before."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_expenses import money
from dotmac_expenses.contracts import InvalidLifecycle, NotPermitted
from dotmac_kernel.testing.stand_ins import stand_in

PERSON, OTHER = uuid4(), uuid4()


def _held(
    monkeypatch: pytest.MonkeyPatch,
    *,
    status: str = "draft",
    kind: str = "advance",
    actor: object = PERSON,
) -> tuple[SimpleNamespace, SimpleNamespace]:
    row = SimpleNamespace(
        person_party_id=PERSON,
        requested_by_id=PERSON,
        status=status,
        kind=kind,
        currency_code="NGN",
        amount=Decimal("500.00"),
        approved_amount=None,
        lowered_reason=None,
    )
    monkeypatch.setattr(money, "_person", lambda _: actor)
    monkeypatch.setattr(money, "_advance", stand_in(money._advance, lambda *_: row))
    ctx = SimpleNamespace(db=SimpleNamespace(flush=lambda: None))
    return ctx, row


def test_a_draft_is_corrected(monkeypatch: pytest.MonkeyPatch) -> None:
    ctx, row = _held(monkeypatch)
    money.change_advance_amount(ctx, uuid4(), Decimal("700.00"))  # type: ignore[arg-type]
    assert row.amount == Decimal("700.00")


@pytest.mark.parametrize(
    ("said", "refused"),
    [
        ({"status": "submitted"}, InvalidLifecycle),
        ({"status": "paid_out"}, InvalidLifecycle),
        ({"kind": "private_card"}, InvalidLifecycle),
        ({"actor": OTHER}, NotPermitted),
    ],
    ids=["waiting", "paid", "private_debt", "somebody_else"],
)
def test_nothing_else_is(
    monkeypatch: pytest.MonkeyPatch, said: dict, refused: type[Exception]
) -> None:
    ctx, row = _held(monkeypatch, **said)
    with pytest.raises(refused):
        money.change_advance_amount(ctx, uuid4(), Decimal("700.00"))  # type: ignore[arg-type]
    assert row.amount == Decimal("500.00")
