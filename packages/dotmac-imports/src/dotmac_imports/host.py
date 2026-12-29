"""What the application says once about itself: ``imports.host``.

Imports brings the standard one (its link with files and durable timers). An
application that gives its own, under the code ``host``, replaces it; two of its
own refuse the start. With neither there is nowhere to keep a file and nothing
to carry a run forward, so such an application does not start.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Final
from uuid import UUID

from dotmac_files import StorageProvider, application_storage
from dotmac_kernel.contributions import ContributionError, active_contributions
from sqlalchemy.orm import Session

HOST_POINT: Final = "imports.host"
#: The code of the host imports brings.
STANDARD: Final = "standard"

#: Queue the work of one run in the caller's transaction:
#: (db, tenant_id, run_id). Returns the id of the queued work, where the
#: application's runner gives one.
StartWork = Callable[[Session, UUID, UUID], "UUID | None"]


@dataclass(frozen=True, slots=True)
class ImportHost:
    #: Where uploaded files are kept. None: where the application keeps files.
    storage: StorageProvider | None
    start: StartWork
    code: str = "host"

    def __post_init__(self) -> None:
        if self.code not in ("host", STANDARD):
            raise ContributionError("an application has one import host, `host`")


def _chosen(entries: tuple[object, ...]) -> ImportHost:
    if not entries:
        raise ContributionError(
            "imports needs a host: contribute ImportHost to 'imports.host'"
        )
    hosts = [entry for entry in entries if isinstance(entry, ImportHost)]
    host = next((h for h in hosts if h.code != STANDARD), hosts[0])
    if host.storage is None:
        host = replace(host, storage=application_storage())
    return host


def require_host(entries: tuple[object, ...]) -> None:
    _chosen(entries)


def the_host() -> ImportHost:
    return _chosen(active_contributions(HOST_POINT))


__all__ = [
    "HOST_POINT",
    "STANDARD",
    "ImportHost",
    "StartWork",
    "require_host",
    "the_host",
]
