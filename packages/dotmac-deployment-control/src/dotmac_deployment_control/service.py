"""Environments, servers and deployments: the one writer of `mod_deploy`.

Receives a `Session`; only `add` and `flush` (hard rule 8). Every change writes
a platform audit event and an outbox fact in the caller's transaction.

Two kinds of caller. An OPERATOR command carries a `command_id` and is applied
at most once. A SERVER report carries no command id: it is identified by the
order it answers, so a repeated report changes nothing and a contradicting one
is refused. The adapter authenticates a report's signature (ADR-0007) and
passes the proven `server_id` in as a value; nothing here trusts a server's own
claim about who it is.

Locks are always taken server, then environment, then deployment.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit import write_platform_audit_event
from dotmac_kernel.messaging import enqueue_platform_event, process_once_platform
from dotmac_kernel.models_platform import PlatformAdmin
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_deployment_control import facts
from dotmac_deployment_control.images import (
    authorized_image_set,
    image_set_from_payload,
    image_set_payload,
)
from dotmac_deployment_control.models import (
    ACTIVE_DEPLOYMENT_STATUSES,
    Deployment,
    DeploymentStatus,
    DeploymentStep,
    DeploymentTarget,
    Operation,
    Server,
    ServerStatus,
    StepState,
    TargetStatus,
)
from dotmac_deployment_control.ports import (
    SECOND_STEP_ACTIONS,
    DeploymentControlError,
    DeploymentInProgressError,
    DesiredDeployment,
    ExpectedStateError,
    ReportRefusedError,
    SecondPersonRequiredError,
    SecondStepRequiredError,
    TransitionRefusedError,
)

AUDIT_ACTION_TARGET: str = "deployment.target.changed"
AUDIT_ACTION_SERVER: str = "deployment.server.changed"
AUDIT_ACTION_DEPLOYMENT: str = "deployment.deployment.changed"

_ENTITY_TARGET = "deployment_target"
_ENTITY_SERVER = "deployment_server"
_ENTITY_DEPLOYMENT = "deployment"

#: How long a server has to take an order up, and how long a successful prepare
#: stays good. Both are defaults an assembly overrides from its own settings.
DEFAULT_ORDER_LIFETIME: Final[timedelta] = timedelta(minutes=15)
DEFAULT_PREPARE_VALIDITY: Final[timedelta] = timedelta(hours=24)

_IMAGE = re.compile(r"\A[a-z0-9][a-z0-9._:/-]*@sha256:[0-9a-f]{64}\Z")
_CODE = re.compile(r"\A[a-z][a-z0-9_.-]{0,59}\Z")
_BACKUP_REF = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}\Z")
_SERVER_NAME = re.compile(r"\A[a-z0-9][a-z0-9.-]{0,119}\Z")
#: What a server calls an environment; the same rule in engine and agent.
_ENVIRONMENT_NAME = re.compile(r"\A[a-z][a-z0-9-]{0,31}\Z")
_VALUE_NAME = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]{0,127}\Z")
_COMMIT = re.compile(r"\A[0-9a-f]{40}\Z")
_PREPARE_ID = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_AGENT_VERSION = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9.+_-]{0,59}\Z")

_DATABASE_STATES: Final[tuple[str, ...]] = ("unchanged", "changed", "cannot_tell")
_MOST_CONFIRM_MINUTES: Final = 1440

_RESULTS: Final[frozenset[str]] = frozenset(
    {
        DeploymentStatus.SUCCEEDED.value,
        DeploymentStatus.FAILED_UNCHANGED.value,
        DeploymentStatus.WENT_BACK.value,
        DeploymentStatus.NEEDS_CHOICE.value,
        DeploymentStatus.ABANDONED.value,
        DeploymentStatus.REFUSED.value,
    }
)
#: Orders that put an image in place.
_DEPLOYS: Final[tuple[str, ...]] = (
    Operation.DEPLOY.value,
    Operation.TRY_AGAIN.value,
)
_CHANGES_IMAGE: Final[tuple[str, ...]] = (
    *_DEPLOYS,
    Operation.GO_BACK.value,
    Operation.RESTORE.value,
)
#: Proposed with no image and no commit.
_NO_IMAGE: Final[tuple[str, ...]] = (
    Operation.REPORT.value,
    Operation.BACK_UP.value,
    Operation.REHEARSE_BACKUP.value,
)
#: These never change a database.
_DATABASE_KEPT: Final[tuple[str, ...]] = (
    *_NO_IMAGE,
    Operation.PREPARE.value,
    Operation.CONFIRM.value,
    Operation.UPDATE_AGENT.value,
)


# ── Commands ────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class RegisterTargetCommand:
    command_id: str
    target_ref: str
    subject_ref: str
    product_code: str
    environment: str
    actor_ref: str | None = None


@dataclass(frozen=True, slots=True)
class SetDesiredStateCommand:
    command_id: str
    target_id: UUID
    desired: DesiredDeployment
    expected_version: int | None = None
    actor_ref: str | None = None


@dataclass(frozen=True, slots=True)
class TargetTransitionCommand:
    command_id: str
    target_id: UUID
    expected_status: str | None = None
    expected_version: int | None = None
    reason: str | None = None
    actor_ref: str | None = None


@dataclass(frozen=True, slots=True)
class SetEnvironmentRulesCommand:
    """The two choices of an environment."""

    command_id: str
    target_id: UUID
    second_person: bool
    confirm_minutes: int
    expected_version: int
    actor_ref: str | None = None
    second_step_done: bool = False


@dataclass(frozen=True, slots=True)
class RegisterServerCommand:
    command_id: str
    name: str
    actor_ref: str | None = None
    second_step_done: bool = False


@dataclass(frozen=True, slots=True)
class ConfirmServerCommand:
    """A person compared the short number and accepted the agent's key."""

    command_id: str
    server_id: UUID
    public_key: str
    expected_version: int
    actor_ref: str | None = None
    second_step_done: bool = False


@dataclass(frozen=True, slots=True)
class RemoveServerCommand:
    command_id: str
    server_id: UUID
    expected_version: int
    reason: str
    actor_ref: str | None = None
    second_step_done: bool = False


@dataclass(frozen=True, slots=True)
class AssignServerCommand:
    command_id: str
    target_id: UUID
    server_id: UUID
    expected_version: int
    actor_ref: str | None = None
    second_step_done: bool = False


@dataclass(frozen=True, slots=True)
class ProposeDeploymentCommand:
    command_id: str
    target_id: UUID
    operation: str
    image: str | None = None
    actor_ref: str | None = None
    #: The commit the image is built from; prepare and deploy only.
    source_commit: str | None = None


@dataclass(frozen=True, slots=True)
class GoBackCommand:
    command_id: str
    target_id: UUID
    actor_ref: str | None = None


@dataclass(frozen=True, slots=True)
class RestoreCommand:
    """Restore the backup a deploy took. Work since then is lost, so the person
    types the environment's name."""

    command_id: str
    deployment_id: UUID
    confirm_environment: str
    actor_ref: str | None = None
    #: Why the newer work is given up; required, and kept in the audit.
    reason: str = ""


@dataclass(frozen=True, slots=True)
class DeploymentCommand:
    command_id: str
    deployment_id: UUID
    expected_version: int
    actor_ref: str | None = None


@dataclass(frozen=True, slots=True)
class StartDeploymentCommand:
    command_id: str
    deployment_id: UUID
    expected_version: int
    actor_ref: str | None = None
    second_step_done: bool = False
    order_lifetime: timedelta = DEFAULT_ORDER_LIFETIME
    prepare_validity: timedelta = DEFAULT_PREPARE_VALIDITY


@dataclass(frozen=True, slots=True)
class ConfirmDeploymentCommand:
    """A person says the newest deploy works."""

    command_id: str
    target_id: UUID
    actor_ref: str | None = None


@dataclass(frozen=True, slots=True)
class UpdateAgentCommand:
    command_id: str
    server_id: UUID
    image: str
    source_commit: str
    actor_ref: str | None = None


@dataclass(frozen=True, slots=True)
class TryAgainCommand:
    """Try a closed deploy again that stopped and asks for a choice."""

    command_id: str
    target_id: UUID
    actor_ref: str | None = None


@dataclass(frozen=True, slots=True)
class AbandonCommand:
    """Give up on a running order whose server will not report its end."""

    command_id: str
    deployment_id: UUID
    expected_version: int
    reason: str
    actor_ref: str | None = None
    second_step_done: bool = False


@dataclass(frozen=True, slots=True)
class StepReport:
    #: Proven by the adapter from the report's signature.
    server_id: UUID
    order_number: int
    step: str
    state: str
    time: datetime


@dataclass(frozen=True, slots=True)
class FinishReport:
    server_id: UUID
    order_number: int
    result: str
    database_changed: bool = False
    #: What runs when the order ends, open or closed. Required unless the order
    #: was refused or abandoned.
    running_image: str | None = None
    #: Why, for a refused order only.
    code: str | None = None
    backup_ref: str | None = None
    backup_time: datetime | None = None
    reopened_at: datetime | None = None
    prepare_id: str | None = None
    closes_app: bool | None = None
    measured: Mapping[str, float] | None = None
    free_space: int | None = None
    #: `unchanged`, `changed` or `cannot_tell`; empty follows `database_changed`.
    database: str = ""
    #: The time of the backup a restore would use.
    restore_loses_work_since: datetime | None = None
    #: A successful deploy the server still waits to have confirmed.
    confirm_by: datetime | None = None

    @property
    def database_state(self) -> str:
        return self.database or ("changed" if self.database_changed else "unchanged")


@dataclass(frozen=True, slots=True)
class ContactReport:
    server_id: UUID
    agent_version: str
    free_disk: int
    free_memory: int
    #: Environment name to the image running there.
    running: Mapping[str, str]
    #: Environment name to its backup check's result, where the server has one.
    backups: Mapping[str, Any] | None = None


# ── Helpers ─────────────────────────────────────────────────────────────────


def _control_now() -> datetime:
    return datetime.now(UTC)


