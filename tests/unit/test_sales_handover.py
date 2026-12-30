"""What is sold is handed over, and delivery is derived. New tests, unrun."""

from __future__ import annotations

import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_kernel.contributions import Partner
from dotmac_sales import handover
from dotmac_sales.manifest import module


def _maker(states: dict[uuid.UUID, str]) -> Partner:
    return Partner("maker", SimpleNamespace(state=lambda _db, _t, i: states[i]))


@pytest.mark.parametrize(
    ("said", "shown"),
    [
        (("", ""), "Not tracked"),
        (("done", "done"), "Delivered"),
        (("done", "open"), "1 of 2 lines delivered"),
        (
            ("done", ""),
            "1 of 2 lines delivered; line 2 waits: nobody says how it is delivered",
        ),
    ],
)
def test_delivered_only_when_every_line_is(
    monkeypatch: pytest.MonkeyPatch, said: tuple[str, str], shown: str
) -> None:
    lines = [
        SimpleNamespace(id=uuid.uuid4(), status="open", position=number)
        for number, _ in enumerate(said, 1)
    ]
    states = {line.id: value for line, value in zip(lines, said, strict=True)}
    monkeypatch.setattr(
        handover, "active_contributions", lambda _point: (_maker(states),)
    )
    assert handover.work_said(None, uuid.uuid4(), lines) == shown  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("way", "full"),
    [("nothing", True), ("delivers", False), ("", False)],
)
def test_a_line_with_nothing_to_hand_over_needs_its_owners_word(
    monkeypatch: pytest.MonkeyPatch, way: str, full: bool
) -> None:
    line = SimpleNamespace(
        id=uuid.uuid4(),
        status="open",
        position=1,
        line_kind="other",
        catalogue_ref=None,
    )
    maker = Partner(
        "maker",
        SimpleNamespace(state=lambda *_: "", delivery=lambda *_: way),
    )
    monkeypatch.setattr(handover, "active_contributions", lambda _p: (maker,))
    assert handover.delivered(None, uuid.uuid4(), [line]) is full  # type: ignore[arg-type]


def test_a_cancelled_order_is_said() -> None:
    assert handover.ORDER_CANCELLED_EVENT == "sales.order.cancelled.v1"
    assert handover.ORDER_CANCELLED_EVENT in module.outbox_event_types


def test_a_line_somebody_has_begun_cannot_be_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    line = uuid.uuid4()
    holding = _maker({line: "open"})
    waiting = Partner(
        "waiting",
        SimpleNamespace(state=lambda *_: "open", started=lambda *_: False),
    )
    for entries, begun in (((holding,), True), ((waiting,), False), ((), False)):
        monkeypatch.setattr(handover, "active_contributions", lambda _p, e=entries: e)
        assert handover.started(None, uuid.uuid4(), line) is begun  # type: ignore[arg-type]


def test_a_cancelled_line_counts_for_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    kept, gone = (
        SimpleNamespace(id=uuid.uuid4(), status=status, position=1)
        for status in ("open", "cancelled")
    )
    states = {kept.id: "done", gone.id: ""}
    monkeypatch.setattr(
        handover, "active_contributions", lambda _point: (_maker(states),)
    )
    assert handover.work_said(None, uuid.uuid4(), [kept, gone]) == "Delivered"  # type: ignore[arg-type]
    assert handover.LINE_CANCELLED_EVENT in module.outbox_event_types


def test_a_cancelled_line_is_taken_off_what_is_left_not_off_what_was_accepted() -> None:
    lines = [
        SimpleNamespace(amount=Decimal(amount), status=status)
        for amount, status in (("193.50", "open"), ("48.38", "cancelled"))
    ]
    order = SimpleNamespace(total=Decimal("241.88"), lines=lines)
    assert handover.cancelled_total(lines) == Decimal("48.38")  # type: ignore[arg-type]
    assert handover.left_total(order) == Decimal("193.50")  # type: ignore[arg-type]
    assert order.total == Decimal("241.88")


@pytest.mark.parametrize(("kind", "state"), [("fee", "done"), ("other", "")])
def test_a_fee_has_nothing_to_deliver(kind: str, state: str) -> None:
    line = SimpleNamespace(id=uuid.uuid4(), line_kind=kind, catalogue_ref=None)
    assert handover._line_state(None, uuid.uuid4(), (), line) == state
