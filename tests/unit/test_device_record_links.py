"""The record of a network device offers only what runs and what the person
may do."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_network_inventory import device_links


@pytest.mark.parametrize(
    ("running", "right"), [(False, True), (True, False), (True, True)]
)
def test_offered_only_with_the_module_and_the_right(
    monkeypatch, running, right
) -> None:
    other = object() if running else None
    monkeypatch.setattr(device_links, "_other", lambda point: other)
    ctx = SimpleNamespace(can=lambda permission: right)
    offered = device_links._offered(device_links.WATCH, "a.right")(ctx)
    assert offered is (running and right)
    if not offered:
        press = device_links._act(device_links.WATCH, "a.right", lambda *a: None)
        with pytest.raises(ActionRefused):
            press(ctx, uuid4(), {})
