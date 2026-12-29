"""This assembly's answers to "which revision supplies that effect?".

A module lineage declares the database effects it needs
(`ModuleManifest.requires`, `dotmac_kernel.prerequisites`). It never names a
foreign revision, because the answer differs per assembly. This file is where
THIS assembly answers. It is the same decision as `alembic.ini`'s
`version_locations` — which lineages are composed, and which of their revisions
supply the shared effects — and lives in the assembly package rather than beside
`alembic.ini` only because `alembic` is the installed distribution's name.

The reference assembly runs the kernel lineage, so both answers are kernel
`0001`. That is not the interesting case — the point of the indirection is that
ERP, which hosts `public.tenants` in its own lineage and structurally cannot run
kernel `0001`, writes a different file here and installs the same modules.

Binding is not belief: `require_prerequisites` re-proves each effect against the
live catalog before the requiring migration runs, and the order canary requires
the named revision to be present in `alembic_version`. A wrong entry here fails
at `alembic upgrade`, before any DDL.

A line here is never changed once a revision that uses it is in a released set:
databases that hold the revision would skip what the new provider adds. Add a new
prerequisite name instead. `app/revision_dependencies.json` records what every
revision waits for, and `tests/unit/test_revision_dependencies.py` compares.
"""

from __future__ import annotations

from typing import Final

from dotmac_approvals.prerequisites import APPROVAL_PROCESSES_V1
from dotmac_customers.prerequisites import CUSTOMER_CATALOG_V1
from dotmac_forms.prerequisites import QUESTIONNAIRES_V1
from dotmac_kernel.prerequisites import (
    KERNEL_LINEAGE_BINDINGS,
    TENANT_RECORD_FILES_V1,
    PrerequisiteBinding,
)
from dotmac_people.prerequisites import (
    STAFF_DEPARTMENT_CATALOG_V1,
    STAFF_DIRECTORY_CATALOG_V1,
)

#: The kernel's own lineage supplies most of it (`KERNEL_LINEAGE_BINDINGS`); the
#: rest comes from the modules' lineages composed here.
ASSEMBLY_PREREQUISITE_BINDINGS: Final[tuple[PrerequisiteBinding, ...]] = (
    *KERNEL_LINEAGE_BINDINGS,
    PrerequisiteBinding(
        prerequisite=STAFF_DIRECTORY_CATALOG_V1.name,
        provider_revision="pe_0001_people_directory",
        provider_owner="people",
    ),
    PrerequisiteBinding(
        prerequisite=STAFF_DEPARTMENT_CATALOG_V1.name,
        provider_revision="pe_0001_people_directory",
        provider_owner="people",
    ),
    PrerequisiteBinding(
        prerequisite=CUSTOMER_CATALOG_V1.name,
        provider_revision="cu_0005_party_contacts_addresses",
        provider_owner="customers",
    ),
    PrerequisiteBinding(
        prerequisite=APPROVAL_PROCESSES_V1.name,
        provider_revision="ap_0006_processes",
        provider_owner="approvals",
    ),
    PrerequisiteBinding(
        prerequisite=QUESTIONNAIRES_V1.name,
        provider_revision="fm_0001_forms",
        provider_owner="forms",
    ),
    PrerequisiteBinding(
        prerequisite=TENANT_RECORD_FILES_V1.name,
        provider_revision="fi_0008_record_files",
        provider_owner="files",
    ),
)

__all__ = ["ASSEMBLY_PREREQUISITE_BINDINGS"]
