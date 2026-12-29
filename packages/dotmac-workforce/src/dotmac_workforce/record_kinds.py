"""The definitions of workforce's records. Its commands write them; this says
what each is. An empty part is not said yet, for its owner."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Lifecycle,
    existing,
    flag,
    kind,
    text,
    whole,
)
from dotmac_kernel.permissions import PermissionSpec

from dotmac_workforce.models import AssignmentRule

#: Rights these definitions need that the module had not declared.
RIGHTS = (
    PermissionSpec(
        "workforce.assignment_rule.read", "See assignment rule records.", ("admin",)
    ),
    PermissionSpec(
        "workforce.assignment_rule.change",
        "Change assignment rule records.",
        ("admin",),
    ),
)

# History off: not switched on until it asks the record's own right
# (D-493); today's writers are not changed.
audited(record=False)(AssignmentRule)
existing(
    AssignmentRule,
    kind(
        "assignment_rule",
        "Assignment rule",
        read="workforce.assignment_rule.read",
        change="workforce.assignment_rule.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends="active",
    ),
    forms=True,
    name=text("Name", 160, uses=Use.LIST | Use.PAGE | Use.SEARCH | Use.CREATE),
    priority=whole(
        "Order (higher is tried first)", uses=Use.LIST | Use.PAGE | Use.CREATE
    ),
    strategy=text("How it chooses", 20, uses=Use.LIST | Use.PAGE | Use.FILTER),
    active=flag("In use", True, uses=Use.LIST | Use.PAGE | Use.FILTER),
)
