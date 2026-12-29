"""A transfer sent, then received; what never came."""

from __future__ import annotations

import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_inventory import actions, requests, transit
from dotmac_inventory.contracts import DocumentKind, DocumentStatus
from dotmac_kernel.commands import Key
from dotmac_kernel.exceptions import ConflictError


def test_no_store_chosen_is_refused() -> None:
    db = SimpleNamespace(scalar=lambda *_: None)
    with pytest.raises(ConflictError, match="goods on the way"):
        transit.transit_store(db, uuid.uuid4())


def _sent() -> SimpleNamespace:
    db = SimpleNamespace(scalars=lambda *_: [uuid.uuid4()])
    return SimpleNamespace(db=db, tenant_id=uuid.uuid4())


def test_a_sent_transfer_something_arrived_from_is_not_reversed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(transit, "answered", lambda *_: {"x": Decimal(1)})
    with pytest.raises(ConflictError, match="arrival or the loss first"):
        actions._nothing_after(_sent(), uuid.uuid4(), Key("form", "k"))


def test_reversing_cancels_the_draft_arrival(monkeypatch: pytest.MonkeyPatch) -> None:
    draft, run = uuid.uuid4(), []
    monkeypatch.setattr(transit, "answered", lambda *_: {})
    monkeypatch.setattr(
        transit,
        "answering",
        lambda *_: [(draft, DocumentStatus.DRAFT), (uuid.uuid4(), "cancelled")],
    )
    monkeypatch.setattr(
        actions, "run_command", lambda ctx, command, act, key: run.append(act.record_id)
    )
    actions._nothing_after(_sent(), uuid.uuid4(), Key("form", "k"))
    assert run == [draft]


def test_what_is_lost_is_drafted_as_going_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    drafted: dict = {}
    row = SimpleNamespace(explanation=None)
    document = SimpleNamespace(number="SM-1", to_warehouse=uuid.uuid4())
    ctx = SimpleNamespace(
        db=SimpleNamespace(get=lambda *_: row, flush=lambda: None),
        tenant_id=uuid.uuid4(),
    )
    monkeypatch.setattr(
        transit,
        "_left",
        lambda *_: (document, [{"item": 1, "quantity": Decimal(3)}]),
    )

    def draft(ctx: object, movement: object, caused: str, lines: list, **kw: object):
        drafted.update(movement=movement, caused=caused, lines=lines, **kw)

    monkeypatch.setattr(requests, "_draft", draft)
    transit.lost_on_the_way(ctx, uuid.uuid4(), {})

    assert drafted["movement"] == DocumentKind.CORRECTION
    assert drafted["lines"][0]["quantity"] == Decimal(-3)
    assert drafted["from_warehouse"] == document.to_warehouse
    assert row.explanation == "Lost on the way: SM-1"


def test_only_a_draft_transfer_is_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(transit, "transit_store", lambda *_: uuid.uuid4())
    monkeypatch.setattr(
        transit,
        "_document",
        lambda *_: SimpleNamespace(
            movement=DocumentKind.TRANSFER, status=DocumentStatus.BOOKED
        ),
    )
    with pytest.raises(ConflictError, match="draft transfer"):
        transit.send(SimpleNamespace(db=None, tenant_id=None), uuid.uuid4(), {})
