"""An inbox with no outside connections: the module names no integrator, and a
reply that needs a channel is refused in words."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from dotmac_inbox.screens import commands, ports
from dotmac_inbox.screens.manifest import module
from dotmac_integration.flows import CALLBACK_POINT


def test_the_inbox_itself_names_no_integrator() -> None:
    assert "integration" not in module.dependencies
    assert all(c.point != CALLBACK_POINT for c in module.contributions)


def test_composed_with_channels_it_takes_their_messages() -> None:
    from dotmac_inbox.integrator import with_channels

    held = ports.channel_port()
    try:
        joined = with_channels(module)
        assert "integration" in joined.dependencies
        assert any(c.point == CALLBACK_POINT for c in joined.contributions)
    finally:
        ports.install_channel_port(held)


def test_a_reply_that_needs_a_channel_says_none_is_connected() -> None:
    held = ports.channel_port()
    ports.install_channel_port(None)
    try:
        row = SimpleNamespace(contact="someone@example.org", channel="email")
        assert commands.why_not(None, uuid4(), row, None) == "no_channel"
        assert commands.REFUSED["no_channel"].default == "No channel is connected."
    finally:
        ports.install_channel_port(held)


def test_nothing_is_sent_from_what_staff_wrote_by_hand() -> None:
    row = SimpleNamespace(contact=None, channel="manual")
    assert commands.why_not(None, uuid4(), row, None) == "by_hand"
