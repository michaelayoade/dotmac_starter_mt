"""What a module's step needs to change a kept approval process of its own.

The application binds ``approval_processes.v1`` to ``ap_0006_processes``.
"""

from __future__ import annotations

from typing import Final

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import register_verifier
from dotmac_kernel.prerequisites import PrerequisiteSpec, register_prerequisites
from sqlalchemy.engine import Connection

APPROVAL_PROCESSES_V1: Final = PrerequisiteSpec(
    name="approval_processes.v1",
    summary=(
        "mod_approvals.process_definitions with one row per tenant, process and "
        "version, its document and when it was published."
    ),
    owner="approvals",
)
_NEEDED: Final[dict[str, set[str]]] = {
    "process_definitions": {
        "id",
        "tenant_id",
        "process_code",
        "version",
        "document",
        "created_by",
        "published_at",
    },
}


def verify_approval_processes(bind: Connection) -> None:
    if bind.dialect.name != "postgresql":
        return
    inspector = sa.inspect(bind)
    for table, needed in _NEEDED.items():
        held = (
            {
                one["name"]
                for one in inspector.get_columns(table, schema="mod_approvals")
            }
            if inspector.has_table(table, schema="mod_approvals")
            else set()
        )
        if missing := sorted(needed - held):
            raise RuntimeError(
                f"approval_processes.v1: mod_approvals.{table} is without "
                + ", ".join(missing)
            )


register_prerequisites([APPROVAL_PROCESSES_V1])
register_verifier(APPROVAL_PROCESSES_V1.name, verify_approval_processes)

__all__ = ["APPROVAL_PROCESSES_V1", "verify_approval_processes"]
