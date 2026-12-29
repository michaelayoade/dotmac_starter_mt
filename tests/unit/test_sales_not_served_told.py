"""An order whose quote has no lead is told of like any other: nobody owns it,
so the roles hear. Written new, not run.
"""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_sales import messages


def test_a_quote_without_a_lead_ends_in_no_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[dict] = []
    monkeypatch.setattr(
        messages,
        "raise_notice",
        stand_in(messages.raise_notice, lambda *a, **k: sent.append(k)),
    )
    monkeypatch.setattr(messages, "_unowned_roles", lambda db, t, owner: ("sales",))
    order = SimpleNamespace(
        id=uuid4(), number="SO-1", quote=SimpleNamespace(lead_id=None)
    )
    messages.order_not_served(None, uuid4(), order)
    (only,) = sent
    assert only["audiences"] == {"owner": ()} and only["roles"] == ("sales",)
