"""The capability contracts the example company declares: what its modules ask
for, said to be this application's."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from dotmac_integration.capability_contracts import CHAT_COMMAND_SCHEMA
from dotmac_integration.capability_registry import CapabilityContract
from dotmac_integration.declared import declared_contracts


def contracts(modules: Iterable[Any] | None = None) -> list[CapabilityContract]:
    if modules is None:  # asked from outside: of the modules as composed
        from app.example.assembly import assembly

        modules = assembly.modules
    return declared_contracts("example", modules)


__all__ = ["CHAT_COMMAND_SCHEMA", "contracts"]
