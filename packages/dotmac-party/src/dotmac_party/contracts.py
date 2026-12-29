"""Typed commands, lifecycle states, and refusals for ``dotmac-party``."""

from __future__ import annotations

import enum
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Final
from uuid import UUID

from dotmac_kernel.web_surfaces import LocalizedText


class PartyModuleError(Exception):
    """Base refusal raised by the Party context owner."""


class PartyNotFound(PartyModuleError):
    """A referenced Party context row does not exist in the tenant."""


class PartyConflict(PartyModuleError):
    """A declared tenant identity already belongs to another row."""


class PartyInvariantError(PartyModuleError):
    """A requested Party fact violates the archetype or its lifecycle."""


class PartyMergeRefused(PartyInvariantError):
    """Another module's record says these two can't be merged this way.
    ``why`` is one of the words the merge action lists."""

    def __init__(self, why: LocalizedText) -> None:
        super().__init__(why.default)
        self.why = why


class PartyStillHeld(PartyInvariantError):
    """Something that doesn't move still names the one who would go."""

    def __init__(self, held: list[str]) -> None:
        super().__init__("Linked to this one: " + ", ".join(held[:5]))
        self.held = tuple(held)


class PartyAccessHeld(PartyStillHeld):
    """The one who would go has access the one kept has not. A merge gives
    nobody access, so it is ended first."""

    def __init__(self, held: list[str]) -> None:
        PartyInvariantError.__init__(
            self,
            "End these first, a merge gives nobody access: " + ", ".join(held[:5]),
        )
        self.held = tuple(held)


KEEP_THE_OTHER: Final = LocalizedText(
    "party.merge.keep_the_other",
    "The one that would be merged away has a staff record. Keep that one: merge "
    "the other into it",
)
BOTH_ON_STAFF: Final = LocalizedText(
    "party.merge.both_on_staff",
    "Both have a staff record. A person settles that before they are merged",
)


BOTH_CUSTOMERS: Final = LocalizedText(
    "party.merge.both_customers",
    "Both have a customer account. These two can't be merged",
)


TWICE: Final = LocalizedText(
    "party.merge.twice",
    "Each has a record of which only one may stand, so they can't be merged",
)
OWN_MERGE: Final = LocalizedText(
    "party.merge.own",
    "One of the two is your own record: somebody else who may merge, or a "
    "Super administrator, does this",
)
NOT_YOURSELF: Final = LocalizedText(
    "party.retire.yourself", "You can't retire yourself or bring yourself back"
)
SIGNS_IN: Final = LocalizedText(
    "party.retire.signs_in",
    "They can sign in or hold a role. Change that on the access page first",
)


class PartyRetireRefused(PartyInvariantError):
    """Why somebody can't be retired or brought back: a word of the action."""

    def __init__(self, why: LocalizedText) -> None:
        super().__init__(why.default)
        self.why = why


class PartyChangeRefused(PartyModuleError):
    """The person lacks a right. ``missing`` names rights only, never records."""

    def __init__(self, missing: tuple[str, ...]) -> None:
        super().__init__("a right is missing: " + ", ".join(missing))
        self.missing = missing


class MergeRefused(PartyInvariantError):
    """A merge another module's record forbids; the message is for the person."""


class PossibleDouble(PartyModuleError):
    """Likely the same as somebody the person may see: ``(id, shown name)``."""

    def __init__(self, candidates: tuple[tuple[UUID, str], ...]) -> None:
        super().__init__("this person or company may already exist")
        self.candidates = candidates


class RoleStatus(enum.StrEnum):
    PENDING = "pending"
    ACTIVE = "active"
    SUSPENDED = "suspended"
    ENDED = "ended"


class ContactVerificationStatus(enum.StrEnum):
    UNVERIFIED = "unverified"
    PENDING = "pending"
    VERIFIED = "verified"
    FAILED = "failed"


class ContactConsentStatus(enum.StrEnum):
    UNKNOWN = "unknown"
    OPTED_IN = "opted_in"
    OPTED_OUT = "opted_out"
    NOT_APPLICABLE = "not_applicable"


@dataclass(frozen=True, slots=True)
class Way:
    """One way to reach a person, as the contact reader reports it."""

    kind: str  # "phone" or "email"
    value: str
    label: str | None = None


@dataclass(frozen=True, slots=True)
class AssignPartyRole:
    party_id: UUID
    role_type: str
    role_key: str = "default"
    status: RoleStatus = RoleStatus.PENDING
    valid_from: datetime | None = None
    valid_until: datetime | None = None
    source: str | None = None
    metadata: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AddContactPoint:
    party_id: UUID
    channel_type: str
    value: str
    display_value: str | None = None
    scope_key: str = "default"
    provider: str | None = None
    provider_account_id: str | None = None
    external_subject_id: str | None = None
    is_primary: bool = False
    source: str | None = None
    metadata: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class RecordExternalReference:
    party_id: UUID
    source_system: str
    entity_type: str
    external_id: str
    source: str
    metadata: Mapping[str, object] = field(default_factory=dict)


__all__ = [
    "PartyChangeRefused",
    "PossibleDouble",
    "AddContactPoint",
    "AssignPartyRole",
    "ContactConsentStatus",
    "ContactVerificationStatus",
    "PartyConflict",
    "PartyInvariantError",
    "PartyModuleError",
    "PartyNotFound",
    "RecordExternalReference",
    "RoleStatus",
]
