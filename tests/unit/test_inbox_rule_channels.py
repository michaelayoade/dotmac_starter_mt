"""A routing rule names a channel of a connection that is set up. Stand-ins.
Not yet run."""

from types import SimpleNamespace
from uuid import uuid4

from dotmac_inbox_operations import channel_choice


def test_only_set_up_channels_and_the_inbox_own_are_offered(monkeypatch) -> None:
    sms = SimpleNamespace(channel=SimpleNamespace(code="sms", name="SMS"))
    monkeypatch.setattr(channel_choice.channels, "connections_known", lambda: True)
    monkeypatch.setattr(channel_choice.channels, "offered", lambda *a: [sms])
    found = channel_choice.offered(None, uuid4())
    assert list(found) == ["sms", "webchat", "manual"]
