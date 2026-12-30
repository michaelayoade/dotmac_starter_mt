"""A design is drawn for a record chosen from a list; a typed one is refused."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_fiber_plant import installs
from dotmac_kernel.lists import ActionRefused


def test_only_what_is_offered_is_taken(monkeypatch):
    offered = (("building_request:made-up", "Made-up street"),)
    monkeypatch.setattr(installs, "_offered", lambda ctx: offered)
    ctx = SimpleNamespace()
    chosen = {"made_for": "building_request:made-up"}
    assert installs._made_for(ctx, chosen) == offered[0]
    assert installs._made_for(ctx, {}) == ("", "")
    with pytest.raises(ActionRefused):
        installs._made_for(ctx, {"made_for": "building_request:other"})
