"""Whether the standard setup is in place in this process."""

from __future__ import annotations

from typing import Any

#: The flow, once every part of it is connected. Empty: none.
INSTALLED: list[Any] = []

#: What was asked for, so a setup that stopped half way can be finished.
ASKED: list[Any] = []

__all__ = ["ASKED", "INSTALLED"]
