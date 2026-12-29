"""The one check the administering commands share (lists, reasons, settings)."""

from __future__ import annotations

from dotmac_kernel.exceptions import ForbiddenError

from dotmac_ticketing.contracts import (
    REQUESTER_KINDS,
    ChosenByPerson,
    Holds,
    TicketActor,
)

ADMINISTER = "ticketing.administer"


def require_administer(actor: TicketActor, holds: Holds) -> None:
    """Trusted actors (the application, a rule, an import) pass; a requester
    never does; staff need the administer permission."""
    if actor.trusted:
        return
    if actor.kind in REQUESTER_KINDS or not holds(ADMINISTER):
        raise ForbiddenError(f"this needs the {ADMINISTER} permission")


def refuse_rule_over_person(
    actor: TicketActor, chosen_by: str, *, replace: bool = False
) -> None:
    """The one check behind "a rule never replaces what a person chose": an
    assignee or a role held by a person (or an import, which counts as one) is not
    taken away or replaced by a rule actor. ``chosen_by`` is the stored source."""
    if actor.kind in ("rule", "system") and chosen_by != "rule" and not replace:
        raise ChosenByPerson("this was chosen by a person; a rule does not replace it")
