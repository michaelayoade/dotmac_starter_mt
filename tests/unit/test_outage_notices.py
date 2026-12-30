"""One message a customer, however many services an outage touches."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_network_assurance import notices


def test_each_customer_is_told_once(monkeypatch) -> None:
    raised: list[str] = []
    monkeypatch.setattr(
        notices,
        "raise_notice",
        stand_in(
            notices.raise_notice,
            lambda db, tenant, type_, **given: raised.append(given["key"]),
        ),
    )
    customer = uuid4()
    incident = SimpleNamespace(id=uuid4(), summary="made up")

    notices.tell(
        None,
        tenant_id=uuid4(),
        incident=incident,
        customer_ids=[customer, customer],
        people=lambda db, tenant, found: [uuid4()],
        solved=False,
    )

    assert raised == [f"outage:{incident.id}:{customer}:open"]


@pytest.mark.parametrize(("made", "told"), [(0, False), (1, True)])
def test_only_a_message_that_was_made_is_told(monkeypatch, made, told) -> None:
    monkeypatch.setattr(
        notices, "raise_notice", stand_in(notices.raise_notice, lambda *a, **k: made)
    )
    monkeypatch.setattr(
        notices,
        "message_reason",
        stand_in(notices.message_reason, lambda *a: "opted_out"),
    )
    customer, why = uuid4(), {}
    said = notices.tell(
        None,
        tenant_id=uuid4(),
        incident=SimpleNamespace(id=uuid4(), summary="made up"),
        customer_ids=[customer],
        people=lambda db, tenant, found: [uuid4()],
        solved=False,
        why=why,
    )
    assert said == ({customer} if told else set())
    assert why == ({} if told else {customer: "opted_out"})
