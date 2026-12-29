"""A connection is retired only once nothing needs it (D-656)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_integration import connections, uses


def test_retiring_is_refused_while_needed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(connections, "lock", lambda db, one: None)
    monkeypatch.setattr(uses, "of", lambda *a: [uses.Use("messages waiting", 2)])
    installation = SimpleNamespace(state="disabled", tenant_id=uuid4(), id=uuid4())
    with pytest.raises(connections.ConnectionRefused) as refused:
        connections.retire(None, installation, actor_party_id=uuid4())
    assert "2 messages waiting" in refused.value.errors["retire"]
    assert installation.state == "disabled"
