"""Nothing is erased until a period is chosen."""

from __future__ import annotations

import uuid

import pytest
from dotmac_integration import messages
from dotmac_kernel.testing.stand_ins import stand_in


def test_nothing_is_erased_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(messages, "resolve", lambda *a, **k: 0)
    monkeypatch.setattr(
        messages, "expire_secrets", stand_in(messages.expire_secrets, lambda *a, **k: 0)
    )
    monkeypatch.setattr(
        messages,
        "redact_dispatches",
        stand_in(messages.redact_dispatches, lambda *a, **k: pytest.fail("erased")),
    )

    assert messages.erase_old(None, uuid.uuid4()) == 0
