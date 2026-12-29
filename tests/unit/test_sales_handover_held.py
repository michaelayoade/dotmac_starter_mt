"""A switched-off module's word about a sold line may only hold the order back:
its "done" ends nothing, and a line it charges is not invoiced in its place."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_sales import handover


def _maker(
    state: str = "", delivery: str = "", bills: bool = False, off: bool = False
) -> Any:
    target = SimpleNamespace(
        state=lambda *_: state,
        delivery=lambda *_: delivery,
        bills_itself=lambda *_: bills,
    )
    return SimpleNamespace(target=target, off=off)


def _installed(monkeypatch: pytest.MonkeyPatch, *makers: Any) -> None:
    monkeypatch.setattr(handover, "active_contributions", lambda _point: makers)
    monkeypatch.setattr(
        handover,
        "held_by",
        lambda _point, entry: "Subscriptions is switched off." if entry.off else "",
    )


def _line() -> Any:
    return SimpleNamespace(
        id=uuid4(), line_kind="service", catalogue_ref="x", status="open"
    )


@pytest.mark.parametrize(
    ("maker", "delivered"),
    [
        (_maker(state="done"), True),
        (_maker(state="done", off=True), False),
        (_maker(delivery="nothing"), True),
        (_maker(delivery="nothing", off=True), False),
        (_maker(state="open", off=True), False),
    ],
)
def test_a_module_that_is_off_never_completes_an_order(
    monkeypatch: pytest.MonkeyPatch, maker: Any, delivered: bool
) -> None:
    _installed(monkeypatch, maker)
    assert handover.delivered(None, uuid4(), [_line()]) is delivered


def test_a_line_a_switched_off_module_charges_waits_and_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _installed(monkeypatch, _maker(bills=True, off=True))
    assert handover.bills_itself(None, uuid4(), _line())
    assert (
        handover.billed_said(None, uuid4(), _line())
        == "Not taken: Subscriptions is switched off"
    )
