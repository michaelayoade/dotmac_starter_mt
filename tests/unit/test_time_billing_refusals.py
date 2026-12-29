"""What billing refuses a time draft with reaches the person in its words."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import invoice_draft
from dotmac_billing.errors import BillingRuleViolation
from dotmac_kernel.lists import ActionRefused, FieldErrors
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_projects import TimeBill, TimeLine

from app.example import time_billing

_SENTENCE = "Quantity times price is not exact in this currency"
_NEXT = "Send the hours back and correct them, or mark these hours billed elsewhere."


def _line(hours: str, rate: str) -> TimeLine:
    day = date(2026, 6, 1)
    return TimeLine("Time", Decimal(hours), Decimal(rate), day, day)


def _asked(*lines: TimeLine) -> TimeBill:
    return TimeBill(uuid4(), "USD", "standard", lines)


@pytest.mark.parametrize(
    "refused",
    [
        ActionRefused(invoice_draft.NOT_EXACT),
        FieldErrors({"price": invoice_draft.NOT_EXACT}),
        BillingRuleViolation("draft_refused", _SENTENCE),
    ],
)
def test_the_draft_road_keeps_billings_sentence_and_names_the_rate(
    monkeypatch: pytest.MonkeyPatch, refused: Exception
) -> None:
    def refuse(*args: object, **kwargs: object) -> None:
        refused.line_number = 2  # as `new_draft` says it
        raise refused

    monkeypatch.setattr(
        time_billing, "new_draft", stand_in(time_billing.new_draft, refuse)
    )
    found = SimpleNamespace(all=lambda: [uuid4()])
    ctx = SimpleNamespace(
        tenant_id=uuid4(), db=SimpleNamespace(scalars=lambda query: found)
    )
    asked = _asked(_line("1", "10"), _line("0.33", "10.01"))
    with pytest.raises(ActionRefused) as said:
        time_billing._draft(ctx, asked)
    assert said.value.word is not None
    assert said.value.word.default == (
        f"{_SENTENCE} (the 0.33 h at USD 10.01). {_NEXT}"
    )


def test_one_rate_needs_no_naming() -> None:
    refused = BillingRuleViolation("draft_refused", _SENTENCE)
    refused.line_number = 1
    said = time_billing._refused(refused, _asked(_line("1", "10"))).word
    assert said is not None and said.default == f"{_SENTENCE}. {_NEXT}"
