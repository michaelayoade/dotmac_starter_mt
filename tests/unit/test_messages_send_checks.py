"""A message a send check withdraws is not handed to a connection."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from dotmac_integration import messages
from dotmac_integration.retry import OutcomeStatus
from dotmac_kernel.delivery_dispatch import DispatchWithdrawn
from dotmac_kernel.testing.stand_ins import stand_in


def _withdrawn(*_args: object) -> None:
    raise DispatchWithdrawn("stale")


def test_a_withdrawn_message_is_not_expanded_for_sending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(messages, "load_for_sending", _withdrawn)
    prepared = SimpleNamespace(
        tenant_id=uuid.uuid4(),
        payload={"dispatch_id": str(uuid.uuid4())},
        asking=False,
    )

    outcome = messages.expand(None, prepared)

    assert outcome.status is OutcomeStatus.TERMINAL
    assert outcome.error_code == messages.WITHDRAWN


def test_a_withdrawn_message_gets_no_receipt(monkeypatch: pytest.MonkeyPatch) -> None:
    settled: list[object] = []
    monkeypatch.setattr(
        messages,
        "settle_dispatch",
        stand_in(messages.settle_dispatch, lambda *args: settled.append(args[-1])),
    )
    monkeypatch.setattr(messages, "record_receipt", _withdrawn)
    delivery = SimpleNamespace(
        tenant_id=uuid.uuid4(),
        payload_json={"dispatch_id": str(uuid.uuid4())},
        state="dead_letter",
    )
    outcome = SimpleNamespace(error_code=messages.WITHDRAWN)

    messages.record(None, delivery, outcome, connector_key="any")

    assert settled == [messages.DISPATCH_FAILED]
