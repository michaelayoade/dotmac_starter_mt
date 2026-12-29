"""A service set to end, and one no longer so, is said to the customer and to
the staff roles named.

Not run: testing is off."""

from __future__ import annotations

import uuid
from datetime import date
from types import SimpleNamespace

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_subscriptions import end_notices, stop_warnings


@pytest.mark.parametrize(
    ("planned", "codes"),
    [
        (True, ["subscriptions.end_planned", "subscriptions.end_planned_staff"]),
        (False, ["subscriptions.end_withdrawn", "subscriptions.end_withdrawn_staff"]),
    ],
)
def test_both_are_told(monkeypatch, planned: bool, codes: list[str]) -> None:
    told: list = []
    monkeypatch.setattr(
        end_notices,
        "raise_notice",
        stand_in(
            end_notices.raise_notice,
            lambda db, tenant, notice, **said: told.append((notice.code, said)),
        ),
    )
    monkeypatch.setattr(end_notices, "resolve_value", lambda *a, **k: "admin, desk")
    monkeypatch.setattr(stop_warnings, "_PEOPLE", [lambda *a: [uuid.uuid4()]])
    monkeypatch.setattr(end_notices, "_DEVICE", [lambda *a: "We will fetch it."])
    contract = SimpleNamespace(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        customer_id=uuid.uuid4(),
        service_number="SVC-1",
        description="",
        planned_on=date(2027, 1, 31),
    )
    end_notices.end_changed(None, contract, planned)
    assert [code for code, _ in told] == codes
    assert told[1][1]["roles"] == ("admin", "desk")
    if planned:
        assert told[0][1]["values"]["last_day"] == "31 January 2027"
        assert told[0][1]["values"]["device"] == "We will fetch it."
