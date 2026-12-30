"""Frozen read views, published event types and the order a server receives."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, ClassVar, Final
from uuid import UUID

from dotmac_deployment_control.images import AuthorizedImage

TARGET_REGISTERED_V1: Final[str] = "deployment.target.registered.v1"
TARGET_DESIRED_STATE_SET_V1: Final[str] = "deployment.target.desired_state_set.v1"
TARGET_SERVER_ASSIGNED_V1: Final[str] = "deployment.target.server_assigned.v1"
TARGET_RULES_SET_V1: Final[str] = "deployment.target.rules_set.v1"
TARGET_RESUMED_V1: Final[str] = "deployment.target.resumed.v1"
TARGET_SUSPENDED_V1: Final[str] = "deployment.target.suspended.v1"
TARGET_DECOMMISSIONED_V1: Final[str] = "deployment.target.decommissioned.v1"
SERVER_REGISTERED_V1: Final[str] = "deployment.server.registered.v1"
SERVER_AGENT_CHANGED_V1: Final[str] = "deployment.server.agent_changed.v1"
SERVER_CONFIRMED_V1: Final[str] = "deployment.server.confirmed.v1"
SERVER_REMOVED_V1: Final[str] = "deployment.server.removed.v1"
DEPLOYMENT_PROPOSED_V1: Final[str] = "deployment.deployment.proposed.v1"
DEPLOYMENT_ORDERED_V1: Final[str] = "deployment.deployment.ordered.v1"
DEPLOYMENT_STEP_V1: Final[str] = "deployment.deployment.step_reported.v1"
DEPLOYMENT_FINISHED_V1: Final[str] = "deployment.deployment.finished.v1"
DEPLOYMENT_CANCELLED_V1: Final[str] = "deployment.deployment.cancelled.v1"
DEPLOYMENT_EXPIRED_V1: Final[str] = "deployment.deployment.expired.v1"
DEPLOYMENT_ABANDONED_V1: Final[str] = "deployment.deployment.abandoned.v1"

PUBLISHED_EVENT_TYPES: Final[frozenset[str]] = frozenset(
    {
        TARGET_REGISTERED_V1,
        TARGET_DESIRED_STATE_SET_V1,
        TARGET_SERVER_ASSIGNED_V1,
        TARGET_RULES_SET_V1,
        TARGET_RESUMED_V1,
        TARGET_SUSPENDED_V1,
        TARGET_DECOMMISSIONED_V1,
        SERVER_REGISTERED_V1,
        SERVER_AGENT_CHANGED_V1,
        SERVER_CONFIRMED_V1,
        SERVER_REMOVED_V1,
        DEPLOYMENT_PROPOSED_V1,
        DEPLOYMENT_ORDERED_V1,
        DEPLOYMENT_STEP_V1,
        DEPLOYMENT_FINISHED_V1,
        DEPLOYMENT_CANCELLED_V1,
        DEPLOYMENT_EXPIRED_V1,
        DEPLOYMENT_ABANDONED_V1,
    }
)

ORDER_SCHEMA_V1: Final[str] = "dotmac.deployment-order/v1"


@dataclass(frozen=True, slots=True)
class TargetView:
    id: UUID
    target_ref: str
    subject_ref: str
    product_code: str
    environment: str
    status: str
    record_version: int
    server_id: UUID | None = None
    desired_release_ref: str | None = None
    desired_revision: int = 0
    licence_ref: str | None = None
    brand_profile_ref: str | None = None
    desired_spec: Mapping[str, Any] = field(default_factory=dict)
    #: `None` means no set was declared; `()` means it authorizes none.
    desired_images: tuple[AuthorizedImage, ...] | None = None
    second_person: bool = False
    confirm_minutes: int = 0


@dataclass(frozen=True, slots=True)
class TargetFilter:
    """A closed set of typed list filters; `page_size` is bounded here."""

    product_code: str | None = None
    environment: str | None = None
    status: str | None = None
    page: int = 1
    page_size: int = 50

    MAX_PAGE_SIZE: ClassVar[int] = 200

    def __post_init__(self) -> None:
        if self.page < 1:
            raise ValueError("page is 1-based")
        if not 1 <= self.page_size <= self.MAX_PAGE_SIZE:
            raise ValueError(f"page_size must be 1..{self.MAX_PAGE_SIZE}")


@dataclass(frozen=True, slots=True)
class TargetPage:
    targets: tuple[TargetView, ...]
    total: int
    page: int
    page_size: int

    @property
    def has_more(self) -> bool:
        return self.page * self.page_size < self.total


@dataclass(frozen=True, slots=True)
class ServerView:
    id: UUID
    name: str
    status: str
    record_version: int
    last_order_number: int
    public_key: str | None = None
    key_fingerprint: str | None = None
    last_contact_at: datetime | None = None
    agent_version: str | None = None
    free_disk_bytes: int | None = None
    free_memory_bytes: int | None = None
    running_images: Mapping[str, str] | None = None
    backup_state: Mapping[str, Any] | None = None
    backup_reported_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class StepView:
    name: str
    state: str
    reported_at: datetime


@dataclass(frozen=True, slots=True)
class DeploymentView:
    id: UUID
    #: None for an agent update.
    target_id: UUID | None
    server_id: UUID
    operation: str
    status: str
    record_version: int
    order_number: int | None
    image: str | None
    expected_running_image: str | None
    desired_revision: int
    source_deployment_id: UUID | None
    closes_app: bool | None
    source_commit: str | None
    prepare_id: str | None
    database_changed: bool | None
    backup_ref: str | None
    backup_at: datetime | None
    reopened_at: datetime | None
    measured: Mapping[str, float] | None
    free_bytes: int | None
    running_image: str | None
    result_code: str | None
    requested_by: str | None
    ordered_by: str | None
    ordered_at: datetime | None
    not_after: datetime | None
    started_at: datetime | None
    finished_at: datetime | None
    steps: tuple[StepView, ...] = ()
    sent_at: datetime | None = None
    database_state: str | None = None
    restore_loses_work_since: datetime | None = None
    confirm_seconds: int | None = None
    confirm_by: datetime | None = None
    confirmed_at: datetime | None = None
    signed_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class DeploymentOrderV1:
    """What the control plane asks one server to do. Unsigned: the assembly
    signs `as_mapping()` and the agent verifies before reading it. The fields
    are those of the agreed order format; a field that does not apply is null,
    and `values` is empty."""

    server_id: UUID
    order_number: int
    #: None, with an empty environment, for an agent update.
    deployment_id: UUID | None
    environment: str
    operation: str
    image: str | None
    source_commit: str | None
    expected_running_image: str | None
    desired_revision: int
    values: Mapping[str, str]
    prepare_id: str | None
    closes_app: bool | None
    backup_ref: str | None
    issued_at: datetime
    not_after: datetime
    #: Deploy and try-again only; 0: nobody has to confirm.
    confirm_seconds: int | None = None

    def as_mapping(self) -> dict[str, Any]:
        return {
            "schema": ORDER_SCHEMA_V1,
            "server_id": str(self.server_id),
            "order_number": self.order_number,
            "deployment_id": (
                "" if self.deployment_id is None else str(self.deployment_id)
            ),
            "environment": self.environment,
            "operation": self.operation,
            "image": self.image,
            "source_commit": self.source_commit,
            "expected_running_image": self.expected_running_image,
            "desired_revision": self.desired_revision,
            "values": dict(self.values),
            "prepare_id": self.prepare_id,
            "closes_app": self.closes_app,
            "backup_ref": self.backup_ref,
            "confirm_seconds": self.confirm_seconds,
            "issued_at": self.issued_at.isoformat(),
            "not_after": self.not_after.isoformat(),
        }
