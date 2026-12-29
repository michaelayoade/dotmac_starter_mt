"""Whether a kind of message would be sent is the choice of its own connection."""

from __future__ import annotations

import uuid

import pytest
from dotmac_kernel import channels


def test_nothing_can_say_means_no(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(channels, "_SENDER", [])
    assert channels.would_send(None, uuid.uuid4(), "email", "report") is False


def test_the_kind_of_message_is_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(channels, "_SENDER", [])
    channels.install_sender(lambda db, tenant, code, kind: kind == "notice")
    tenant = uuid.uuid4()
    assert channels.would_send(None, tenant, "email", "notice") is True
    assert channels.would_send(None, tenant, "email", "report") is False
