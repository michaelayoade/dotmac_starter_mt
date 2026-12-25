"""The dedicated-environment guard.

This distribution declares ONE `dotmac_deployment_foundation.execution_bindings`
entry point. Foundation discovery refuses every deploy dispatch when two
distributions declare that group, so installing this package into an agent's
environment (which already carries its assembly's bindings) would take that
agent's deploys down; discovery would name both and refuse.

Two guards hold that line:

* `tests/architecture/test_recovery_postgres_isolation.py` (repository CI) pins
  that no other manifest here depends on this distribution;
* `require_dedicated_environment` (here, at run time) makes this package's own
  commands refuse to run in an environment where ANOTHER distribution declares
  the group, so the mistake is caught from this side too.
"""

from __future__ import annotations

import importlib.metadata
from collections.abc import Iterable
from typing import Any, Final

from dotmac_deployment_foundation.execution_bindings import ENTRY_POINT_GROUP

from . import errors

__all__ = ["DISTRIBUTION", "foreign_declarers", "require_dedicated_environment"]

DISTRIBUTION: Final = "dotmac-recovery-postgres"


def foreign_declarers(*, entries: Iterable[Any] | None = None) -> tuple[str, ...]:
    """Distributions OTHER than this one that declare the bindings group."""
    declared = (
        list(entries)
        if entries is not None
        else list(importlib.metadata.entry_points(group=ENTRY_POINT_GROUP))
    )
    names = set()
    for entry in declared:
        dist = getattr(entry, "dist", None)
        name = str(getattr(dist, "name", "") or "<unknown distribution>")
        if name.replace("_", "-").lower() != DISTRIBUTION:
            names.add(name)
    return tuple(sorted(names))


def require_dedicated_environment(*, entries: Iterable[Any] | None = None) -> None:
    foreign = foreign_declarers(entries=entries)
    if foreign:
        raise errors.refuse(
            errors.ENVIRONMENT_NOT_DEDICATED,
            f"{', '.join(foreign)} also declare(s) execution bindings in this "
            "environment. This package installs only into a dedicated rehearsal "
            "environment: a second bindings distribution makes Foundation "
            "discovery refuse every deploy dispatch",
        )
