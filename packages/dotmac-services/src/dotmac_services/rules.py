"""What a service's causes say about it. Data in, data out."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final

from dotmac_services.contracts import CauseKind, CauseSource, ServiceStatus

#: Who may say a service is not paid. Never this module by itself, never staff.
NOT_PAID_SOURCES: Final = frozenset(
    {CauseSource.SUBSCRIPTIONS, CauseSource.COLLECTIONS}
)
#: What an administrator's override sets aside. Breach, fault, a pause that was
#: asked for and an end are not set aside.
OVERRIDABLE: Final = frozenset({CauseKind.NOT_PAID, CauseKind.LIMIT})


def status_of(
    *,
    started: bool,
    ended: bool,
    open_causes: Iterable[CauseKind],
    overridden: bool,
    keeps_on: bool = False,
) -> ServiceStatus:
    """The one judgement: on only when the last cause is gone."""
    held = set(open_causes)
    if ended or CauseKind.END in held:
        return ServiceStatus.TERMINATED
    if not started:
        return ServiceStatus.ORDERED
    if overridden:
        held -= OVERRIDABLE
    if keeps_on:
        held.discard(CauseKind.NOT_PAID)
    if not held:
        return ServiceStatus.ACTIVE
    if held == {CauseKind.ASKED}:
        return ServiceStatus.PAUSED
    return ServiceStatus.SUSPENDED


#: What a customer is told for each cause. A staff hold has the organisation's
#: own words instead.
_TOLD: Final = {
    CauseKind.NOT_PAID: "Payment due",
    CauseKind.ASKED: "Paused on request",
    CauseKind.FAULT: "Fault",
    CauseKind.BREACH: "Terms of service",
    CauseKind.LIMIT: "Data limit reached",
    CauseKind.END: "Ended",
}


def told(causes: Iterable[CauseKind], hold_text: str) -> str:
    words = {hold_text if kind == CauseKind.HOLD else _TOLD[kind] for kind in causes}
    return ", ".join(sorted(word for word in words if word))


def is_on(status: ServiceStatus) -> bool:
    return status == ServiceStatus.ACTIVE


#: A subscription's cause code to the service's. ``staff`` and carried-over
#: stops are a stop somebody asked for.
_CODES: Final = {
    "invoice_overdue": CauseKind.NOT_PAID,
    "balance_low": CauseKind.NOT_PAID,
    "limit_reached": CauseKind.LIMIT,
    "staff": CauseKind.ASKED,
    "holiday": CauseKind.ASKED,
    "technical": CauseKind.FAULT,
    "billing_not_approved": CauseKind.ASKED,
    "carried_over": CauseKind.ASKED,
}
_OFF_STATUSES: Final = frozenset(
    {"blocked", "suspended", "paused", "stopped", "disabled"}
)
_ENDED_STATUSES: Final = frozenset({"cancelled", "expired", "hidden", "archived"})


def subscription_causes(status: str, codes: frozenset[str]) -> dict[str, CauseKind]:
    """The causes a subscription gives now, by a lasting reference each."""
    if status in _ENDED_STATUSES:
        return {"ended": CauseKind.END}
    if status not in _OFF_STATUSES:
        return {}
    found = {f"code:{code}": _CODES.get(code, CauseKind.ASKED) for code in codes}
    # a staff suspension is not a pause the customer asked for
    if status != "paused" and "code:staff" in found:
        found["code:staff"] = CauseKind.HOLD
    # off without a named reason still counts
    return found or {f"status:{status}": CauseKind.ASKED}


__all__ = [
    "NOT_PAID_SOURCES",
    "OVERRIDABLE",
    "is_on",
    "status_of",
    "subscription_causes",
    "told",
]
