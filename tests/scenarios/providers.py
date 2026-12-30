"""A module away, as the one that asks it sees it. Switching a module itself
takes a restart, so these compose what the next start would.

``switched_off`` is the Modules page's choice: the kernel's registry, below the
asking module, so a point that is still asked while its giver is off stays
asked. ``without`` empties one asking module's own list, which is a module the
program never loaded: only for a point that is not asked while off."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from types import ModuleType
from typing import Any

from dotmac_kernel.contributions import install_contributions
from dotmac_kernel.testing.commands import planted


@contextmanager
def switched_off(*codes: str) -> Iterator[None]:
    from app.example.main import app as web

    registry = web.state.module_registry.contributions
    released = frozenset(web.state.assembly_spec.disabled_modules)
    install_contributions(registry, released | set(codes))
    try:
        yield
    finally:
        install_contributions(registry, released)


def without(asking: ModuleType, point: str) -> AbstractContextManager[Any]:
    held = asking.active_contributions
    return planted(
        asking,
        "active_contributions",
        lambda asked: () if asked == point else held(asked),
    )
