"""The definitions of qualification's records. Its commands write them; this says
what each is and how it ends. An empty part is not said yet, for its owner."""

from __future__ import annotations

from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Lifecycle,
    existing,
    kind,
    text,
)
from dotmac_kernel.permissions import PermissionSpec

from dotmac_qualification.models import QualificationCase

#: Rights these definitions need that the module had not declared.
RIGHTS = (
    PermissionSpec("qualification.case.read", "See qualification cases.", ("admin",)),
    PermissionSpec(
        "qualification.case.change", "Change qualification cases.", ("admin",)
    ),
)

existing(
    QualificationCase,
    kind(
        "qualification_case",
        "Qualification case",
        read="qualification.case.read",
        change="qualification.case.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="subject_reference",
        ends="closed_at",
        made_note="A site survey is for later (J50).",
    ),
    subject_reference=text("Subject", 160),
)
