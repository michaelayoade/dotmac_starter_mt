"""A factory reset confirmed for one customer is not run on another."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_network_control import acts


def test_another_holder_is_refused(monkeypatch) -> None:
    access = SimpleNamespace(id=uuid4(), account_id=uuid4())
    monkeypatch.setattr(acts, "access_of", lambda ctx, access_id: access)
    monkeypatch.setattr(acts, "partner", lambda point: None)
    ctx = SimpleNamespace(can=lambda right: True)

    with pytest.raises(ActionRefused):
        acts.restart(
            ctx, access.id, "factory_reset", {"customer": str(uuid4()), "why": "x"}
        )
