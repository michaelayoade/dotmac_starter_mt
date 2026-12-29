"""What other modules add to a customer. Each is there only while its module
is loaded; Customers names none of them."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.web_surfaces import CUSTOMER, RESELLER
from dotmac_party.models import CompanyContact
from sqlalchemy import DateTime, cast, exists, false, null, or_, select, union
from sqlalchemy.orm import Session

from dotmac_customers.models import CustomerAccount, CustomerContact, PortalRole

MARKS_POINT: Final = "customers.contact_marks"
#: Who takes customers into a campaign; one, or none.
CAMPAIGNS_POINT: Final = "customers.campaigns"


@dataclass(frozen=True, slots=True)
class CampaignRoad:
    """``add(ctx, campaign_id, party_id, account_id)`` puts one customer on a
    campaign's list; ``of(ctx, party_id, limit, offset)`` answers the campaigns
    of this person as timeline entries."""

    code: str
    add: Callable[[Any, UUID, UUID, UUID], None]
    of: Callable[[Any, UUID, int, int], list[Any]]


ADDRESS_USES_POINT: Final = "customers.address_uses"
STATUS_CONDITIONS_POINT: Final = "customers.status_conditions"
ADDRESS_CONDITIONS_POINT: Final = "customers.address_conditions"
#: Whose customer accounts a signed-in person may act for. Each entry is a
#: ``Partner`` of ``(audience, of)``: ``of(person_id)`` selects ``(id, since)`` by
#: the link its module owns. ``since``: what was kept before that moment is not
#: theirs to read; empty: all of it.
PORTAL_ACCOUNTS_POINT: Final = "customers.portal_accounts"
#: What another module keeps under a customer account. Each entry is a
#: ``Partner`` of ``more(accounts)``: from those rows ``(id, since)``, the
#: selections of the ids of its own records they reach.
PORTAL_KEPT_POINT: Final = "customers.portal_kept"
#: A network module contributes the kernel's ``Partner``: ``answer(db, scope,
#: latitude, longitude)`` says yes, no or unknown.
COVERAGE_POINT: Final = "customers.coverage"
#: Who finds the point of a written address: a ``Partner`` whose target has
#: ``ready(db, tenant_id)`` and ``admit(db, tenant_id, actor)``, which raises
#: ``TooManyLookups``. Its own job sends the recorded question.
POINT_FINDER: Final = "customers.point_finder"
#: On the row each lookup leaves, whatever came of it: they are counted.
LOOKUP: Final = "Map lookup"


class TooManyLookups(Exception):
    """A limit of lookups is reached and nothing was sent: of the "person" in
    an hour, or of the whole "company" in a day."""


#: Why a customer's services ended. Each entry is a ``Partner`` of an object
#: with ``right`` (the owner module's right to see it) and a call
#: ``reasons(db, tenant_id, customer_id)``: ``(record id, last day, reason)``.
LEAVING_POINT: Final = "customers.leaving_reasons"


def why_left(
    db: Session, tenant_id: UUID, customer_id: UUID, can: Callable[[str], bool]
) -> list[tuple]:
    """What the modules that end services kept, latest day first; none without
    them. An entry is shown only to who holds its ``right``; one that names no
    right is shown to nobody."""
    try:
        found: Any = active_contributions(LEAVING_POINT)
    except ContributionError:
        return []
    rows = [
        row
        for one in found
        if (right := getattr(one.target, "right", "")) and can(right)
        for row in one.target.reasons(db, tenant_id, customer_id)
    ]
    return sorted(rows, key=lambda row: row[1] or date.min, reverse=True)


@dataclass(frozen=True, slots=True)
class MarkKind:
    """One kind of message a contact can be marked for."""

    code: str
    label: str
    #: Only staff may set it (money); otherwise the customer may too.
    staff_only: bool = False


@dataclass(frozen=True, slots=True)
class AddressUse:
    code: str
    label: str


@dataclass(frozen=True, slots=True)
class StatusCondition:
    """Asked inside the step's own transaction: ``None`` allows, text refuses.
    A condition that fails refuses."""

    code: str
    actions: frozenset[str]
    check: Callable[[Session, UUID, UUID], str | None]


@dataclass(frozen=True, slots=True)
class AddressCondition:
    """As ``StatusCondition``, for closing an address."""

    code: str
    check: Callable[[Session, UUID, UUID], str | None]


TICKETS_VISITS = MarkKind("tickets_visits", "Tickets and visits")
POST = AddressUse("post", "Post")


def own_accounts(person_id: UUID) -> Any:
    """The accounts that are the person's own party record, all of them."""
    since = cast(null(), DateTime(timezone=True)).label("since")
    return select(CustomerAccount.id.label("id"), since).where(
        CustomerAccount.party_id == person_id
    )


