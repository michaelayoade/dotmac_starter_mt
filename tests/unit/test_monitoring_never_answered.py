"""A device that never answered is a matter of its setup, not an outage."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from dotmac_network_observability import collector


def test_a_device_that_never_answered_raises_nothing(monkeypatch) -> None:
    made: list[str] = []
    monkeypatch.setattr(collector, "_rates", lambda *a, **k: made.append("read"))
    device = SimpleNamespace(id=uuid4(), reachable=None, trouble=None, never_since=None)
    collector.keep(None, tenant_id=uuid4(), device=device, readings={}, now=1)
    collector.keep(None, tenant_id=uuid4(), device=device, readings={}, now=2)
    assert device.trouble == collector.NEVER_ANSWERED
    assert device.never_since == 1
    assert device.reachable is None and made == []
