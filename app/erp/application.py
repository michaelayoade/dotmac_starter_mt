"""What the ERP holds, block by block. This is the one place a block is added.

After a change: ``python -m app.frame.migrations app.erp`` writes ``alembic.ini``
again. The application does not load with an ini that names other folders.

First start, on the server: the deploy engine makes the database, its logins and
the keys, runs the upgrade and starts the three programs of its description
(``app.frame.description``); then once ``dotmac-deploy app first-admin`` with
``--assembly app.erp.assembly:assembly``.
"""

from __future__ import annotations

from typing import Final

from dotmac_kernel.prerequisites import PrerequisiteBinding
from dotmac_people.manifest import module as people
from dotmac_people.party_people import module as people_party
from dotmac_people.people_leaver import module as staff_people
from dotmac_people.prerequisites import (
    STAFF_DEPARTMENT_CATALOG_V1,
    STAFF_DIRECTORY_CATALOG_V1,
)
from dotmac_template_studio.manifest import module as template_studio

from app.frame.application import Application, Block
from app.frame.blocks import BASE
from app.frame.company import COMPANY

STAFF: Final = Block(
    "company and staff",
    # Template Studio makes the notices: without it none is made.
    modules=(people, people_party, staff_people, template_studio),
    roles=("hr_officer", "hr_manager", "team_lead"),
    promises=tuple(
        PrerequisiteBinding(
            prerequisite=promise.name,
            provider_revision="pe_0001_people_directory",
            provider_owner="people",
        )
        for promise in (STAFF_DIRECTORY_CATALOG_V1, STAFF_DEPARTMENT_CATALOG_V1)
    ),
)

APPLICATION: Final = Application(
    package="app.erp",
    name="dotmac_erp",
    title="ERP",
    blocks=(BASE, COMPANY, STAFF),
    # mail, and reading another Dotmac application
    connectors=("dotmac-connector-smtp", "dotmac-connector-app-feed"),
    backup_line="erp-primary-7c20e4d9",
)

__all__ = ["APPLICATION"]
