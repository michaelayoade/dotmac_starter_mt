"""A public probe: a route with no sign-in that says only well or not well.

A module declares one (`ModuleManifest.public_probes`) with the reason it must be
open. It supplies a function that takes nothing and returns whether all is well.
The kernel builds the route, so it is a GET, reads nothing from the request, and
answers `{"status": "ok"}` (200) or `{"status": "failed"}` (503): no names, no
versions and no causes. The check must change nothing.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

_PATH = re.compile(r"/health/[a-z0-9_-]{1,40}(?:/[a-z0-9_-]{1,40})?")


@dataclass(frozen=True, slots=True)
class PublicProbe:
    path: str
    reason: str
    check: Callable[[], object]

    def __post_init__(self) -> None:
        if not _PATH.fullmatch(self.path):
            raise ValueError("a public probe lives at a fixed path under /health/")
        if not self.reason.strip():
            raise ValueError(f"public probe {self.path!r} states no reason")


_CHECK_NAME = re.compile(r"[a-z][a-z0-9_.]{0,39}")


@dataclass(frozen=True, slots=True)
class ReadinessCheck:
    """A check that must pass before an app with this module takes traffic
    (`ModuleManifest.readiness_checks`)."""

    name: str
    check: Callable[[], object]

    def __post_init__(self) -> None:
        if not _CHECK_NAME.fullmatch(self.name):
            raise ValueError("a check name is a short lower-case word")


def columns_readable(*models: Any, on: str = "app") -> Callable[[], bool]:
    """A check that every mapped column of `models` can be read, asking for no
    rows: a renamed or missing column or grant fails it, an added column does
    not. `on` is the connection the code uses: `app` or `platform`."""
    if on not in ("app", "platform") or not models:
        raise ValueError("name models and the connection: app or platform")

    def check() -> bool:
        from sqlalchemy import false, select

        from dotmac_kernel.session_runtime import resolve_database_runtime

        runtime = resolve_database_runtime()
        engine = runtime.engine if on == "app" else runtime.platform_engine
        with engine.connect() as connection:
            for model in models:
                connection.execute(select(model.__table__).where(false()))
        return True

    return check


__all__ = [
    "PublicProbe",
    "ReadinessCheck",
    "columns_readable",
]
