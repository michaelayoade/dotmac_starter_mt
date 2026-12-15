"""Pure commands and refusals for customer accounts."""

from __future__ import annotations

import enum
from dataclasses import dataclass
from uuid import UUID


class CustomerError(Exception):
    """Base refusal."""


class NotFound(CustomerError):
    """A scoped account does not exist."""


class Conflict(CustomerError):
    """An identity or lifecycle rule conflicts."""


class PartyHolderAmbiguous(Conflict):
    """More than one account holds the party reference and role."""


class AccountNumberTaken(Conflict):
    """The tenant already has an account with this number."""


class PartyHolderClosed(Conflict):
    """The party's only holder account is CLOSED (terminal).

    Whether a returning customer gets a new account is an open policy
    decision; Customers neither reuses nor replaces a CLOSED holder.
    """


class HolderIsolationRequired(CustomerError):
    """Holder creation needs a READ WRITE READ COMMITTED transaction.

    A configuration or programming error, deliberately not a ``Conflict``.
    """


class FieldTooLong(ValueError):
    """A value exceeds its column width; values are never truncated."""


class AccountStatus(enum.StrEnum):
    PROSPECT = "PROSPECT"
    ACTIVE = "ACTIVE"
    SUSPENDED = "SUSPENDED"
    CLOSED = "CLOSED"


class PartyReferenceRole(enum.StrEnum):
    ACCOUNT_HOLDER = "ACCOUNT_HOLDER"
    BILLING_CONTACT = "BILLING_CONTACT"
    SERVICE_USER = "SERVICE_USER"


@dataclass(frozen=True, slots=True)
class CreateCustomerAccount:
    account_number: str
    display_name: str
    status: AccountStatus = AccountStatus.PROSPECT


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


__all__ = [
    "AccountNumberTaken",
    "AccountStatus",
    "Conflict",
    "CreateCustomerAccount",
    "CustomerError",
    "FieldTooLong",
    "HolderIsolationRequired",
    "LinkPartyReference",
    "NotFound",
    "PartyHolderAmbiguous",
    "PartyHolderClosed",
    "PartyReferenceRole",
    "SetCustomerProfile",
]
