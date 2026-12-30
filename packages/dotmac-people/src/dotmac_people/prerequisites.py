"""What another module needs to have a key to a department.

A module says ``link_outside("people", "staff_department", ...,
prerequisite="staff_department_catalog.v1")``: its column holds the
department's ``id`` and its key is ``(tenant_id, column)`` to
``mod_people.departments (tenant_id, id)``. The application binds
``staff_department_catalog.v1`` to ``pe_0001_people_directory``.
"""

from __future__ import annotations

from typing import Final

import sqlalchemy as sa
from dotmac_kernel.migrations.verify import register_verifier
from dotmac_kernel.prerequisites import PrerequisiteSpec, register_prerequisites
from sqlalchemy.engine import Connection

STAFF_DEPARTMENT_CATALOG_V1: Final = PrerequisiteSpec(
    name="staff_department_catalog.v1",
    summary=(
        "mod_people.departments with id and tenant_id and a unique identity on "
        "(tenant_id, id), under forced row-level security."
    ),
    owner="people",
)


def verify_staff_department_catalog(bind: Connection) -> None:
    if bind.dialect.name != "postgresql":
        return
    inspector = sa.inspect(bind)
    keys = (
        inspector.get_unique_constraints("departments", schema="mod_people")
        if inspector.has_table("departments", schema="mod_people")
        else []
    )
    if not any(k["column_names"] == ["tenant_id", "id"] for k in keys):
        raise RuntimeError(
            "staff_department_catalog.v1: mod_people.departments has no unique "
            "identity on (tenant_id, id)"
        )


STAFF_DIRECTORY_CATALOG_V1: Final = PrerequisiteSpec(
    name="staff_directory_catalog.v1",
    summary=(
        "mod_people.employees and mod_people.designations with id and tenant_id "
        "and a unique identity on (tenant_id, id), under forced row-level security."
    ),
    owner="people",
)


def verify_staff_directory_catalog(bind: Connection) -> None:
    if bind.dialect.name != "postgresql":
        return
    inspector = sa.inspect(bind)
    for table in ("employees", "designations"):
        keys = (
            inspector.get_unique_constraints(table, schema="mod_people")
            if inspector.has_table(table, schema="mod_people")
            else []
        )
        if not any(k["column_names"] == ["tenant_id", "id"] for k in keys):
            raise RuntimeError(
                f"staff_directory_catalog.v1: mod_people.{table} has no unique "
                "identity on (tenant_id, id)"
            )


register_prerequisites([STAFF_DEPARTMENT_CATALOG_V1, STAFF_DIRECTORY_CATALOG_V1])
register_verifier(STAFF_DEPARTMENT_CATALOG_V1.name, verify_staff_department_catalog)
register_verifier(STAFF_DIRECTORY_CATALOG_V1.name, verify_staff_directory_catalog)

__all__ = [
    "STAFF_DEPARTMENT_CATALOG_V1",
    "STAFF_DIRECTORY_CATALOG_V1",
    "verify_staff_department_catalog",
    "verify_staff_directory_catalog",
]
