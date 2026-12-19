"""Pure commands, outcomes, vocabulary, and refusals for dotmac-people."""

from __future__ import annotations

import enum
from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID


class PeopleError(Exception):
    """Base for employment-directory refusals."""


class NotFound(PeopleError):
    """A referenced row does not exist in the declared tenant scope."""


class Conflict(PeopleError):
    """A tenant identity or assignment interval conflicts."""


class InvalidLifecycle(PeopleError):
    """An employee lifecycle transition or date is inadmissible."""


class InvalidHierarchy(PeopleError):
    """A department or position hierarchy would be cyclic or malformed."""


class EmployeeStatus(enum.StrEnum):
    DRAFT = "DRAFT"
    ACTIVE = "ACTIVE"
    ON_LEAVE = "ON_LEAVE"
    SUSPENDED = "SUSPENDED"
    RESIGNED = "RESIGNED"
    TERMINATED = "TERMINATED"
    RETIRED = "RETIRED"


class AssignmentType(enum.StrEnum):
    PRIMARY = "PRIMARY"
    ACTING = "ACTING"
    INTERIM = "INTERIM"


class VacancyRoutingPolicy(enum.StrEnum):
    SKIP_UP = "SKIP_UP"
    BLOCK = "BLOCK"
    NOTIFY_HR_THEN_SKIP = "NOTIFY_HR_THEN_SKIP"


class ReconcileAction(enum.StrEnum):
    CREATED = "CREATED"
    UPDATED = "UPDATED"
    UNCHANGED = "UNCHANGED"


@dataclass(frozen=True, slots=True)
class CreateCatalogEntry:
    code: str
    name: str
    description: str | None = None
    parent_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class EmploymentTypeRecord:
    id: UUID
    tenant_id: UUID
    code: str
    name: str
    description: str | None
    is_active: bool
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class EmploymentTypeQuery:
    search: str | None = None
    code: str | None = None
    active: bool | None = None
    offset: int = 0
    limit: int = 50


@dataclass(frozen=True, slots=True)
class EmploymentTypePage:
    items: tuple[EmploymentTypeRecord, ...]
    total: int
    offset: int
    limit: int


@dataclass(frozen=True, slots=True)
class CreateEmploymentType:
    code: str
    name: str
    description: str | None = None


@dataclass(frozen=True, slots=True)
class ReviseEmploymentType:
    employment_type_id: UUID
    code: str
    name: str
    description: str | None


@dataclass(frozen=True, slots=True)
class DeactivateEmploymentType:
    employment_type_id: UUID


@dataclass(frozen=True, slots=True)
class ActivateEmploymentType:
    employment_type_id: UUID


@dataclass(frozen=True, slots=True)
class ReconcileEmploymentType:
    source_id: UUID
    source_fingerprint: str
    source_created_at: datetime
    source_updated_at: datetime | None
    code: str
    name: str
    description: str | None
    is_active: bool


@dataclass(frozen=True, slots=True)
class EmploymentTypeReconcileOutcome:
    action: ReconcileAction
    record: EmploymentTypeRecord
    source_fingerprint: str
    target_fingerprint: str


class LocationKind(enum.StrEnum):
    HEAD_OFFICE = "HEAD_OFFICE"
    BRANCH = "BRANCH"
    WAREHOUSE = "WAREHOUSE"
    PLANT = "PLANT"
    REMOTE = "REMOTE"


@dataclass(frozen=True, slots=True)
class CircleBoundary:
    """A circle around the location's own position, radius in metres."""

    radius_m: int


@dataclass(frozen=True, slots=True)
class PolygonBoundary:
    """At least three ``(latitude, longitude)`` points, positioning's order."""

    points: tuple[tuple[float, float], ...]


LocationBoundary = CircleBoundary | PolygonBoundary


@dataclass(frozen=True, slots=True)
class CreateGrade:
    code: str
    name: str
    description: str | None = None
    rank: int = 0


@dataclass(frozen=True, slots=True)
class ReviseGrade:
    grade_id: UUID
    code: str
    name: str
    description: str | None
    rank: int


@dataclass(frozen=True, slots=True)
class GradeRecord:
    id: UUID
    tenant_id: UUID
    code: str
    name: str
    description: str | None
    rank: int
    is_active: bool
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class CreateLocation:
    code: str
    name: str
    kind: LocationKind | None = None
    address_line_1: str | None = None
    address_line_2: str | None = None
    city: str | None = None
    region: str | None = None
    postal_code: str | None = None
    country_code: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    boundary: LocationBoundary | None = None
    boundary_enabled: bool = False


