"""Deployment Control's `ModuleManifest`.

Must match `DEPLOYMENT_CONTROL_MIGRATION_OWNER` in the kernel ledger.

Platform plane only: a module that decides what a fleet should run cannot live
inside one of the deployments it decides about. `tables=()` is a declaration
(ADR-0023).

The idempotency ledger and the platform audit log are written at request time,
so both are declared prerequisites.
"""

from __future__ import annotations

from dataclasses import fields
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _distribution_version
from typing import Any

from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.open_pages import OpenPage
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import IDEMPOTENCY_LEDGER_V1, PLATFORM_AUDIT_LOG_V1
from dotmac_kernel.wording import audit_words

from dotmac_deployment_control.agent import router as agent_router
from dotmac_deployment_control.database_catalog import database_catalog
from dotmac_deployment_control.facts import PUBLISHED_EVENT_TYPES
from dotmac_deployment_control.health import (
    ORDERS_TITLE,
    SECTIONS,
    SERVERS_TITLE,
    SIGNED_TITLE,
    SIGNER_TITLE,
)
from dotmac_deployment_control.models import RETIRED_PLATFORM_TABLES
from dotmac_deployment_control.settings import DOMAIN
from dotmac_deployment_control.web import DEPLOYMENT_CONTROL_SURFACE

#: What the change history calls this module's entries.
_AUDIT_WORDS = audit_words(
    {
        "deployment.target.changed": "Target changed",
        "deployment.server.changed": "Server changed",
        "deployment.deployment.changed": "Deployment changed",
        "deployment.setup.changed": "Control plane setup changed",
        "deployment_target": "Deployment target",
        "deployment_server": "Server",
        "deployment": "Deployment",
    }
)

#: The installed distribution's version, derived rather than declared.
try:  # pragma: no cover - the artifact canary exercises this, not the tree
    _INSTALLED_VERSION = _distribution_version("dotmac-deployment-control")
except PackageNotFoundError:  # pragma: no cover
    _INSTALLED_VERSION = "0.0.0+not-installed"


def _permission(
    code: str, description: str, *, sensitive: bool = False
) -> PermissionSpec:
    """Mark a permission sensitive where the kernel has that field.

    This is not the second sign-in step: the marking only keeps a permission out
    of an "everything" right, and on a kernel without the field it does nothing.
    The step is `ports.SECOND_STEP_ACTIONS`, which the service enforces.
    """
    marks: dict[str, Any] = {}
    if sensitive and "sensitive" in {f.name for f in fields(PermissionSpec)}:
        marks["sensitive"] = True
    return PermissionSpec(code=code, description=description, **marks)


module = ModuleManifest(
    code="deployment_control",
    version=_INSTALLED_VERSION,
    core=False,
    short_code="deploy",
    migration_prefix="dc",
    migration_branch="deployment_control",
    tables=(),
    platform_tables=(
        "deployment_targets",
        "servers",
        "deployments",
        "deployment_steps",
        "server_enrolments",
        *RETIRED_PLATFORM_TABLES,
    ),
    requires=(IDEMPOTENCY_LEDGER_V1.name, PLATFORM_AUDIT_LOG_V1.name),
    open_pages=(
        OpenPage(
            "POST",
            "/agent/v1/enrol",
            "A server's deploy agent proves itself with its key",
            per_address=(600, 60),
            max_bytes=65536,
            form="signed",
        ),
        OpenPage(
            "POST",
            "/agent/v1/poll",
            "A server's deploy agent proves itself with its key",
            per_address=(600, 60),
            max_bytes=65536,
            form="signed",
        ),
        OpenPage(
            "POST",
            "/agent/v1/reports/step",
            "A server's deploy agent proves itself with its key",
            per_address=(600, 60),
            max_bytes=65536,
            form="signed",
        ),
        OpenPage(
            "POST",
            "/agent/v1/reports/finish",
            "A server's deploy agent proves itself with its key",
            per_address=(600, 60),
            max_bytes=65536,
            form="signed",
        ),
    ),
    api_routers=(agent_router,),
    web_surfaces=(DEPLOYMENT_CONTROL_SURFACE,),
    outbox_event_types=tuple(sorted(PUBLISHED_EVENT_TYPES)),
    words=(*_AUDIT_WORDS, SERVERS_TITLE, ORDERS_TITLE, SIGNED_TITLE, SIGNER_TITLE),
    setting_domains=(str(DOMAIN),),
    health_sections=SECTIONS,
    audit_actions=(
        "deployment.target.changed",
        "deployment.server.changed",
        "deployment.deployment.changed",
        "deployment.setup.changed",
    ),
    permissions=(
        _permission("deployment.read", "See environments, servers and history"),
        _permission(
            "deployment.environment.manage", "Register and change environments"
        ),
        _permission("deployment.deploy", "Prepare, deploy and go back", sensitive=True),
        _permission("deployment.restore", "Restore a backup", sensitive=True),
        _permission(
            "deployment.server.manage",
            "Add, confirm, assign and remove servers",
            sensitive=True,
        ),
    ),
    database_catalog=database_catalog,
)

__all__ = ["module"]
