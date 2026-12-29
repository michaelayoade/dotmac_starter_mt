"""What the assignment rules chose for a ticket: the link of tickets and Workforce.

Importing this module needs ``dotmac_workforce``, so it is composed only where
both modules are.
"""

from __future__ import annotations

from collections.abc import Sequence

from dotmac_kernel.lists import ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.records import Entry
from dotmac_workforce.assignment_rules import decisions
from dotmac_workforce.models import AssignmentDecision


def chosen_decisions(
    ctx: ListContext, ticket_reference: str, *, limit: int, offset: int
) -> Sequence[Entry]:
    return decisions(
        ctx,
        AssignmentDecision.subject_reference == ticket_reference,
        limit=limit,
        offset=offset,
    )


module = ModuleManifest(
    code="ticketing_workforce",
    version="0.1.0",
    joins=("ticketing", "workforce"),
    effects=("none",),
)

__all__ = ["chosen_decisions", "module"]
