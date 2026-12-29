"""What an application hands reporting, filled by the platform: one line.

``install_platform_exports(files)`` keeps files in the app's file storage and
reads a queued file's rows in one read-only snapshot of the app's database. The
app also registers :func:`~dotmac_reporting.emailing.export_attachment` among
its attachment resolvers, so that a person can e-mail a file to somebody outside.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

from dotmac_files import StorageProvider
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.session_runtime import resolve_database_runtime
from sqlalchemy.orm import Session

from dotmac_reporting.contracts import ReportEvent
from dotmac_reporting.exports import (
    ExportPorts,
    export_ports_installed,
    install_export_ports,
)

logger = logging.getLogger(__name__)


class LoggedEvents:
    def emit(self, db: Session, scope: TenantScope, event: ReportEvent) -> None:
        logger.info("reporting event %s", event.event_type)


@contextmanager
def _snapshot(tenant_id: UUID) -> Iterator[Session]:
    runtime = resolve_database_runtime()
    with runtime.readonly_session() as db, runtime.tenant_scope(db, tenant_id):
        yield db


def install_platform_exports(
    files: StorageProvider, *, background: bool = True
) -> None:
    """``background``: the app runs tasks."""
    install_export_ports(
        ExportPorts(
            files, events=LoggedEvents(), snapshot=_snapshot, background=background
        )
    )


__all__ = [
    "LoggedEvents",
    "install_platform_exports",
]
