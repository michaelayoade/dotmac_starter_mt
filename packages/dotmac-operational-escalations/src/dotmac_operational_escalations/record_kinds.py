"""The definitions of its records. Its commands write them; this says
what each is and how it ends. An empty part is not said yet, for its owner."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Lifecycle,
    existing,
    kept,
    kind,
    running,
    text,
)
from dotmac_kernel.permissions import PermissionSpec

from dotmac_operational_escalations.models import (
    EscalationInstance,
    EscalationParticipant,
    EscalationPolicy,
    EscalationRoom,
    EscalationSeverity,
)

#: Rights these definitions need that the module had not declared.
RIGHTS = (
    PermissionSpec(
        "operational_escalations.escalation.read", "See escalation records.", ("admin",)
    ),
    PermissionSpec(
        "operational_escalations.escalation.change",
        "Change escalation records.",
        ("admin",),
    ),
)

existing(
    EscalationPolicy,
    kind(
        "escalation_policy",
        "Escalation policy",
        read="operational_escalations.policies.manage",
        change="operational_escalations.policies.manage",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends="active",
        made_by=("dotmac_operational_escalations.service:save_policy",),
    ),
    name=text("Name", 160),
)

existing(
    EscalationInstance,
    kind(
        "operational_escalation",
        "Escalation",
        read="operational_escalations.escalation.read",
        change="operational_escalations.escalation.change",
        lifecycle=running("status", "OPEN", "ACKNOWLEDGED"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="subject_type",
        ends=kept("what was raised, and who took it"),
    ),
    subject_type=text("Subject type", 80, uses=Use.LIST | Use.PAGE | Use.FILTER),
    fault=text("Could not be told", 200, uses=Use.LIST | Use.PAGE),
)

existing(
    EscalationRoom,
    kind(
        "escalation_room",
        "Escalation room",
        read="operational_escalations.policies.manage",
        change="operational_escalations.policies.manage",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="label",
        ends="active",
        made_note="Staff chat is left out; only an import could name a room.",
    ),
    label=text("Label", 160),
)

existing(
    EscalationSeverity,
    kind(
        "escalation_severity",
        "Escalation severity",
        read="operational_escalations.policies.manage",
        change="operational_escalations.policies.manage",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="word",
        ends=kept("A policy may name it: words are only added."),
        made_by=("dotmac_operational_escalations.service:set_severities",),
    ),
    word=text("Word", 40),
)


# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(EscalationParticipant)
