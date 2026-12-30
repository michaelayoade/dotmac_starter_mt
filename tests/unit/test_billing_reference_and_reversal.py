"""A reference used once by hand; reversals keep exact arithmetic."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import money_buttons, service
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.money import Currency, Money
from dotmac_kernel.testing.stand_ins import stand_in

_NGN = Currency("NGN", 2)


def test_a_reference_already_used_is_refused_and_nothing_booked(monkeypatch) -> None:
    booked: list[object] = []
    monkeypatch.setattr(
        money_buttons, "_lock", stand_in(money_buttons._lock, lambda *a: None)
    )
    monkeypatch.setattr(money_buttons, "confirm_worked", lambda: None)
    monkeypatch.setattr(
        money_buttons,
        "_payment_asked",
        stand_in(
            money_buttons._payment_asked,
            lambda *a: (SimpleNamespace(id=uuid4()), Money.of("10", _NGN), None),
        ),
    )
    monkeypatch.setattr(
        money_buttons,
        "_used_by",
        stand_in(money_buttons._used_by, lambda *a: "10.00 NGN, earlier"),
    )
    monkeypatch.setattr(
        money_buttons, "_run", stand_in(money_buttons._run, lambda *a: booked.append(a))
    )

    with pytest.raises(ActionRefused):
        money_buttons._record_payment(
            SimpleNamespace(), uuid4(), {"reference": "TRF-1"}
        )

    assert booked == []


@pytest.mark.parametrize("name", ["_reverse_group", "_post_group"])
def test_bookings_run_with_exact_arithmetic(name) -> None:
    """The exact-arithmetic wrapper once slid onto a helper placed above
    ``_reverse_group``: every reversal then rounded by the caller's context."""
    function = getattr(service, name)
    assert function.__wrapped__.__name__ == name
