"""An answer worked out before an action is pressed."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_kernel.action_preview import confirm_worked, worked_seal
from dotmac_kernel.lists import ListContext, Worked
from dotmac_kernel.money import Money, currency
from dotmac_kernel.web_surfaces import STAFF
from dotmac_staff_workspace import list_ops


def _ctx() -> ListContext:
    return ListContext(
        None,  # type: ignore[arg-type]
        uuid4(),
        None,
        "person",
        datetime(2030, 1, 1, tzinfo=UTC),
        audience=STAFF,
    )


def test_the_fingerprint_says_what_was_shown_and_what_was_typed() -> None:
    ctx = _ctx()
    shown = Worked(("Net",), (("10",),), (("Total XTS", Decimal(10)),))
    other = Worked(("Net",), (("11",),), (("Total XTS", Decimal(11)),))
    first = worked_seal(ctx, "credit", "1", {"amount": "10"}, shown)
    assert first == worked_seal(ctx, "credit", "1", {"amount": "10"}, shown)
    assert first != worked_seal(ctx, "credit", "1", {"amount": "10"}, other)
    assert first != worked_seal(ctx, "credit", "1", {"amount": "11"}, shown)


def test_confirming_outside_a_press_asks_nothing() -> None:
    confirm_worked()


def test_a_keystroke_only_ever_shows() -> None:
    def asked(header: dict[str, str], works_out: object) -> str | None:
        return list_ops._seal_for(
            SimpleNamespace(headers=header),  # type: ignore[arg-type]
            SimpleNamespace(works_out=works_out),
            "what-was-shown",
        )

    typing = {list_ops.WHILE_TYPING: "1"}
    assert asked({}, None) == "what-was-shown"
    assert asked(typing, print) == ""
    assert asked(typing, None) is None


def test_a_total_is_a_decimal_for_every_page() -> None:
    """D-2456: the pages format it as a number, and Money is none."""
    money = Money.of("25000", currency("NGN"))
    told: Any = (("Paid back NGN", money),)
    with pytest.raises(TypeError, match="'Paid back NGN' is a Money"):
        Worked((), (), told)
    label, amount = Worked((), (), (("Paid back NGN", money.amount),)).totals[0]
    assert f"{label}: {amount:,f}" == "Paid back NGN: 25,000.00"
