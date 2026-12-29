"""A live call needs a chosen connection, and only named passwords are readable."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from dotmac_integration import checks, handshake, live


def test_nothing_chosen_is_not_connected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(checks, "_serving", lambda *a, **k: None)

    with pytest.raises(live.NotConnected):
        live.live_client(None, uuid.uuid4(), live.SIGN_IN)


def test_only_the_named_passwords_are_web_readable() -> None:
    plugin = SimpleNamespace(handshake_secrets=("token",), live_secrets=("secret",))

    assert handshake.web_readable(plugin) == ("token", "secret")
    assert handshake.web_readable(SimpleNamespace()) == ()