def holds_contact() -> Any:
    """That the grant's person is still an active contact of its account, or of
    the company whose account it is."""
    of_account = exists().where(
        CustomerContact.tenant_id == PortalRole.tenant_id,
        CustomerContact.account_id == PortalRole.account_id,
        CustomerContact.party_id == PortalRole.person_party_id,
        CustomerContact.active.is_(True),
    )
    of_company = exists().where(
        CustomerAccount.tenant_id == PortalRole.tenant_id,
        CustomerAccount.id == PortalRole.account_id,
        CompanyContact.tenant_id == PortalRole.tenant_id,
        CompanyContact.company_party_id == CustomerAccount.party_id,
        CompanyContact.person_party_id == PortalRole.person_party_id,
        CompanyContact.active.is_(True),
    )
    return or_(of_account, of_company)


def granted_accounts(person_id: UUID, need: str) -> Any:
    """The accounts of others on which this person was given ``need``."""
    since = cast(null(), DateTime(timezone=True)).label("since")
    return select(PortalRole.account_id.label("id"), since).where(
        PortalRole.person_party_id == person_id,
        PortalRole.role == need,
        PortalRole.status == "active",
        holds_contact(),
    )


def _portal_accounts(audience: str, person_id: UUID, need: str | None = None) -> Any:
    reached = [
        entry.target[1](person_id)  # type: ignore[attr-defined]
        for entry in active_contributions(PORTAL_ACCOUNTS_POINT)
        if entry.target[0] == audience  # type: ignore[attr-defined]
    ]
    if need is not None:
        reached.append(granted_accounts(person_id, need))
    if not reached:
        return select(CustomerAccount.id).where(false())
    found = union(*reached).subquery()
    ids = select(found.c.id)
    kept = [
        more
        for entry in active_contributions(PORTAL_KEPT_POINT)
        for more in entry.target(found)  # type: ignore[attr-defined]
    ]
    return union(ids, *kept) if kept else ids


def portal_accounts() -> dict[str, Callable[[UUID], Any]]:
    """For ``datasets.install_accounts``: the outside audiences that act for
    customer accounts, each composed from the loaded modules' links."""
    return {
        audience: lambda person_id, need=None, audience=audience: _portal_accounts(
            audience, person_id, need
        )
        for audience in (CUSTOMER, RESELLER)
    }


def by_code(point: str) -> dict[str, object]:
    return {item.code: item for item in active_contributions(point)}  # type: ignore[attr-defined]


__all__ = [
    "ADDRESS_CONDITIONS_POINT",
    "ADDRESS_USES_POINT",
    "CAMPAIGNS_POINT",
    "MARKS_POINT",
    "PORTAL_ACCOUNTS_POINT",
    "PORTAL_KEPT_POINT",
    "POST",
    "STATUS_CONDITIONS_POINT",
    "TICKETS_VISITS",
    "AddressCondition",
    "AddressUse",
    "CampaignRoad",
    "MarkKind",
    "StatusCondition",
    "by_code",
    "own_accounts",
    "portal_accounts",
]
