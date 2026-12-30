"""The block every application begins with: signing in, users and rights,
settings, history, files and jobs.

What each is there for: ``staff_workspace`` the pages, sign-in and rights;
``settings_admin`` the settings pages; ``audit_history`` who did what;
``brand_profiles`` the company's name and details; ``durable_timers`` the job
runner; ``files`` uploads; ``records`` the recycle bin and what is kept.
"""

from __future__ import annotations

from typing import Final

import dotmac_brand_profiles
import dotmac_files
import dotmac_records
import dotmac_settings_admin
import dotmac_settings_admin.history
import dotmac_staff_workspace
from dotmac_durable_timers.manifest import module as durable_timers
from dotmac_kernel.prerequisites import TENANT_RECORD_FILES_V1, PrerequisiteBinding

from app.frame.application import Block

BASE: Final = Block(
    "sign-in and settings",
    modules=(
        dotmac_staff_workspace.module,
        dotmac_settings_admin.module,
        dotmac_settings_admin.history.module,
        dotmac_brand_profiles.module,
        durable_timers,
        dotmac_files.module,
        dotmac_records.module,
    ),
    roles=("staff", "admin", "auditor"),
    promises=(
        PrerequisiteBinding(
            prerequisite=TENANT_RECORD_FILES_V1.name,
            provider_revision="fi_0008_record_files",
            provider_owner="files",
        ),
    ),
)

__all__ = ["BASE"]
