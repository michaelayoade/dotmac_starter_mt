"""Which revision supplies each database promise the ERP's modules ask for.

This installation's own answers (``dotmac_kernel.prerequisites`` explains them):
the kernel's lineage gives most, People and Files the rest. A line is never
changed once a revision that uses it is released: databases that hold the
revision would skip what the new provider adds. Add a new promise instead.
"""

from __future__ import annotations

from typing import Final

from dotmac_kernel.prerequisites import (
    KERNEL_LINEAGE_BINDINGS,
    TENANT_RECORD_FILES_V1,
    PrerequisiteBinding,
)
from dotmac_people.prerequisites import (
    STAFF_DEPARTMENT_CATALOG_V1,
    STAFF_DIRECTORY_CATALOG_V1,
)

ERP_PREREQUISITE_BINDINGS: Final[tuple[PrerequisiteBinding, ...]] = (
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
        prerequisite=TENANT_RECORD_FILES_V1.name,
        provider_revision="fi_0008_record_files",
        provider_owner="files",
    ),
)

__all__ = ["ERP_PREREQUISITE_BINDINGS"]
