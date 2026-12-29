from dotmac_kernel.contributions import Contribution
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT
from dotmac_kernel.modules import ModulePlane
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    RECORD_REMOVAL_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_template_studio import NOTICE_POINT

from dotmac_operational_escalations import record_kinds as _record_kinds
from dotmac_operational_escalations.listing import ESCALATION
from dotmac_operational_escalations.models import TENANT_TABLES
from dotmac_operational_escalations.outbox import OutboxEvents
from dotmac_operational_escalations.ports import (
    EVENT_TYPES,
    EscalationPorts,
    default_escalation_ports,
)
from dotmac_operational_escalations.telling import (
    LATE,
    LATE_SERIOUS,
    OLDER,
    OLDER_TEXTS,
    TEXTS,
)
from dotmac_operational_escalations.web import (
    AUDIT_ACTIONS,
    MANAGE,
    SURFACE,
    WORDS,
)

# Somebody is told by an outbox event, unless the application says otherwise.
default_escalation_ports(EscalationPorts(OutboxEvents()))

module = module_manifest(
    ESCALATION,
    dependencies=("template_studio",),
    contributions=(
        Contribution(NOTICE_POINT, LATE),
        Contribution(NOTICE_POINT, LATE_SERIOUS),
        Contribution(NOTICE_POINT, OLDER),
        *(Contribution(MESSAGE_TEXTS_POINT, one) for one in (*TEXTS, *OLDER_TEXTS)),
    ),
    jobs=(
        JobSpec(
            code="tell_escalations",
            handler="dotmac_operational_escalations.telling:tell_escalations",
            plane=ModulePlane.TENANT,
            mode="own_session",
            interval_seconds=300,
            hard_limit_seconds=300,
            description="Tell of cases nobody has taken.",
        ),
    ),
    code="operational_escalations",
    version="0.1.0a2",
    core=False,
    short_code="escalations",
    migration_prefix="oe",
    migration_branch="operational_escalations",
    tables=TENANT_TABLES,
    platform_tables=(),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        RECORD_REMOVAL_V1.name,
    ),
    outbox_event_types=EVENT_TYPES,
    contract_version=2,
    tenant_requires=(TENANT_AUDIT_LOG_V1.name,),
    permissions=[
        *_record_kinds.RIGHTS,
        PermissionSpec(
            MANAGE,
            "Say who is asked when work waits too long.",
            default_roles=("admin",),
        ),
    ],
    audit_actions=list(AUDIT_ACTIONS),
    web_surfaces=(SURFACE,),
    words=WORDS,
)

__all__ = ["module"]
