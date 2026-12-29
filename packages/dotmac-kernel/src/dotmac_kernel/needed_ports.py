"""What a module needs the application to hand it, checked when the app starts.

A module says so where it keeps the port::

    needs_port("reporting", "report ports", lambda: _PORTS is not None)

An application that composes the module and installs nothing does not start,
unless the module said the port may stay empty.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

_NEEDS: dict[tuple[str, str], Callable[[], bool]] = {}


class PortNotFilled(RuntimeError):
    """A composed module's port that nobody fills."""


def needs_port(
    module: str, name: str, filled: Callable[[], bool], *, optional: bool = False
) -> None:
    if optional:
        _NEEDS.pop((module, name), None)
    else:
        _NEEDS[(module, name)] = filled


def check_ports(modules: Iterable[str]) -> None:
    """Refuse to start while one of these modules waits for a port."""
    composed = set(modules)
    empty = sorted(
        f"{module}: {name}"
        for (module, name), filled in _NEEDS.items()
        if module in composed and not filled()
    )
    if empty:
        raise PortNotFilled("the application installs nothing for " + "; ".join(empty))


__all__ = ["PortNotFilled", "check_ports", "needs_port"]
