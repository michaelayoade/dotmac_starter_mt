"""Pure commands and refusals for customer accounts."""

from __future__ import annotations

import enum
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Protocol
from uuid import UUID

from dotmac_party import Way as ContactView


class CustomerError(Exception):
    """Base refusal."""


class NotFound(CustomerError):
    """A scoped account does not exist."""


class Conflict(CustomerError):
    """An identity or lifecycle rule conflicts.

    ``refusal`` is a stable code a screen maps to its own declared word."""

    def __init__(self, *args: object, refusal: str = "") -> None:
        super().__init__(*args)
        self.refusal = refusal


class PartyHolderAmbiguous(Conflict):
    """More than one account holds the party reference and role."""


class AccountNumberTaken(Conflict):
    """The tenant already has an account with this number."""


class HolderIsolationRequired(CustomerError):
    """Holder creation needs a READ WRITE READ COMMITTED transaction.

    A configuration or programming error, deliberately not a ``Conflict``.
    """


class FieldTooLong(ValueError):
    """A value exceeds its column width; values are never truncated."""


class InvalidQuery(ValueError):
    """A list request names a status, segment, sort or page the list does not offer."""


class ScopeUnavailable(RuntimeError):
    """The session carries no tenant, so a scope cannot be derived from it."""


class PortalNeed(enum.StrEnum):
    """What a person of a company may be given. Paying is not offered."""

    MONEY = "money"
    SERVICES = "services"
    REQUESTS = "requests"


class PortalRoleStatus(enum.StrEnum):
    ACTIVE = "active"
    ENDED = "ended"


class AccountStatus(enum.StrEnum):
    NEW = "new"
    ACTIVE = "active"
    SUSPENDED = "suspended"
    #: Blocked and Disabled are staff decisions of their own: a blocked
    #: customer can still sign in to pay; a disabled one gets no messages.
    BLOCKED = "blocked"
    DISABLED = "disabled"
    CLOSED = "closed"


class CustomerCategory(enum.StrEnum):
    RESIDENTIAL = "residential"
    BUSINESS = "business"
    GOVERNMENT = "government"
    NGO = "ngo"


class PartyReferenceRole(enum.StrEnum):
    ACCOUNT_HOLDER = "ACCOUNT_HOLDER"
    BILLING_CONTACT = "BILLING_CONTACT"
    SERVICE_USER = "SERVICE_USER"


@dataclass(frozen=True, slots=True)
class CreateCustomerAccount:
    account_number: str
    display_name: str
    status: AccountStatus = AccountStatus.NEW


@dataclass(frozen=True, slots=True)
class SetCustomerProfile:
    account_id: UUID
    segment: str | None = None
    notes: str | None = None


@dataclass(frozen=True, slots=True)
class LinkPartyReference:
    account_id: UUID
    party_system: str
    party_reference: str
    role: PartyReferenceRole


#: The ``party_system`` of the link between an account and its kernel person.
PARTY_SYSTEM = "dotmac_kernel"

#: The numbering key the account-number port is asked for.
ACCOUNT_NUMBER_KEY = "customer_account"


@dataclass(frozen=True, slots=True)
class OpenPersonAccount:
    """Open a customer who is a person: the person and the account in one step."""

    first_name: str
    last_name: str
    segment: str | None = None
    notes: str | None = None
    #: The likely doubles were shown and this is somebody else.
    confirmed_new: bool = False
    category: CustomerCategory | None = None
    phone: str = ""
    email: str = ""


@dataclass(frozen=True, slots=True)
class OpenCompanyAccount:
    name: str
    registered_name: str = ""
    segment: str | None = None
    notes: str | None = None
    confirmed_new: bool = False
    category: CustomerCategory | None = None
    phone: str = ""
    email: str = ""


class ContactPort(Protocol):
    """Reachability supplied by the host (P7). The customers module owns none."""

    def for_parties(
        self, db: Any, scope: Any, party_ids: Sequence[str]
    ) -> Mapping[str, Sequence[ContactView]]:
        """Contacts per party id; a party the port cannot answer for is absent."""
        ...

    def find_party_ids(
        self, db: Any, scope: Any, text: str, limit: int
    ) -> Sequence[str]:
        """Party ids whose contact matches ``text``, in the tenant only."""
        ...


@dataclass(frozen=True, slots=True)
class CustomerRow:
    """One line of the customer list, built from stored state only."""

    id: UUID
    account_number: str
    display_name: str
    status: AccountStatus
    segment: str | None
    created_at: datetime
    party_id: str | None
    customer_since: date | None = None
    closed_on: date | None = None


__all__ = [
    "ACCOUNT_NUMBER_KEY",
    "PARTY_SYSTEM",
    "ContactPort",
    "ContactView",
    "CustomerRow",
    "InvalidQuery",
    "OpenCompanyAccount",
    "OpenPersonAccount",
    "ScopeUnavailable",
    "AccountNumberTaken",
    "AccountStatus",
    "CustomerCategory",
    "Conflict",
    "CreateCustomerAccount",
    "CustomerError",
    "FieldTooLong",
    "HolderIsolationRequired",
    "LinkPartyReference",
    "NotFound",
    "PartyHolderAmbiguous",
    "PartyReferenceRole",
    "SetCustomerProfile",
]
