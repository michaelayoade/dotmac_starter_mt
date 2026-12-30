""" "Received back" needs the condition of a device of ours that stock waits
for, so a lost piece does not stay lost after it came in. Written new, not
run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_pon_access import definitions
from dotmac_pon_access.contracts import Owner


def _ctx(monkeypatch, waits: str, owner: Owner, books: bool) -> SimpleNamespace:
    tenant = uuid4()
    row = SimpleNamespace(tenant_id=tenant, serial_number="SN1", owner=None)
    monkeypatch.setattr(
        definitions,
        "_stock",
        lambda: SimpleNamespace(expects=lambda db, t, serial: waits),
    )
    monkeypatch.setattr(definitions.service, "whose", lambda db, t, serial: owner)
    return SimpleNamespace(
        db=SimpleNamespace(get=lambda model, key: row),
        tenant_id=tenant,
        can=lambda right: books,
    )


@pytest.mark.parametrize(
    ("waits", "owner", "needs"),
    [
        ("out", Owner.LENT, "out"),
        ("lost", Owner.LENT, "lost"),
        ("out", Owner.SOLD, ""),  # their own, in for repair: not onto a shelf
        ("", Owner.LENT, ""),
    ],
)
def test_what_stock_waits_for(monkeypatch, waits, owner, needs) -> None:
    ctx = _ctx(monkeypatch, waits, owner, True)
    assert definitions._stock_waits(ctx, uuid4()) == needs


def test_refused_without_the_condition(monkeypatch) -> None:
    ctx = _ctx(monkeypatch, "lost", Owner.LENT, True)
    with pytest.raises(ActionRefused):
        definitions._receive_into_stock(ctx, uuid4(), {})


def test_a_lost_piece_waits_for_who_books_stock(monkeypatch) -> None:
    ctx = _ctx(monkeypatch, "lost", Owner.LENT, False)
    with pytest.raises(ActionRefused):
        definitions._receive_unbooked(ctx, uuid4(), {})
