"""The "renewed" message is worked out again before it goes. Written, not run."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import dotmac_subscriptions.stop_warnings as said
import pytest
from dotmac_kernel.testing.stand_ins import stand_in

ACCOUNT, CUSTOMER = uuid4(), uuid4()
ENDED, UNTIL = date(2027, 1, 31), date(2027, 2, 28)


def _contract(name: str) -> SimpleNamespace:
    return SimpleNamespace(
        billing_account_id=ACCOUNT,
        customer_id=CUSTOMER,
        service_number=name,
        description="",
    )


@pytest.mark.parametrize(
    ("now_named", "why"),
    [
        (["SVC-1"], None),
        (["SVC-1", "SVC-2"], "what it says has changed"),
        ([], "no longer so"),
    ],
)
def test_the_names_are_worked_out_again(monkeypatch, now_named, why) -> None:
    monkeypatch.setattr(said, "resolve_value", lambda *a, **k: 3)
    monkeypatch.setattr(
        said,
        "_after_due",
        stand_in(
            said._after_due,
            lambda *a: [(_contract(name), ENDED, UNTIL) for name in now_named],
        ),
    )
    base = said._key(f"renewed.{ENDED}", ACCOUNT, UNTIL, CUSTOMER)
    key = f"{base}:{said._renewed_print(['SVC-1'], UNTIL)}"
    assert said._still_renewed(None, uuid4(), key) == why