@dataclass(frozen=True, slots=True)
class ReviseLocation:
    """Full replacement of a location's descriptive fields; active state is kept.

    Every field is required, so a field left out is an error and never a silent
    erasure.  An edit form must be filled from ``get_location``: a list item
    withholds the details of a ``REMOTE`` or kind-less row, and saving it back
    would wipe them.
    """

    location_id: UUID
    code: str
    name: str
    kind: LocationKind | None
    address_line_1: str | None
    address_line_2: str | None
    city: str | None
    region: str | None
    postal_code: str | None
    country_code: str | None
    latitude: float | None
    longitude: float | None
    boundary: LocationBoundary | None
    boundary_enabled: bool


@dataclass(frozen=True, slots=True)
class LocationRecord:
    """A location as read.

    ``details_withheld`` is true when the row is a ``REMOTE`` or kind-less
    location that holds an address, position or boundary (it may be someone's
    home) and the read was a list or ``set_location_active``.  Those fields are
    then ``None``.  Only ``get_location`` returns them, and its caller must check
    permission first.  ``create_location`` and ``revise_location`` return the full
    row because it only repeats what the caller just sent.
    """

    id: UUID
    tenant_id: UUID
    code: str
    name: str
    kind: LocationKind | None
    address_line_1: str | None
    address_line_2: str | None
    city: str | None
    region: str | None
    postal_code: str | None
    country_code: str | None
    latitude: float | None
    longitude: float | None
    boundary: LocationBoundary | None
    boundary_enabled: bool
    is_active: bool
    created_at: datetime
    updated_at: datetime
    details_withheld: bool = False


@dataclass(frozen=True, slots=True)
class EmployeeReferenceChange:
    """Old and new id of an employee's grade or location, for the caller's audit."""

    employee_id: UUID
    previous_id: UUID | None
    new_id: UUID | None


@dataclass(frozen=True, slots=True)
class CreateEmployee:
    party_id: UUID
    employee_code: str
    date_of_joining: date
    status: EmployeeStatus = EmployeeStatus.DRAFT
    department_id: UUID | None = None
    designation_id: UUID | None = None
    employment_type_id: UUID | None = None
    probation_end_date: date | None = None
    confirmation_date: date | None = None
    grade_id: UUID | None = None
    location_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class RehireEmployee:
    employee_id: UUID
    rehire_date: date


@dataclass(frozen=True, slots=True)
class CreatePosition:
    code: str
    name: str
    department_id: UUID | None = None
    designation_id: UUID | None = None
    parent_id: UUID | None = None
    is_department_head: bool = False
    vacancy_routing_policy: VacancyRoutingPolicy = VacancyRoutingPolicy.SKIP_UP


@dataclass(frozen=True, slots=True)
class PositionAssignmentCommand:
    employee_id: UUID
    position_id: UUID
    assignment_type: AssignmentType
    start_date: date
    end_date: date | None = None


@dataclass(frozen=True, slots=True)
class VacancyRoutingAlert:
    position_id: UUID
    policy: VacancyRoutingPolicy


@dataclass(frozen=True, slots=True)
class ResolutionResult:
    employee_ids: tuple[UUID, ...]
    alerts: tuple[VacancyRoutingAlert, ...] = ()


__all__ = [
    "ActivateEmploymentType",
    "AssignmentType",
    "CircleBoundary",
    "Conflict",
    "CreateCatalogEntry",
    "CreateEmployee",
    "CreateEmploymentType",
    "CreateGrade",
    "CreateLocation",
    "CreatePosition",
    "DeactivateEmploymentType",
    "EmployeeReferenceChange",
    "EmployeeStatus",
    "EmploymentTypePage",
    "EmploymentTypeQuery",
    "EmploymentTypeReconcileOutcome",
    "EmploymentTypeRecord",
    "GradeRecord",
    "InvalidHierarchy",
    "InvalidLifecycle",
    "LocationBoundary",
    "LocationKind",
    "LocationRecord",
    "NotFound",
    "PeopleError",
    "PolygonBoundary",
    "PositionAssignmentCommand",
    "ReconcileAction",
    "ReconcileEmploymentType",
    "RehireEmployee",
    "ResolutionResult",
    "ReviseEmploymentType",
    "ReviseGrade",
    "ReviseLocation",
    "VacancyRoutingAlert",
    "VacancyRoutingPolicy",
]