def _as_utc(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _require_match(pattern: re.Pattern[str], value: str, what: str) -> str:
    if not pattern.fullmatch(value):
        raise DeploymentControlError(f"{what} is not in the accepted form")
    return value


def _require_image(value: str | None) -> str:
    if value is None or len(value) > 500 or not _IMAGE.fullmatch(value):
        raise DeploymentControlError(
            "an image is `repository@sha256:<64 lowercase hex>`; a tag is not "
            "an identity"
        )
    return value


def _require_actor(actor_ref: str | None, what: str) -> None:
    if actor_ref is None or not actor_ref.strip():
        raise DeploymentControlError(f"{what} names the person who did it")


def _require_second_step(action: str, done: bool) -> None:
    if done is not True:
        raise SecondStepRequiredError(
            f"{action!r} needs the second sign-in step, and the caller did not "
            "say it was done"
        )


def _require_values(values: Mapping[str, Any]) -> None:
    """Values are named texts of one line. Which names a server accepts, and
    that none is a secret, is the image's and the server's to say."""
    for name, value in values.items():
        if not isinstance(name, str) or not _VALUE_NAME.fullmatch(name):
            raise DeploymentControlError("a value has a plain name")
        if not isinstance(value, str) or any(
            unicodedata.category(c)[0] == "C" or c in "\u2028\u2029" for c in value
        ):
            raise DeploymentControlError(
                f"value {name!r} must be a text without line breaks or control "
                "characters"
            )


def _require_environment_name(target: DeploymentTarget) -> None:
    if not _ENVIRONMENT_NAME.fullmatch(target.target_ref):
        raise TransitionRefusedError(
            f"target {target.target_ref!r} cannot be named in an order: 1 to 32 "
            "small letters, digits and hyphens, starting with a letter"
        )


def _audit_and_emit(
    session: Session,
    *,
    action: str,
    event_type: str,
    entity_type: str,
    entity_id: str,
    actor_ref: str | None,
    details: Mapping[str, Any],
) -> None:
    """A platform audit record AND an outbox fact, in the caller's transaction."""
    actor_admin_id: UUID | None = None
    payload = dict(details)
    if actor_ref:
        try:
            actor_admin_id = UUID(actor_ref)
        except ValueError:
            payload["actor_ref"] = actor_ref
    write_platform_audit_event(
        session,
        actor_admin_id=actor_admin_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        details=payload,
    )
    enqueue_platform_event(
        session,
        event_type=event_type,
        payload={**payload, "id": entity_id},
        correlation_id=entity_id,
    )


def _lock_target(db: Session, target_id: UUID) -> DeploymentTarget:
    row = db.execute(
        select(DeploymentTarget)
        .where(DeploymentTarget.id == target_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if row is None:
        raise TransitionRefusedError(f"deployment target {target_id} not found")
    return row


def _lock_server(db: Session, server_id: UUID) -> Server:
    row = db.execute(
        select(Server)
        .where(Server.id == server_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if row is None:
        raise TransitionRefusedError(f"server {server_id} not found")
    return row


def _lock_deployment(db: Session, deployment_id: UUID) -> Deployment:
    row = db.execute(
        select(Deployment)
        .where(Deployment.id == deployment_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if row is None:
        raise TransitionRefusedError(f"deployment {deployment_id} not found")
    return row


def _require_version(
    subject: str, *, status: str, version: int, expected: int | None
) -> None:
    if expected is not None and version != expected:
        raise ExpectedStateError(
            subject,
            expected_status=None,
            actual_status=status,
            expected_version=expected,
            actual_version=version,
        )


def _require_active_server(server: Server) -> None:
    if server.status != ServerStatus.ACTIVE.value:
        raise TransitionRefusedError(
            f"server {server.name!r} is {server.status!r}; only an active "
            "server takes orders"
        )


def _active_deployment(db: Session, target_id: UUID) -> Deployment | None:
    return db.execute(
        select(Deployment).where(
            Deployment.target_id == target_id,
            Deployment.status.in_(ACTIVE_DEPLOYMENT_STATUSES),
        )
    ).scalar_one_or_none()


def _history_rows(db: Session, target_id: UUID, server_id: UUID) -> list[Deployment]:
    """Ordered deployments of an environment on a server, newest first."""
    return list(
        db.execute(
            select(Deployment)
            .where(
                Deployment.target_id == target_id,
                Deployment.server_id == server_id,
                Deployment.order_number.is_not(None),
            )
            .order_by(Deployment.ordered_at.desc(), Deployment.order_number.desc())
        ).scalars()
    )


def running_image(db: Session, target_id: UUID) -> str | None:
    """What the environment's current server last said it is on, or `None`."""
    target = db.get(DeploymentTarget, target_id)
    if target is None or target.server_id is None:
        return None
    for row in _history_rows(db, target_id, target.server_id):
        if row.finished_at is None:
            continue
        # An order that asks for a choice may leave the app closed.
        if row.running_image is not None or row.status == DeploymentStatus.NEEDS_CHOICE:
            return row.running_image
    return None


# ── Views ───────────────────────────────────────────────────────────────────


def _target_view(row: DeploymentTarget) -> facts.TargetView:
    return facts.TargetView(
        id=row.id,
        target_ref=row.target_ref,
        subject_ref=row.subject_ref,
        product_code=row.product_code,
        environment=row.environment,
        status=row.status,
        record_version=row.record_version,
        server_id=row.server_id,
        desired_release_ref=row.desired_release_ref,
        desired_revision=row.desired_revision,
        licence_ref=row.licence_ref,
        brand_profile_ref=row.brand_profile_ref,
        desired_spec=dict(row.desired_spec or {}),
        desired_images=image_set_from_payload(
            row.desired_images, where=f"target {row.id} desired images"
        ),
        second_person=row.second_person,
        confirm_minutes=row.confirm_minutes,
    )


def _server_view(row: Server) -> facts.ServerView:
    return facts.ServerView(
        id=row.id,
        name=row.name,
        status=row.status,
        record_version=row.record_version,
        last_order_number=row.last_order_number,
        public_key=row.public_key,
        key_fingerprint=row.key_fingerprint,
        last_contact_at=row.last_contact_at,
        agent_version=row.agent_version,
        free_disk_bytes=row.free_disk_bytes,
        free_memory_bytes=row.free_memory_bytes,
        running_images=row.running_images,
        backup_state=row.backup_state,
        backup_reported_at=row.backup_reported_at,
    )


def _deployment_view(
    row: Deployment, steps: tuple[facts.StepView, ...] = ()
) -> facts.DeploymentView:
    return facts.DeploymentView(
        id=row.id,
        target_id=row.target_id,
        server_id=row.server_id,
        operation=row.operation,
        status=row.status,
        record_version=row.record_version,
        order_number=row.order_number,
        image=row.image,
        expected_running_image=row.expected_running_image,
        desired_revision=row.desired_revision,
        source_deployment_id=row.source_deployment_id,
        closes_app=row.closes_app,
        source_commit=row.source_commit,
        prepare_id=row.prepare_id,
        database_changed=row.database_changed,
        backup_ref=row.backup_ref,
        backup_at=row.backup_at,
        reopened_at=row.reopened_at,
        measured=row.measured,
        free_bytes=row.free_bytes,
        running_image=row.running_image,
        result_code=row.result_code,
        requested_by=row.requested_by,
        ordered_by=row.ordered_by,
        ordered_at=row.ordered_at,
        not_after=row.not_after,
        started_at=row.started_at,
        finished_at=row.finished_at,
        steps=steps,
        sent_at=row.sent_at,
        database_state=row.database_state,
        restore_loses_work_since=row.restore_loses_work_since,
        confirm_seconds=row.confirm_seconds,
        confirm_by=row.confirm_by,
        confirmed_at=row.confirmed_at,
        signed_at=row.signed_at,
    )


def _steps(db: Session, deployment_id: UUID) -> tuple[facts.StepView, ...]:
    return tuple(
        facts.StepView(name=row.name, state=row.state, reported_at=row.reported_at)
        for row in db.execute(
            select(DeploymentStep)
            .where(DeploymentStep.deployment_id == deployment_id)
            .order_by(DeploymentStep.reported_at, DeploymentStep.created_at)
        ).scalars()
    )


def get_target(db: Session, target_id: UUID) -> facts.TargetView | None:
    row = db.get(DeploymentTarget, target_id)
    return None if row is None else _target_view(row)


def list_targets(
    db: Session, filter: facts.TargetFilter | None = None
) -> facts.TargetPage:
    """One page of environments, ordered by `target_ref`."""
    criteria = filter if filter is not None else facts.TargetFilter()
    conditions = []
    if criteria.product_code is not None:
        conditions.append(DeploymentTarget.product_code == criteria.product_code)
    if criteria.environment is not None:
        conditions.append(DeploymentTarget.environment == criteria.environment)
    if criteria.status is not None:
        conditions.append(DeploymentTarget.status == criteria.status)
    total = db.execute(
        select(func.count()).select_from(DeploymentTarget).where(*conditions)
    ).scalar_one()
    rows = db.execute(
        select(DeploymentTarget)
        .where(*conditions)
        .order_by(DeploymentTarget.target_ref)
        .offset((criteria.page - 1) * criteria.page_size)
        .limit(criteria.page_size)
    ).scalars()
    return facts.TargetPage(
        targets=tuple(_target_view(row) for row in rows),
        total=int(total),
        page=criteria.page,
        page_size=criteria.page_size,
    )


def get_server(db: Session, server_id: UUID) -> facts.ServerView | None:
    row = db.get(Server, server_id)
    return None if row is None else _server_view(row)


def list_servers(db: Session) -> tuple[facts.ServerView, ...]:
    return tuple(
        _server_view(row)
        for row in db.execute(select(Server).order_by(Server.name)).scalars()
    )


def get_deployment(db: Session, deployment_id: UUID) -> facts.DeploymentView | None:
    row = db.get(Deployment, deployment_id)
    return None if row is None else _deployment_view(row, _steps(db, row.id))


def history(
    db: Session, target_id: UUID, *, limit: int = 50
) -> tuple[facts.DeploymentView, ...]:
    """An environment's deployments with their steps, newest first."""
    rows = db.execute(
        select(Deployment)
        .where(Deployment.target_id == target_id)
        .order_by(
            func.coalesce(Deployment.ordered_at, Deployment.created_at).desc(),
            Deployment.order_number.desc(),
        )
        .limit(max(1, min(limit, 200)))
    ).scalars()
    return tuple(_deployment_view(row, _steps(db, row.id)) for row in rows)


def _order(db: Session, row: Deployment) -> facts.DeploymentOrderV1:
    target = None if row.target_id is None else db.get(DeploymentTarget, row.target_id)
    assert row.order_number is not None
    assert row.ordered_at is not None and row.not_after is not None
    operation = row.operation
    deploys = operation in _DEPLOYS
    puts_values = deploys or operation == Operation.PREPARE
    puts_image = puts_values or operation == Operation.UPDATE_AGENT
    return facts.DeploymentOrderV1(
        server_id=row.server_id,
        order_number=row.order_number,
        deployment_id=None if target is None else row.id,
        environment="" if target is None else target.target_ref,
        operation=operation,
        # Going back and restoring name no image: the server returns to what it
        # recorded.
        image=row.image if puts_image else None,
        source_commit=row.source_commit if puts_image else None,
        expected_running_image=row.expected_running_image,
        desired_revision=row.desired_revision,
        values=dict(row.desired_spec) if puts_values else {},
        prepare_id=row.prepare_id if deploys else None,
        closes_app=row.closes_app if deploys else None,
        backup_ref=row.backup_ref if operation == Operation.RESTORE else None,
        confirm_seconds=(row.confirm_seconds or 0) if deploys else None,
        issued_at=_as_utc(row.ordered_at),
        not_after=_as_utc(row.not_after),
    )


def pending_orders(db: Session, server_id: UUID) -> tuple[facts.DeploymentOrderV1, ...]:
    """Hand out the orders a server may still take up, lowest number first.
    What has been handed out can no longer be withdrawn."""
    server = db.get(Server, server_id)
    if server is None or server.status != ServerStatus.ACTIVE.value:
        return ()
    now = _control_now()
    rows = db.execute(
        select(Deployment)
        .where(
            Deployment.server_id == server_id,
            Deployment.status == DeploymentStatus.ORDERED.value,
        )
        .order_by(Deployment.order_number)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalars()
    open_rows = [
        row
        for row in rows
        if row.not_after is not None and _as_utc(row.not_after) > now
    ]
    for row in open_rows:
        row.sent_at = row.sent_at or now
    db.flush()
    return tuple(_order(db, row) for row in open_rows)


# ── Signing ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class ApprovedOrder:
    id: UUID
    order: facts.DeploymentOrderV1
    requested_by: str | None
    ordered_by: str | None
    second_person: bool


def unsigned_orders(db: Session) -> tuple[ApprovedOrder, ...]:
    """Approved, still open and not signed, oldest number first; locked."""
    now = _control_now()
    rows = db.execute(
        select(Deployment)
        .where(
            Deployment.status == DeploymentStatus.ORDERED.value,
            Deployment.signature.is_(None),
        )
        .order_by(Deployment.order_number)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalars()
    found = []
    for row in rows:
        if row.not_after is None or _as_utc(row.not_after) <= now:
            continue
        target = (
            None if row.target_id is None else db.get(DeploymentTarget, row.target_id)
        )
        found.append(
            ApprovedOrder(
                row.id,
                _order(db, row),
                row.requested_by,
                row.ordered_by,
                bool(target and target.second_person),
            )
        )
    return tuple(found)


def signed_since(db: Session, moment: datetime) -> int:
    return int(
        db.execute(
            select(func.count())
            .select_from(Deployment)
            .where(Deployment.signed_at >= moment)
        ).scalar_one()
    )


@dataclass(frozen=True, slots=True)
class SignedSummary:
    """What operators are told about one signed order. Value names, no values."""

    id: UUID
    order_number: int
    operation: str
    target: str
    from_image: str | None
    to_image: str | None
    value_names: tuple[str, ...]
    asked_by: str
    approved_by: str

    def text(self) -> str:
        lines = [f"{self.operation} on {self.target}, order {self.order_number}"]
        if self.to_image:
            lines.append(f"version: {self.from_image or 'not known'}")
            lines.append(f"becomes: {self.to_image}")
        if self.value_names:
            lines.append("values: " + ", ".join(self.value_names))
        lines.append(f"asked by {self.asked_by}, approved by {self.approved_by}")
        return "\n".join(lines)


def _operator(db: Session, ref: str | None) -> str:
    try:
        admin = db.get(PlatformAdmin, UUID((ref or "").rsplit(":", 1)[-1]))
    except ValueError:
        admin = None
    return admin.email if admin else (ref or "nobody")


def signed_summaries(db: Session, since: datetime) -> tuple[SignedSummary, ...]:
    rows = db.execute(
        select(Deployment)
        .where(Deployment.signed_at >= since)
        .order_by(Deployment.signed_at)
    ).scalars()
    found = []
    for row in rows:
        order = _order(db, row)
        server = db.get(Server, row.server_id)
        name = "" if server is None else server.name
        found.append(
            SignedSummary(
                row.id,
                order.order_number,
                order.operation,
                f"{order.environment} on {name}" if order.environment else name,
                order.expected_running_image,
                order.image,
                tuple(sorted(order.values)),
                _operator(db, row.requested_by),
                _operator(db, row.ordered_by),
            )
        )
    return tuple(found)


def record_signature(
    db: Session, deployment_id: UUID, payload: str, signature: str
) -> None:
    row = _lock_deployment(db, deployment_id)
    if row.status != DeploymentStatus.ORDERED or row.signature is not None:
        raise TransitionRefusedError("only an unsigned open order is signed")
    row.signed_payload, row.signature = payload, signature
    row.signed_at = _control_now()
    db.flush()
    # Audit only: the order was already announced when it was approved.
    write_platform_audit_event(
        db,
        actor_admin_id=None,
        action=AUDIT_ACTION_DEPLOYMENT,
        entity_type=_ENTITY_DEPLOYMENT,
        entity_id=str(row.id),
        details={"actor_ref": "signer", "signed_order_number": row.order_number},
    )


def refuse_unsigned(db: Session, deployment_id: UUID, reason: str) -> None:
    """An approval the signer does not accept ends the order."""
    _close(
        db,
        _lock_deployment(db, deployment_id),
        DeploymentStatus.CANCELLED,
        event_type=facts.DEPLOYMENT_CANCELLED_V1,
        actor_ref="signer",
        reason=f"not signed: {reason}",
    )


def signed_envelopes(db: Session, server_id: UUID) -> tuple[dict[str, str], ...]:
    """What a server is handed: only what the signer signed."""
    server = db.get(Server, server_id)
    if server is None or server.status != ServerStatus.ACTIVE.value:
        return ()
    now = _control_now()
    rows = db.execute(
        select(Deployment)
        .where(
            Deployment.server_id == server_id,
            Deployment.status == DeploymentStatus.ORDERED.value,
            Deployment.signature.is_not(None),
        )
        .order_by(Deployment.order_number)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalars()
    found = []
    for row in rows:
        if row.not_after is None or _as_utc(row.not_after) <= now:
            continue
        row.sent_at = row.sent_at or now
        found.append(
            {"payload": row.signed_payload or "", "signature": row.signature or ""}
        )
    db.flush()
    return tuple(found)


# ── Environments ────────────────────────────────────────────────────────────


def register_target(db: Session, command: RegisterTargetCommand) -> facts.TargetView:
    def handler(session: Session) -> Mapping[str, object]:
        existing = session.execute(
            select(DeploymentTarget).where(
                DeploymentTarget.target_ref == command.target_ref
            )
        ).scalar_one_or_none()
        if existing is not None:
            return {"id": str(existing.id)}
        row = DeploymentTarget(
            target_ref=command.target_ref,
            subject_ref=command.subject_ref,
            product_code=command.product_code,
            environment=command.environment,
            status=TargetStatus.REGISTERED.value,
            desired_revision=0,
            record_version=1,
        )
        session.add(row)
        session.flush()
        _audit_and_emit(
            session,
            action=AUDIT_ACTION_TARGET,
            event_type=facts.TARGET_REGISTERED_V1,
            entity_type=_ENTITY_TARGET,
            entity_id=str(row.id),
            actor_ref=command.actor_ref,
            details={
                "target_ref": row.target_ref,
                "subject_ref": row.subject_ref,
                "product_code": row.product_code,
                "environment": row.environment,
            },
        )
        return {"id": str(row.id)}

    outcome = process_once_platform(
        db,
        command_id=command.command_id,
        command_type="deployment.register_target",
        handler=handler,
    )
    row = db.get(DeploymentTarget, UUID(str(outcome.result["id"])))
    assert row is not None
    return _target_view(row)


def set_desired_state(db: Session, command: SetDesiredStateCommand) -> facts.TargetView:
    """Declare what an environment should converge on. The revision always
    rises: a proposal made before this is stale."""

    def handler(session: Session) -> Mapping[str, object]:
        row = _lock_target(session, command.target_id)
        _require_version(
            row.target_ref,
            status=row.status,
            version=row.record_version,
            expected=command.expected_version,
        )
        if row.status == TargetStatus.DECOMMISSIONED.value:
            raise TransitionRefusedError(f"target {row.target_ref} is decommissioned")
        _require_values(command.desired.spec)
        row.desired_release_ref = command.desired.release_ref
        row.desired_spec = dict(command.desired.spec)
        row.licence_ref = command.desired.licence_ref
        row.brand_profile_ref = command.desired.brand_profile_ref
        row.desired_images = image_set_payload(
            authorized_image_set(
                command.desired.images,
                where=f"desired state for target {row.target_ref}",
            )
        )
        row.desired_revision += 1
        if row.status == TargetStatus.REGISTERED.value:
            row.status = TargetStatus.ACTIVE.value
        row.record_version += 1
        session.flush()
        _audit_and_emit(
            session,
            action=AUDIT_ACTION_TARGET,
            event_type=facts.TARGET_DESIRED_STATE_SET_V1,
            entity_type=_ENTITY_TARGET,
            entity_id=str(row.id),
            actor_ref=command.actor_ref,
            details={
                "target_ref": row.target_ref,
                "release_ref": row.desired_release_ref,
                "licence_ref": row.licence_ref,
                "brand_profile_ref": row.brand_profile_ref,
                "desired_revision": row.desired_revision,
                "authorized_image_count": (
                    None if row.desired_images is None else len(row.desired_images)
                ),
            },
        )
        return {"id": str(row.id)}

    process_once_platform(
        db,
        command_id=command.command_id,
        command_type="deployment.set_desired_state",
        handler=handler,
    )
    row = db.get(DeploymentTarget, command.target_id)
    assert row is not None
    return _target_view(row)


def suspend_target(db: Session, command: TargetTransitionCommand) -> facts.TargetView:
    return _target_transition(
        db,
        command,
        scope="deployment.suspend_target",
        allowed=frozenset({TargetStatus.ACTIVE.value}),
        to=TargetStatus.SUSPENDED,
        event_type=facts.TARGET_SUSPENDED_V1,
    )


def resume_target(db: Session, command: TargetTransitionCommand) -> facts.TargetView:
    return _target_transition(
        db,
        command,
        scope="deployment.resume_target",
        allowed=frozenset({TargetStatus.SUSPENDED.value}),
        to=TargetStatus.ACTIVE,
        event_type=facts.TARGET_RESUMED_V1,
    )


def decommission_target(
    db: Session, command: TargetTransitionCommand
) -> facts.TargetView:
    """Retire an environment. Terminal; its history is kept."""
    return _target_transition(
        db,
        command,
        scope="deployment.decommission_target",
        allowed=frozenset(
            {
                TargetStatus.REGISTERED.value,
                TargetStatus.ACTIVE.value,
                TargetStatus.SUSPENDED.value,
            }
        ),
        to=TargetStatus.DECOMMISSIONED,
        event_type=facts.TARGET_DECOMMISSIONED_V1,
    )


def _target_transition(
    db: Session,
    command: TargetTransitionCommand,
    *,
    scope: str,
    allowed: frozenset[str],
    to: TargetStatus,
    event_type: str,
) -> facts.TargetView:
    def handler(session: Session) -> Mapping[str, object]:
        row = _lock_target(session, command.target_id)
        _require_version(
            row.target_ref,
            status=row.status,
            version=row.record_version,
            expected=command.expected_version,
        )
        if command.expected_status not in (None, row.status):
            raise ExpectedStateError(
                row.target_ref,
                expected_status=command.expected_status,
                actual_status=row.status,
                expected_version=command.expected_version,
                actual_version=row.record_version,
            )
        if row.status not in allowed:
            raise TransitionRefusedError(
                f"target {row.target_ref} is {row.status!r}; this transition "
                f"requires one of {sorted(allowed)}"
            )
        if to is TargetStatus.DECOMMISSIONED:
            active = _active_deployment(session, row.id)
            if active is not None:
                assert active.order_number is not None
                raise DeploymentInProgressError(
                    row.target_ref, active.id, active.order_number
                )
        previous = row.status
        row.status = to.value
        row.record_version += 1
        session.flush()
        _audit_and_emit(
            session,
            action=AUDIT_ACTION_TARGET,
            event_type=event_type,
            entity_type=_ENTITY_TARGET,
            entity_id=str(row.id),
            actor_ref=command.actor_ref,
            details={
                "target_ref": row.target_ref,
                "from_status": previous,
                "to_status": row.status,
                "reason": command.reason,
            },
        )
        return {"id": str(row.id)}

    process_once_platform(
        db, command_id=command.command_id, command_type=scope, handler=handler
    )
    row = db.get(DeploymentTarget, command.target_id)
    assert row is not None
    return _target_view(row)


# ── Servers ─────────────────────────────────────────────────────────────────


def _server_result(db: Session, server_id: UUID) -> facts.ServerView:
    row = db.get(Server, server_id)
    assert row is not None
    return _server_view(row)


def register_server(db: Session, command: RegisterServerCommand) -> facts.ServerView:
    _require_second_step("server.register", command.second_step_done)
    name = _require_match(_SERVER_NAME, command.name, "a server name")

    def handler(session: Session) -> Mapping[str, object]:
        if session.execute(
            select(Server.id).where(
                Server.name == name, Server.status != ServerStatus.REMOVED.value
            )
        ).first():
            raise TransitionRefusedError(f"a server named {name!r} already exists")
        # A machine added again still remembers the last number it accepted, so
        # a new record starts above every number any server has been given.
        floor = session.execute(select(func.max(Server.last_order_number))).scalar()
        row = Server(
            name=name,
            status=ServerStatus.PENDING.value,
            last_order_number=int(floor or 0),
            record_version=1,
        )
        session.add(row)
        session.flush()
        _audit_and_emit(
            session,
            action=AUDIT_ACTION_SERVER,
            event_type=facts.SERVER_REGISTERED_V1,
            entity_type=_ENTITY_SERVER,
            entity_id=str(row.id),
            actor_ref=command.actor_ref,
            details={"name": name},
        )
        return {"id": str(row.id)}

    outcome = process_once_platform(
        db,
        command_id=command.command_id,
        command_type="deployment.register_server",
        handler=handler,
    )
    return _server_result(db, UUID(str(outcome.result["id"])))


def confirm_server(db: Session, command: ConfirmServerCommand) -> facts.ServerView:
    _require_second_step("server.confirm", command.second_step_done)
    try:
        raw = base64.b64decode(command.public_key, validate=True)
    except (binascii.Error, ValueError):
        raise DeploymentControlError("a public key is base64") from None
    if not raw or len(command.public_key) > 512:
        raise DeploymentControlError("a public key is 1 to 512 base64 characters")
    fingerprint = f"sha256:{hashlib.sha256(raw).hexdigest()}"

    def handler(session: Session) -> Mapping[str, object]:
        row = _lock_server(session, command.server_id)
        _require_version(
            row.name,
            status=row.status,
            version=row.record_version,
            expected=command.expected_version,
        )
        if row.status != ServerStatus.PENDING.value:
            raise TransitionRefusedError(
                f"server {row.name!r} is {row.status!r}; only a pending server "
                "is confirmed"
            )
        if session.execute(
            select(Server.id).where(Server.key_fingerprint == fingerprint)
        ).first():
            raise TransitionRefusedError(
                "this key already belongs to a server record; an agent makes a "
                "new key when it is added again"
            )
        row.public_key = command.public_key
        row.key_fingerprint = fingerprint
        row.status = ServerStatus.ACTIVE.value
        row.record_version += 1
        session.flush()
        _audit_and_emit(
            session,
            action=AUDIT_ACTION_SERVER,
            event_type=facts.SERVER_CONFIRMED_V1,
            entity_type=_ENTITY_SERVER,
            entity_id=str(row.id),
            actor_ref=command.actor_ref,
            details={"name": row.name, "key_fingerprint": fingerprint},
        )
        return {"id": str(row.id)}

    process_once_platform(
        db,
        command_id=command.command_id,
        command_type="deployment.confirm_server",
        handler=handler,
    )
    return _server_result(db, command.server_id)


def _close(
    db: Session,
    row: Deployment,
    status: DeploymentStatus,
    *,
    event_type: str,
    actor_ref: str | None,
    reason: str | None = None,
) -> None:
    row.status = status.value
    row.record_version += 1
    if status is not DeploymentStatus.EXPIRED:
        row.finished_at = _control_now()
    db.flush()
    _audit_and_emit(
        db,
        action=AUDIT_ACTION_DEPLOYMENT,
        event_type=event_type,
        entity_type=_ENTITY_DEPLOYMENT,
        entity_id=str(row.id),
        actor_ref=actor_ref,
        details={
            "status": row.status,
            "order_number": row.order_number,
            **({} if reason is None else {"reason": reason}),
        },
    )


def _cancel_proposals(db: Session, *conditions: Any, actor_ref: str | None) -> None:
    for proposal in db.execute(
        select(Deployment)
        .where(Deployment.status == DeploymentStatus.PROPOSED.value, *conditions)
        .with_for_update()
    ).scalars():
        _close(
            db,
            proposal,
            DeploymentStatus.CANCELLED,
            event_type=facts.DEPLOYMENT_CANCELLED_V1,
            actor_ref=actor_ref,
        )


def remove_server(db: Session, command: RemoveServerCommand) -> facts.ServerView:
    """Stop trusting a server. Its active orders are abandoned: it can no longer
    report, so this is also the way out for a server that is lost. An order
    already running there is not stopped."""
    _require_second_step("server.remove", command.second_step_done)
    _require_actor(command.actor_ref, "removing a server")

    def handler(session: Session) -> Mapping[str, object]:
        row = _lock_server(session, command.server_id)
        _require_version(
            row.name,
            status=row.status,
            version=row.record_version,
            expected=command.expected_version,
        )
        if row.status == ServerStatus.REMOVED.value:
            raise TransitionRefusedError(f"server {row.name!r} is already removed")
        targets = session.execute(
            select(DeploymentTarget)
            .where(DeploymentTarget.server_id == row.id)
            .order_by(DeploymentTarget.id)
            .with_for_update()
        ).scalars()
        for target in targets:
            target.server_id = None
            target.record_version += 1
            _audit_and_emit(
                session,
                action=AUDIT_ACTION_TARGET,
                event_type=facts.TARGET_SERVER_ASSIGNED_V1,
                entity_type=_ENTITY_TARGET,
                entity_id=str(target.id),
                actor_ref=command.actor_ref,
                details={"from_server_id": str(row.id), "server_id": None},
            )
        for active in session.execute(
            select(Deployment)
            .where(
                Deployment.server_id == row.id,
                Deployment.status.in_(ACTIVE_DEPLOYMENT_STATUSES),
            )
            .with_for_update()
        ).scalars():
            _close(
                session,
                active,
                DeploymentStatus.ABANDONED,
                event_type=facts.DEPLOYMENT_ABANDONED_V1,
                actor_ref=command.actor_ref,
            )
        _cancel_proposals(
            session, Deployment.server_id == row.id, actor_ref=command.actor_ref
        )
        row.status = ServerStatus.REMOVED.value
        row.record_version += 1
        session.flush()
        _audit_and_emit(
            session,
            action=AUDIT_ACTION_SERVER,
            event_type=facts.SERVER_REMOVED_V1,
            entity_type=_ENTITY_SERVER,
            entity_id=str(row.id),
            actor_ref=command.actor_ref,
            details={"name": row.name, "reason": command.reason},
        )
        return {"id": str(row.id)}

    process_once_platform(
        db,
        command_id=command.command_id,
        command_type="deployment.remove_server",
        handler=handler,
    )
    return _server_result(db, command.server_id)


def assign_server(db: Session, command: AssignServerCommand) -> facts.TargetView:
    _require_second_step("server.assign", command.second_step_done)

    def handler(session: Session) -> Mapping[str, object]:
        server = _lock_server(session, command.server_id)
        _require_active_server(server)
        row = _lock_target(session, command.target_id)
        _require_version(
            row.target_ref,
            status=row.status,
            version=row.record_version,
            expected=command.expected_version,
        )
        if row.status == TargetStatus.DECOMMISSIONED.value:
            raise TransitionRefusedError(f"target {row.target_ref} is decommissioned")
        active = _active_deployment(session, row.id)
        if active is not None:
            assert active.order_number is not None
            raise DeploymentInProgressError(
                row.target_ref, active.id, active.order_number
            )
        _require_environment_name(row)
        previous = row.server_id
        row.server_id = server.id
        row.record_version += 1
        session.flush()
        _cancel_proposals(
            session, Deployment.target_id == row.id, actor_ref=command.actor_ref
        )
        _audit_and_emit(
            session,
            action=AUDIT_ACTION_TARGET,
            event_type=facts.TARGET_SERVER_ASSIGNED_V1,
            entity_type=_ENTITY_TARGET,
            entity_id=str(row.id),
            actor_ref=command.actor_ref,
            details={
                "from_server_id": None if previous is None else str(previous),
                "server_id": str(server.id),
            },
        )
        return {"id": str(row.id)}

    process_once_platform(
        db,
        command_id=command.command_id,
        command_type="deployment.assign_server",
        handler=handler,
    )
    row = db.get(DeploymentTarget, command.target_id)
    assert row is not None
    return _target_view(row)


# ── Deployments ─────────────────────────────────────────────────────────────


def _proposable(db: Session, target: DeploymentTarget, operation: str) -> Server:
    allowed = {TargetStatus.ACTIVE.value}
    if operation == Operation.REPORT:
        allowed |= {TargetStatus.REGISTERED.value, TargetStatus.SUSPENDED.value}
    if target.status not in allowed:
        raise TransitionRefusedError(
            f"target {target.target_ref} is {target.status!r}; {operation!r} "
            f"needs one of {sorted(allowed)}"
        )
    if target.server_id is None:
        raise TransitionRefusedError(f"target {target.target_ref} has no server")
    server = db.get(Server, target.server_id)
    assert server is not None
    _require_active_server(server)
    return server


def set_environment_rules(
    db: Session, command: SetEnvironmentRulesCommand
) -> facts.TargetView:
    """Whether a second person gives the go, and whether a deploy is confirmed."""
    _require_second_step("environment.rules", command.second_step_done)
    _require_actor(command.actor_ref, "changing an environment's rules")
    minutes = command.confirm_minutes
    if type(minutes) is not int or not 0 <= minutes <= _MOST_CONFIRM_MINUTES:
        raise DeploymentControlError(
            f"minutes to confirm are 0 to {_MOST_CONFIRM_MINUTES}"
        )

    def handler(session: Session) -> Mapping[str, object]:
        row = _lock_target(session, command.target_id)
        _require_version(
            row.target_ref,
            status=row.status,
            version=row.record_version,
            expected=command.expected_version,
        )
        row.second_person = command.second_person is True
        row.confirm_minutes = minutes
        row.record_version += 1
        session.flush()
        _audit_and_emit(
            session,
            action=AUDIT_ACTION_TARGET,
            event_type=facts.TARGET_RULES_SET_V1,
            entity_type=_ENTITY_TARGET,
            entity_id=str(row.id),
            actor_ref=command.actor_ref,
            details={
                "second_person": row.second_person,
                "confirm_minutes": row.confirm_minutes,
            },
        )
        return {"id": str(row.id)}

    process_once_platform(
        db,
        command_id=command.command_id,
        command_type="deployment.set_environment_rules",
        handler=handler,
    )
    found = get_target(db, command.target_id)
    assert found is not None
    return found


def _known_running(db: Session, target: DeploymentTarget) -> str:
    running = running_image(db, target.id)
    if running is None:
        raise TransitionRefusedError(
            f"the version running on {target.target_ref} is not known; send a "
            "report order first"
        )
    return running


def _changers(db: Session, target_id: UUID, server_id: UUID) -> list[Deployment]:
    """Orders that may have changed what runs or the database, newest first.
    Left out: what never started, what failed and said it changed nothing, and a
    repeat of the running image that changed nothing either."""
    found = []
    for row in db.execute(
        select(Deployment)
        .where(
            Deployment.target_id == target_id,
            Deployment.server_id == server_id,
            Deployment.operation.in_(_CHANGES_IMAGE),
            Deployment.order_number.is_not(None),
        )
        .order_by(Deployment.order_number.desc())
    ).scalars():
        if row.status in (DeploymentStatus.REFUSED, DeploymentStatus.CANCELLED):
            continue
        if row.status == DeploymentStatus.EXPIRED and row.started_at is None:
            continue
        if row.database_changed is False and row.status in (
            DeploymentStatus.FAILED_UNCHANGED,
            DeploymentStatus.WENT_BACK,
            DeploymentStatus.NEEDS_CHOICE,
        ):
            continue
        if (
            row.database_changed is False
            and row.status == DeploymentStatus.SUCCEEDED
            and row.image == row.expected_running_image
        ):
            continue
        found.append(row)
    return found


def _awaiting_choice(
    db: Session, target_id: UUID, server_id: UUID
) -> Deployment | None:
    changers = _changers(db, target_id, server_id)
    if changers and changers[0].status == DeploymentStatus.NEEDS_CHOICE:
        return changers[0]
    return None


def _require_no_open_choice(db: Session, target: DeploymentTarget) -> None:
    assert target.server_id is not None
    if _awaiting_choice(db, target.id, target.server_id) is not None:
        raise TransitionRefusedError(
            f"the last deploy of {target.target_ref} waits for a choice: try it "
            "again or restore"
        )


def _serving(db: Session, target: DeploymentTarget) -> str | None:
    """What an order expects to find serving: nothing while a choice is open."""
    assert target.server_id is not None
    if _awaiting_choice(db, target.id, target.server_id) is not None:
        return None
    return _known_running(db, target)


def _go_back_source(db: Session, target: DeploymentTarget, running: str) -> Deployment:
    """The deploy that brought the running image in, if it can be undone: it
    must be the newest order that may have changed the database."""
    assert target.server_id is not None
    changers = _changers(db, target.id, target.server_id)
    newest = changers[0] if changers else None
    if (
        newest is None
        or newest.operation not in _DEPLOYS
        or newest.status != DeploymentStatus.SUCCEEDED
        or newest.image != running
        or newest.expected_running_image == running
    ):
        raise TransitionRefusedError(
            "there is no previous version that was tried on this database"
        )
    if newest.closes_app is not False:
        raise TransitionRefusedError(
            "the previous version cannot run on the changed database; restore "
            "the backup instead"
        )
    return newest


def _version_before(db: Session, deploy: Deployment) -> str | None:
    """What ran before a deploy. A repeat of a stopped one found nothing serving,
    so the first attempt says."""
    row: Deployment | None = deploy
    while row is not None and row.expected_running_image is None:
        row = (
            db.get(Deployment, row.source_deployment_id)
            if row.operation == Operation.TRY_AGAIN and row.source_deployment_id
            else None
        )
    return None if row is None else row.expected_running_image


def _require_restorable(
    db: Session, target: DeploymentTarget, source: Deployment
) -> None:
    """Only the newest backup, taken by a closed deploy, while nothing but an
    unsuccessful restore of it has changed the database since."""
    assert target.server_id is not None
    newest = db.execute(
        select(Deployment.id)
        .where(
            Deployment.target_id == target.id,
            Deployment.server_id == target.server_id,
            Deployment.operation.in_(_DEPLOYS),
            Deployment.backup_ref.is_not(None),
        )
        .order_by(Deployment.order_number.desc())
        .limit(1)
    ).scalar_one_or_none()
    assert source.order_number is not None
    untouched = all(
        row.operation == Operation.RESTORE
        and row.source_deployment_id == source.id
        and row.status != DeploymentStatus.SUCCEEDED
        for row in _changers(db, target.id, target.server_id)
        if row.order_number is not None and row.order_number > source.order_number
    )
    if (
        newest != source.id
        or not untouched
        or _version_before(db, source) is None
        or not (
            source.status == DeploymentStatus.NEEDS_CHOICE
            or (
                source.status == DeploymentStatus.SUCCEEDED
                and source.closes_app is True
            )
        )
    ):
        raise TransitionRefusedError(
            "only the backup of the newest closed deploy can be restored, and "
            "only while nothing else has changed the database"
        )


def _add_proposal(
    session: Session,
    target: DeploymentTarget,
    server: Server,
    *,
    operation: str,
    image: str | None,
    expected: str | None,
    actor_ref: str | None,
    source: Deployment | None = None,
    source_commit: str | None = None,
) -> Mapping[str, object]:
    repeat = source if operation == Operation.TRY_AGAIN else None
    row = Deployment(
        target_id=target.id,
        server_id=server.id,
        operation=operation,
        status=DeploymentStatus.PROPOSED.value,
        image=image,
        expected_running_image=expected,
        desired_revision=target.desired_revision,
        desired_spec=dict(target.desired_spec or {}),
        source_deployment_id=None if source is None else source.id,
        backup_ref=(
            source.backup_ref
            if source is not None and operation == Operation.RESTORE
            else None
        ),
        source_commit=source_commit,
        prepare_id=None if repeat is None else repeat.prepare_id,
        closes_app=None if repeat is None else repeat.closes_app,
        requested_by=actor_ref,
        record_version=1,
    )
    session.add(row)
    session.flush()
    _audit_and_emit(
        session,
        action=AUDIT_ACTION_DEPLOYMENT,
        event_type=facts.DEPLOYMENT_PROPOSED_V1,
        entity_type=_ENTITY_DEPLOYMENT,
        entity_id=str(row.id),
        actor_ref=actor_ref,
        details={
            "target_ref": target.target_ref,
            "operation": operation,
            "image": image,
            "expected_running_image": expected,
            "desired_revision": target.desired_revision,
        },
    )
    return {"id": str(row.id)}


def _active_like(db: Session, row: Deployment) -> Deployment | None:
    """The active order that shares this one's place: its environment, or its
    server's agent."""
    if row.target_id is not None:
        return _active_deployment(db, row.target_id)
    return db.execute(
        select(Deployment).where(
            Deployment.server_id == row.server_id,
            Deployment.target_id.is_(None),
            Deployment.status.in_(ACTIVE_DEPLOYMENT_STATUSES),
        )
    ).scalar_one_or_none()


def _make_room(
    db: Session,
    row: Deployment,
    name: str,
    *,
    now: datetime,
    actor_ref: str | None,
) -> None:
    """An agent update runs alone on its server, an app order alone on its
    environment. An active order nobody took up in time is ended here."""
    others = db.execute(
        select(Deployment).where(
            Deployment.server_id == row.server_id,
            Deployment.status.in_(ACTIVE_DEPLOYMENT_STATUSES),
        )
    ).scalars()
    blocking = [
        other
        for other in others
        if row.target_id is None
        or other.target_id is None
        or other.target_id == row.target_id
    ]
    moved = _active_like(db, row)
    if moved is not None and moved not in blocking:
        blocking.append(moved)
    for active in blocking:
        assert active.order_number is not None
        if not _untaken(active, now):
            raise DeploymentInProgressError(name, active.id, active.order_number)
        _close(
            db,
            active,
            DeploymentStatus.EXPIRED,
            event_type=facts.DEPLOYMENT_EXPIRED_V1,
            actor_ref=actor_ref,
        )


def _deployment_result(db: Session, deployment_id: UUID) -> facts.DeploymentView:
    view = get_deployment(db, deployment_id)
    assert view is not None
    return view


def _require_commit(value: str | None) -> str:
    if value is None or not _COMMIT.fullmatch(value):
        raise DeploymentControlError("name the commit the image is built from")
    return value


def propose_deployment(
    db: Session, command: ProposeDeploymentCommand
) -> facts.DeploymentView:
    """Write down an order that needs no earlier one. Nothing is sent yet."""
    operation = command.operation
    if operation not in (*_NO_IMAGE, Operation.PREPARE, Operation.DEPLOY):
        raise DeploymentControlError(
            "propose takes report, prepare, deploy, back_up or rehearse_backup; "
            "the others have their own commands"
        )
    if operation in _NO_IMAGE:
        if command.image is not None:
            raise DeploymentControlError(f"a {operation} order names no image")
        if command.source_commit is not None:
            raise DeploymentControlError(f"a {operation} order names no commit")
    else:
        _require_image(command.image)
        _require_commit(command.source_commit)

    def handler(session: Session) -> Mapping[str, object]:
        target = _lock_target(session, command.target_id)
        server = _proposable(session, target, operation)
        expected = None
        if operation != Operation.REPORT:
            _require_no_open_choice(session, target)
            expected = _known_running(session, target)
        return _add_proposal(
            session,
            target,
            server,
            operation=str(Operation(operation)),
            image=command.image,
            expected=expected,
            actor_ref=command.actor_ref,
            source_commit=command.source_commit,
        )

    outcome = process_once_platform(
        db,
        command_id=command.command_id,
        command_type="deployment.propose",
        handler=handler,
    )
    return _deployment_result(db, UUID(str(outcome.result["id"])))


def go_back(db: Session, command: GoBackCommand) -> facts.DeploymentView:
    """Propose a return to the recorded previous version."""

    def handler(session: Session) -> Mapping[str, object]:
        target = _lock_target(session, command.target_id)
        server = _proposable(session, target, Operation.GO_BACK.value)
        running = _known_running(session, target)
        source = _go_back_source(session, target, running)
        return _add_proposal(
            session,
            target,
            server,
            operation=Operation.GO_BACK.value,
            image=source.expected_running_image,
            expected=running,
            actor_ref=command.actor_ref,
            source=source,
        )

    outcome = process_once_platform(
        db,
        command_id=command.command_id,
        command_type="deployment.go_back",
        handler=handler,
    )
    return _deployment_result(db, UUID(str(outcome.result["id"])))


def try_again(db: Session, command: TryAgainCommand) -> facts.DeploymentView:
    """Propose the stopped closed deploy once more, with today's values."""

    def handler(session: Session) -> Mapping[str, object]:
        target = _lock_target(session, command.target_id)
        server = _proposable(session, target, Operation.TRY_AGAIN.value)
        source = _awaiting_choice(session, target.id, server.id)
        if source is None or source.operation not in _DEPLOYS:
            raise TransitionRefusedError(
                "only a deploy that asks for a choice can be tried again"
            )
        return _add_proposal(
            session,
            target,
            server,
            operation=Operation.TRY_AGAIN.value,
            image=source.image,
            # The app is closed: nothing serves.
            expected=None,
            actor_ref=command.actor_ref,
            source=source,
            source_commit=source.source_commit,
        )

    outcome = process_once_platform(
        db,
        command_id=command.command_id,
        command_type="deployment.try_again",
        handler=handler,
    )
    return _deployment_result(db, UUID(str(outcome.result["id"])))


def confirm_deployment(
    db: Session, command: ConfirmDeploymentCommand
) -> facts.DeploymentView:
    """Propose telling the server that the newest deploy works."""
    _require_actor(command.actor_ref, "a confirmation")

    def handler(session: Session) -> Mapping[str, object]:
        target = _lock_target(session, command.target_id)
        server = _proposable(session, target, Operation.CONFIRM.value)
        running = _known_running(session, target)
        return _add_proposal(
            session,
            target,
            server,
            operation=Operation.CONFIRM.value,
            image=None,
            expected=running,
            actor_ref=command.actor_ref,
            source=_confirmable(session, target, running),
        )

    outcome = process_once_platform(
        db,
        command_id=command.command_id,
        command_type="deployment.confirm",
        handler=handler,
    )
    return _deployment_result(db, UUID(str(outcome.result["id"])))


def _confirmable(db: Session, target: DeploymentTarget, running: str) -> Deployment:
    assert target.server_id is not None
    changers = _changers(db, target.id, target.server_id)
    if (
        not changers
        or changers[0].operation not in _DEPLOYS
        or changers[0].status != DeploymentStatus.SUCCEEDED
        or changers[0].image != running
        or changers[0].confirm_by is None
        or changers[0].confirmed_at is not None
    ):
        raise TransitionRefusedError("there is no newest deploy to confirm")
    return changers[0]


def update_agent(db: Session, command: UpdateAgentCommand) -> facts.DeploymentView:
    """Propose replacing the agent on a server. Never together with an app."""
    _require_actor(command.actor_ref, "an agent update")
    _require_image(command.image)
    _require_commit(command.source_commit)

    def handler(session: Session) -> Mapping[str, object]:
        server = _lock_server(session, command.server_id)
        _require_active_server(server)
        row = Deployment(
            target_id=None,
            server_id=server.id,
            operation=Operation.UPDATE_AGENT.value,
            status=DeploymentStatus.PROPOSED.value,
            image=command.image,
            source_commit=command.source_commit,
            desired_revision=0,
            desired_spec={},
            requested_by=command.actor_ref,
            record_version=1,
        )
        session.add(row)
        session.flush()
        _audit_and_emit(
            session,
            action=AUDIT_ACTION_DEPLOYMENT,
            event_type=facts.DEPLOYMENT_PROPOSED_V1,
            entity_type=_ENTITY_DEPLOYMENT,
            entity_id=str(row.id),
            actor_ref=command.actor_ref,
            details={
                "server_id": str(server.id),
                "operation": row.operation,
                "image": row.image,
            },
        )
        return {"id": str(row.id)}

    outcome = process_once_platform(
        db,
        command_id=command.command_id,
        command_type="deployment.update_agent",
        handler=handler,
    )
    return _deployment_result(db, UUID(str(outcome.result["id"])))


def restore(db: Session, command: RestoreCommand) -> facts.DeploymentView:
    """Propose restoring the backup a deploy took, on the version before it."""
    _require_actor(command.actor_ref, "a restore")
    if not command.reason.strip():
        raise DeploymentControlError("say why the newer work is given up")

    def handler(session: Session) -> Mapping[str, object]:
        source = session.get(Deployment, command.deployment_id)
        if source is None:
            raise TransitionRefusedError(
                f"deployment {command.deployment_id} not found"
            )
        if source.target_id is None:
            raise TransitionRefusedError("an agent update is not restored")
        target = _lock_target(session, source.target_id)
        server = _proposable(session, target, Operation.RESTORE.value)
        if command.confirm_environment != target.target_ref:
            raise TransitionRefusedError(
                "restoring loses newer work: type the environment's name exactly"
            )
        _require_restorable(session, target, source)
        write_platform_audit_event(
            session,
            actor_admin_id=None,
            action=AUDIT_ACTION_DEPLOYMENT,
            entity_type=_ENTITY_TARGET,
            entity_id=str(target.id),
            details={
                "restore_asked_by": command.actor_ref,
                "reason": command.reason.strip(),
                "source_deployment_id": str(source.id),
            },
        )
        return _add_proposal(
            session,
            target,
            server,
            operation=Operation.RESTORE.value,
            image=_version_before(session, source),
            expected=_serving(session, target),
            actor_ref=command.actor_ref,
            source=source,
        )

    outcome = process_once_platform(
        db,
        command_id=command.command_id,
        command_type="deployment.restore",
        handler=handler,
    )
    return _deployment_result(db, UUID(str(outcome.result["id"])))


def _valid_prepare(
    db: Session, row: Deployment, *, validity: timedelta, now: datetime
) -> Deployment:
    prepared = db.execute(
        select(Deployment)
        .where(
            Deployment.target_id == row.target_id,
            Deployment.server_id == row.server_id,
            Deployment.operation == Operation.PREPARE.value,
            Deployment.image == row.image,
            Deployment.order_number.is_not(None),
        )
        .order_by(Deployment.order_number.desc())
        .limit(1)
    ).scalar_one_or_none()
    ended = prepared is not None and any(
        later.order_number is not None
        and prepared.order_number is not None
        and later.order_number > prepared.order_number
        and later.status not in (DeploymentStatus.REFUSED, DeploymentStatus.CANCELLED)
        and not (later.status == DeploymentStatus.EXPIRED and later.started_at is None)
        for later in db.execute(
            select(Deployment).where(
                Deployment.target_id == row.target_id,
                Deployment.operation.in_(_CHANGES_IMAGE),
                Deployment.order_number.is_not(None),
            )
        ).scalars()
    )
    if (
        prepared is None
        or ended
        or prepared.status != DeploymentStatus.SUCCEEDED
        or prepared.finished_at is None
        or _as_utc(prepared.finished_at) < now - validity
        or prepared.expected_running_image != row.expected_running_image
        or prepared.desired_revision != row.desired_revision
        or prepared.source_commit != row.source_commit
    ):
        raise TransitionRefusedError(
            "prepare this image first: the last prepare must have succeeded "
            "recently, with nothing deployed since, on the same running "
            "version and values"
        )
    return prepared


def _require_still_true(
    db: Session,
    row: Deployment,
    server: Server,
    target: DeploymentTarget,
    *,
    validity: timedelta,
    now: datetime,
) -> None:
    """What was proposed for an environment still holds at the press."""
    if _proposable(db, target, row.operation).id != row.server_id:
        raise TransitionRefusedError("the environment moved to another server")
    _require_environment_name(target)
    if row.operation != Operation.REPORT and row.expected_running_image != _serving(
        db, target
    ):
        raise TransitionRefusedError(
            "the running version changed since this was proposed"
        )
    if row.operation in (
        Operation.PREPARE,
        Operation.DEPLOY,
        Operation.BACK_UP,
        Operation.REHEARSE_BACKUP,
    ):
        _require_no_open_choice(db, target)
    if row.operation in (*_DEPLOYS, Operation.PREPARE):
        if target.desired_revision != row.desired_revision:
            raise TransitionRefusedError("the values changed since this was proposed")
        _require_values(row.desired_spec)
    if row.operation == Operation.DEPLOY:
        prepared = _valid_prepare(db, row, validity=validity, now=now)
        row.closes_app = prepared.closes_app
        row.prepare_id = prepared.prepare_id
    elif row.source_deployment_id:
        source = db.get(Deployment, row.source_deployment_id)
        assert source is not None
        if row.operation == Operation.RESTORE:
            _require_restorable(db, target, source)
            return
        if row.operation == Operation.GO_BACK:
            found = _go_back_source(db, target, _known_running(db, target))
        elif row.operation == Operation.CONFIRM:
            found = _confirmable(db, target, _known_running(db, target))
        else:
            choice = _awaiting_choice(db, target.id, server.id)
            if choice is None:
                raise TransitionRefusedError("that deploy no longer asks for a choice")
            found = choice
        if found.id != source.id:
            raise TransitionRefusedError(
                "something else was deployed since this was proposed"
            )


def start_deployment(
    db: Session, command: StartDeploymentCommand
) -> facts.DeploymentView:
    """`proposed → ordered`: number the order, after checking that what was
    proposed is still true. This press is the approval."""
    _require_actor(command.actor_ref, "a start")

    def handler(session: Session) -> Mapping[str, object]:
        located = session.get(Deployment, command.deployment_id)
        if located is None:
            raise TransitionRefusedError(
                f"deployment {command.deployment_id} not found"
            )
        server = _lock_server(session, located.server_id)
        target = (
            None
            if located.target_id is None
            else _lock_target(session, located.target_id)
        )
        row = _lock_deployment(session, command.deployment_id)
        _require_version(
            f"deployment {row.id}",
            status=row.status,
            version=row.record_version,
            expected=command.expected_version,
        )
        if row.status != DeploymentStatus.PROPOSED:
            raise TransitionRefusedError(
                f"deployment {row.id} is {row.status!r}; only a proposed one "
                "is started"
            )
        if row.operation in SECOND_STEP_ACTIONS:
            _require_second_step(row.operation, command.second_step_done)
            if (
                target is not None
                and target.second_person
                and row.requested_by in (None, command.actor_ref)
            ):
                raise SecondPersonRequiredError(
                    f"{target.target_ref} wants the go from someone other than "
                    "the person who asked"
                )
        now = _control_now()
        _make_room(
            session,
            row,
            server.name if target is None else target.target_ref,
            now=now,
            actor_ref=command.actor_ref,
        )
        if target is None:
            _require_active_server(server)
        else:
            _require_still_true(
                session,
                row,
                server,
                target,
                validity=command.prepare_validity,
                now=now,
            )
        # Never below the clock: after a restore of this database the counter is
        # old, and a server must not be given a number it has already seen.
        server.last_order_number = max(
            server.last_order_number + 1, int(now.timestamp())
        )
        row.order_number = server.last_order_number
        if target is not None and row.operation in _DEPLOYS:
            row.confirm_seconds = target.confirm_minutes * 60
        row.status = DeploymentStatus.ORDERED.value
        row.ordered_at = now
        row.not_after = now + command.order_lifetime
        row.ordered_by = command.actor_ref
        row.record_version += 1
        session.flush()
        _audit_and_emit(
            session,
            action=AUDIT_ACTION_DEPLOYMENT,
            event_type=facts.DEPLOYMENT_ORDERED_V1,
            entity_type=_ENTITY_DEPLOYMENT,
            entity_id=str(row.id),
            actor_ref=command.actor_ref,
            details={
                "target_ref": None if target is None else target.target_ref,
                "server_id": str(server.id),
                "order_number": row.order_number,
                "operation": row.operation,
                "image": row.image,
            },
        )
        return {"id": str(row.id)}

    process_once_platform(
        db,
        command_id=command.command_id,
        command_type="deployment.start",
        handler=handler,
    )
    return _deployment_result(db, command.deployment_id)


def _untaken(row: Deployment, now: datetime) -> bool:
    return (
        row.status == DeploymentStatus.ORDERED
        and row.not_after is not None
        and _as_utc(row.not_after) < now
    )


def expire_overdue(db: Session, *, actor_ref: str | None = None) -> int:
    """For a worker: end every order no server took up in time."""
    now = _control_now()
    ended = 0
    for row in db.execute(
        select(Deployment)
        .where(Deployment.status == DeploymentStatus.ORDERED.value)
        .with_for_update(skip_locked=True)
    ).scalars():
        if _untaken(row, now):
            _close(
                db,
                row,
                DeploymentStatus.EXPIRED,
                event_type=facts.DEPLOYMENT_EXPIRED_V1,
                actor_ref=actor_ref,
            )
            ended += 1
    return ended


def abandon_deployment(db: Session, command: AbandonCommand) -> facts.DeploymentView:
    """End one running order by hand. What the server did is not known."""
    _require_second_step("abandon", command.second_step_done)
    _require_actor(command.actor_ref, "abandoning an order")
    if not command.reason.strip():
        raise DeploymentControlError("say why the order is abandoned")

    def handler(session: Session) -> Mapping[str, object]:
        row = _lock_deployment(session, command.deployment_id)
        _require_version(
            f"deployment {row.id}",
            status=row.status,
            version=row.record_version,
            expected=command.expected_version,
        )
        if row.status != DeploymentStatus.RUNNING:
            raise TransitionRefusedError(
                f"deployment {row.id} is {row.status!r}; only a running order "
                "is abandoned"
            )
        _close(
            session,
            row,
            DeploymentStatus.ABANDONED,
            event_type=facts.DEPLOYMENT_ABANDONED_V1,
            actor_ref=command.actor_ref,
            reason=command.reason,
        )
        return {"id": str(row.id)}

    process_once_platform(
        db,
        command_id=command.command_id,
        command_type="deployment.abandon",
        handler=handler,
    )
    return _deployment_result(db, command.deployment_id)


def _end_unstarted(
    db: Session,
    command: DeploymentCommand,
    *,
    scope: str,
    required: DeploymentStatus,
    to: DeploymentStatus,
    event_type: str,
) -> facts.DeploymentView:
    def handler(session: Session) -> Mapping[str, object]:
        row = _lock_deployment(session, command.deployment_id)
        _require_version(
            f"deployment {row.id}",
            status=row.status,
            version=row.record_version,
            expected=command.expected_version,
        )
        if row.status != required:
            raise TransitionRefusedError(
                f"deployment {row.id} is {row.status!r}, not {required.value!r}"
            )
        if to is DeploymentStatus.EXPIRED:
            assert row.not_after is not None
            if _control_now() <= _as_utc(row.not_after):
                raise TransitionRefusedError(
                    f"deployment {row.id} can still be taken up by its server"
                )
        _close(session, row, to, event_type=event_type, actor_ref=command.actor_ref)
        return {"id": str(row.id)}

    process_once_platform(
        db, command_id=command.command_id, command_type=scope, handler=handler
    )
    return _deployment_result(db, command.deployment_id)


def cancel_deployment(db: Session, command: DeploymentCommand) -> facts.DeploymentView:
    """Drop a proposal. An ordered deployment cannot be called back."""
    return _end_unstarted(
        db,
        command,
        scope="deployment.cancel",
        required=DeploymentStatus.PROPOSED,
        to=DeploymentStatus.CANCELLED,
        event_type=facts.DEPLOYMENT_CANCELLED_V1,
    )


def withdraw_deployment(
    db: Session, command: DeploymentCommand
) -> facts.DeploymentView:
    """Take an order back: a proposal, or one no server has been handed yet.
    Once handed out it may already run, and the server says how it ends."""
    _require_actor(command.actor_ref, "withdrawing an order")

    def handler(session: Session) -> Mapping[str, object]:
        row = _lock_deployment(session, command.deployment_id)
        _require_version(
            f"deployment {row.id}",
            status=row.status,
            version=row.record_version,
            expected=command.expected_version,
        )
        unsent = row.status == DeploymentStatus.ORDERED and row.sent_at is None
        if row.status != DeploymentStatus.PROPOSED and not unsent:
            raise TransitionRefusedError(
                "the server already has this order; it will say how it ends"
            )
        _close(
            session,
            row,
            DeploymentStatus.CANCELLED,
            event_type=facts.DEPLOYMENT_CANCELLED_V1,
            actor_ref=command.actor_ref,
        )
        return {"id": str(row.id)}

    process_once_platform(
        db,
        command_id=command.command_id,
        command_type="deployment.withdraw",
        handler=handler,
    )
    return _deployment_result(db, command.deployment_id)


def expire_deployment(db: Session, command: DeploymentCommand) -> facts.DeploymentView:
    """Release an environment whose order no server took up in time. A report
    that arrives later is still recorded."""
    return _end_unstarted(
        db,
        command,
        scope="deployment.expire",
        required=DeploymentStatus.ORDERED,
        to=DeploymentStatus.EXPIRED,
        event_type=facts.DEPLOYMENT_EXPIRED_V1,
    )


# ── Server reports ──────────────────────────────────────────────────────────


def _reported_deployment(
    db: Session, *, server_id: UUID, order_number: int
) -> Deployment:
    """The deployment a proven server may report on, locked. The number is the
    server's own, so nothing of another server can be named."""
    row = db.execute(
        select(Deployment)
        .where(
            Deployment.server_id == server_id,
            Deployment.order_number == order_number,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    # Read after the lock, so a removal that held it is seen.
    status = db.execute(
        select(Server.status).where(Server.id == server_id)
    ).scalar_one_or_none()
    if status != ServerStatus.ACTIVE.value:
        raise ReportRefusedError("reports are accepted from active servers only")
    if row is None:
        raise ReportRefusedError("this server has no such order")
    return row


def report_step(db: Session, report: StepReport) -> facts.DeploymentView:
    """Append one step. Late and out-of-order steps are kept; the same step in
    the same state twice is one."""
    if not _CODE.fullmatch(report.step):
        raise ReportRefusedError("that is not a step name")
    if report.state not in set(StepState):
        raise ReportRefusedError("that is not a step state")
    row = _reported_deployment(
        db, server_id=report.server_id, order_number=report.order_number
    )
    existing = db.execute(
        select(DeploymentStep.id).where(
            DeploymentStep.deployment_id == row.id,
            DeploymentStep.name == report.step,
            DeploymentStep.state == report.state,
        )
    ).first()
    if existing is not None:
        return _deployment_result(db, row.id)
    db.add(
        DeploymentStep(
            deployment_id=row.id,
            name=report.step,
            state=report.state,
            reported_at=report.time,
        )
    )
    revived = row.status == DeploymentStatus.EXPIRED and _active_like(db, row) is None
    if row.status == DeploymentStatus.ORDERED or revived:
        row.status = DeploymentStatus.RUNNING.value
        row.started_at = row.started_at or _control_now()
        row.record_version += 1
    elif row.status == DeploymentStatus.EXPIRED and row.started_at is None:
        # Another order is active too: keep both visible.
        row.started_at = _control_now()
        row.record_version += 1
    db.flush()
    _audit_and_emit(
        db,
        action=AUDIT_ACTION_DEPLOYMENT,
        event_type=facts.DEPLOYMENT_STEP_V1,
        entity_type=_ENTITY_DEPLOYMENT,
        entity_id=str(row.id),
        actor_ref=f"server:{report.server_id}",
        details={
            "order_number": row.order_number,
            "name": report.step,
            "state": report.state,
        },
    )
    return _deployment_result(db, row.id)


_PREPARE_ONLY = ("prepare_id", "closes_app", "measured", "free_space")


def _check_finish(row: Deployment, report: FinishReport) -> None:
    result, operation = report.result, row.operation
    state = report.database_state
    if state not in _DATABASE_STATES or (state != "unchanged") != bool(
        report.database_changed
    ):
        raise ReportRefusedError("the two answers about the database disagree")
    if report.restore_loses_work_since is not None and (
        result == DeploymentStatus.REFUSED or operation not in _CHANGES_IMAGE
    ):
        raise ReportRefusedError("that order leaves no restore to speak of")
    if report.confirm_by is not None and not (
        operation in _DEPLOYS
        and row.confirm_seconds
        and (
            result == DeploymentStatus.SUCCEEDED
            or (result == DeploymentStatus.WENT_BACK and row.confirm_by is not None)
        )
    ):
        raise ReportRefusedError("that order waits for no confirmation")
    if result == DeploymentStatus.REFUSED:
        if report.code is None or not _CODE.fullmatch(report.code):
            raise ReportRefusedError("a refused order says why, with a code")
        if report.database_changed or any(
            getattr(report, name) is not None
            for name in (
                "running_image",
                "backup_ref",
                "backup_time",
                "reopened_at",
                *_PREPARE_ONLY,
            )
        ):
            raise ReportRefusedError("a refused order did nothing and reports nothing")
        return
    if report.code is not None:
        raise ReportRefusedError("only a refused order carries a code")
    if operation != Operation.PREPARE and any(
        getattr(report, name) is not None for name in _PREPARE_ONLY
    ):
        raise ReportRefusedError("only a prepare reports what it measured")
    if report.database_changed and operation in _DATABASE_KEPT:
        raise ReportRefusedError("that order changes no database")
    takes_backup = operation in (*_DEPLOYS, Operation.BACK_UP)
    if not takes_backup and (report.backup_ref or report.backup_time):
        raise ReportRefusedError("that order takes no backup")
    if report.reopened_at is not None and operation not in (
        *_DEPLOYS,
        Operation.RESTORE,
    ):
        raise ReportRefusedError("that order closes nothing")
    if report.backup_ref is not None and not _BACKUP_REF.fullmatch(report.backup_ref):
        raise ReportRefusedError("that is not a backup reference")
    back = (DeploymentStatus.FAILED_UNCHANGED, DeploymentStatus.WENT_BACK)
    # Nothing may be serving: the app is closed, or what ran before is not known.
    may_be_silent = result in (
        DeploymentStatus.ABANDONED,
        DeploymentStatus.NEEDS_CHOICE,
    ) or (result in back and row.expected_running_image is None)
    running = (
        None
        if report.running_image is None and may_be_silent
        else _require_reported_image(report.running_image)
    )
    if result == DeploymentStatus.ABANDONED:
        return
    puts_image = operation in (*_CHANGES_IMAGE, Operation.UPDATE_AGENT)
    if result == DeploymentStatus.SUCCEEDED and puts_image and running != row.image:
        raise ReportRefusedError(
            "a successful change must report the ordered image as running"
        )
    if result in back and row.expected_running_image not in (None, running):
        raise ReportRefusedError("a failed order leaves the version it started from")
    if result == DeploymentStatus.FAILED_UNCHANGED and report.database_changed:
        raise ReportRefusedError("unchanged means the database too")
    if result == DeploymentStatus.WENT_BACK and operation not in (
        *_DEPLOYS,
        Operation.GO_BACK,
        Operation.UPDATE_AGENT,
    ):
        raise ReportRefusedError("only a deploy, go-back or agent update goes back")
    if result == DeploymentStatus.NEEDS_CHOICE:
        if operation == Operation.RESTORE:
            return
        if (
            operation not in _DEPLOYS
            or not report.database_changed
            or row.closes_app is not True
            or running not in (None, row.expected_running_image)
        ):
            raise ReportRefusedError(
                "only a closed deploy that changed the database asks for a choice"
            )
    if operation == Operation.PREPARE and result == DeploymentStatus.SUCCEEDED:
        if report.closes_app is None or report.prepare_id is None:
            raise ReportRefusedError(
                "a successful prepare names itself and says whether the app closes"
            )
        if not _PREPARE_ID.fullmatch(report.prepare_id):
            raise ReportRefusedError("that is not a prepare id")


def _require_reported_image(value: str | None) -> str:
    try:
        return _require_image(value)
    except DeploymentControlError as exc:
        raise ReportRefusedError(str(exc)) from None


def _finished_facts(report: FinishReport) -> dict[str, Any]:
    """The report as the row's columns, which is also how a repeat is compared."""
    return {
        "status": report.result,
        "database_changed": report.database_changed,
        "running_image": report.running_image,
        "result_code": report.code,
        "backup_ref": report.backup_ref,
        "backup_at": report.backup_time,
        "reopened_at": report.reopened_at,
        "prepare_id": report.prepare_id,
        "closes_app": report.closes_app,
        "measured": None if report.measured is None else dict(report.measured),
        "free_bytes": report.free_space,
        "database_state": report.database_state,
        "restore_loses_work_since": report.restore_loses_work_since,
        "confirm_by": report.confirm_by,
    }


def _same(stored: Any, reported: Any) -> bool:
    if isinstance(stored, datetime) and isinstance(reported, datetime):
        return _as_utc(stored) == _as_utc(reported)
    return bool(stored == reported)


def finish_deployment(db: Session, report: FinishReport) -> facts.DeploymentView:
    """Record how an order ended. The same report again changes nothing."""
    if report.result not in _RESULTS:
        raise ReportRefusedError("that is not a result a server reports")
    row = _reported_deployment(
        db, server_id=report.server_id, order_number=report.order_number
    )
    _check_finish(row, report)
    values = _finished_facts(report)
    # A deploy row already carries what was shown to the person; only the
    # server's own answers are written.
    if row.operation != Operation.PREPARE:
        del values["prepare_id"], values["closes_app"]
    if row.operation == Operation.RESTORE:
        del values["backup_ref"]

    if (
        row.status == DeploymentStatus.SUCCEEDED
        and report.result == DeploymentStatus.WENT_BACK
        and row.confirm_by is not None
        and row.confirmed_at is None
    ):
        return _went_back_unconfirmed(db, row, report, values)
    if row.status in _RESULTS:
        if not all(_same(getattr(row, k), v) for k, v in values.items()):
            raise ReportRefusedError(f"deployment {row.id} already ended differently")
        return _deployment_result(db, row.id)
    if row.status not in (
        *ACTIVE_DEPLOYMENT_STATUSES,
        DeploymentStatus.EXPIRED.value,
    ):
        raise ReportRefusedError(f"deployment {row.id} is {row.status!r}")
    if report.result == DeploymentStatus.REFUSED and row.status not in (
        DeploymentStatus.ORDERED,
        DeploymentStatus.EXPIRED,
    ):
        raise ReportRefusedError("an order that has started cannot be refused")

    for name, value in values.items():
        setattr(row, name, value)
    row.finished_at = _control_now()
    row.record_version += 1
    if (
        row.operation == Operation.CONFIRM
        and report.result == DeploymentStatus.SUCCEEDED
        and row.source_deployment_id is not None
    ):
        source = _lock_deployment(db, row.source_deployment_id)
        if source.confirmed_at is None:
            source.confirmed_at = row.finished_at
            source.record_version += 1
    db.flush()
    _audit_and_emit(
        db,
        action=AUDIT_ACTION_DEPLOYMENT,
        event_type=facts.DEPLOYMENT_FINISHED_V1,
        entity_type=_ENTITY_DEPLOYMENT,
        entity_id=str(row.id),
        actor_ref=f"server:{report.server_id}",
        details={
            "order_number": row.order_number,
            "status": row.status,
            "running_image": row.running_image,
            "database_changed": row.database_changed,
            "result_code": row.result_code,
        },
    )
    return _deployment_result(db, row.id)


def _went_back_unconfirmed(
    db: Session, row: Deployment, report: FinishReport, values: Mapping[str, Any]
) -> facts.DeploymentView:
    """The second report of one deploy: nobody confirmed it in time. Only what
    serves and how it ended change."""
    moved = ("status", "running_image")
    if not all(
        _same(getattr(row, name), value)
        for name, value in values.items()
        if name not in moved
    ):
        raise ReportRefusedError(f"deployment {row.id} already ended differently")
    row.status = DeploymentStatus.WENT_BACK.value
    row.running_image = report.running_image
    row.record_version += 1
    db.flush()
    _audit_and_emit(
        db,
        action=AUDIT_ACTION_DEPLOYMENT,
        event_type=facts.DEPLOYMENT_FINISHED_V1,
        entity_type=_ENTITY_DEPLOYMENT,
        entity_id=str(row.id),
        actor_ref=f"server:{report.server_id}",
        details={
            "order_number": row.order_number,
            "status": row.status,
            "running_image": row.running_image,
            "result_code": "unconfirmed",
        },
    )
    return _deployment_result(db, row.id)


_PLAIN = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")


def _backup_reports(said: Mapping[str, Any]) -> dict[str, Any]:
    """Names, short codes and times only; anything else is refused."""
    kept: dict[str, Any] = {}
    for environment, found in said.items():
        try:
            if not _ENVIRONMENT_NAME.fullmatch(environment):
                raise ValueError
            datasets = {
                str(name): [str(code) for code in codes]
                for name, codes in found["datasets"].items()
            }
            words = [*datasets, *(c for codes in datasets.values() for c in codes)]
            if len(words) > 200 or not all(_PLAIN.fullmatch(w) for w in words):
                raise ValueError
            kept[environment] = {
                "checked_at": int(found["checked_at_epoch"]),
                "datasets": datasets,
            }
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ReportRefusedError("that is not a backup report") from None
    return kept


def record_server_contact(db: Session, report: ContactReport) -> facts.ServerView:
    """What the agent says every few seconds. Kept, and audited only when the
    agent's version changes."""
    if not _AGENT_VERSION.fullmatch(report.agent_version):
        raise ReportRefusedError("that is not an agent version")
    if min(report.free_disk, report.free_memory) < 0:
        raise ReportRefusedError("free space is not negative")
    running: dict[str, str] = {}
    for name, image in report.running.items():
        if not _ENVIRONMENT_NAME.fullmatch(name):
            raise ReportRefusedError("that is not an environment name")
        running[name] = _require_reported_image(image)
    backups = _backup_reports(report.backups or {})
    row = _lock_server(db, report.server_id)
    if row.status != ServerStatus.ACTIVE.value:
        raise ReportRefusedError("reports are accepted from active servers only")
    if backups:
        row.backup_state = {**(row.backup_state or {}), **backups}
        row.backup_reported_at = _control_now()
    changed = row.agent_version != report.agent_version
    row.last_contact_at = _control_now()
    row.agent_version = report.agent_version
    row.free_disk_bytes = report.free_disk
    row.free_memory_bytes = report.free_memory
    row.running_images = running
    db.flush()
    if changed:
        _audit_and_emit(
            db,
            action=AUDIT_ACTION_SERVER,
            event_type=facts.SERVER_AGENT_CHANGED_V1,
            entity_type=_ENTITY_SERVER,
            entity_id=str(row.id),
            actor_ref=f"server:{row.id}",
            details={"agent_version": report.agent_version},
        )
    return _server_view(row)
