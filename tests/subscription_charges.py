"""Stand in for a name of the subscriptions' charges in every module that looks
it up: `charges` (the name the others read), `rows` and `charged.charges`."""

from __future__ import annotations

from typing import Any

import pytest
from dotmac_subscriptions import charges, rows
from dotmac_subscriptions.charged import charges as charged

_MODULES = (charges, rows, charged)


def patch_charges(
    monkeypatch: pytest.MonkeyPatch, name: str, value: Any, *, raising: bool = True
) -> None:
    held = [module for module in _MODULES if hasattr(module, name)]
    if not held and raising:
        raise AttributeError(f"charges has no {name!r}")
    for module in held or _MODULES[:1]:
        monkeypatch.setattr(module, name, value, raising=raising)
