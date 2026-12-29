"""The three-phase POLL seam — prepare, invoke, record-and-advance.

POLL was executable at the plugin boundary before it was executable by the
engine. This module closes that gap without creating a second inbox or
checkpoint mechanism:

=========================  ================================================
``prepare_poll``           resolve binding, installation, manifest pin,
                           immutable config and checkpoint version. Short DB.
``invoke_poll``            materialize held secrets and call the plugin.
                           No session or transaction by signature.
``record_poll_batch``      atomically record the whole event tuple and advance
                           the optimistic checkpoint. Short DB.
=========================  ================================================

The last phase is one transaction because the cursor is a claim about durable
receipts. Advancing it after a partial or rolled-back batch permanently skips
provider facts; committing receipts and losing the cursor makes them safe to
redrive because inbox deduplication is binding-scoped.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from copy import deepcopy
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Final, cast
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.monitoring.outbound import outbound_call
from dotmac_kernel.preview_guard import refuse_outside

from dotmac_integration.admission import admit_outside
from dotmac_integration.developer_mode import developer_mode
from dotmac_integration.discovery import ConnectorRegistry
from dotmac_integration.engine_context import require_task
from dotmac_integration.execution import (
    ExecutionError,
    ReceiptVerificationOrigin,
    _prepared_config_digest,
    _require_prepared_config_snapshot,
    advance_checkpoint,
)
from dotmac_integration.ingress import EventVerificationOriginUnavailable, record_batch
from dotmac_integration.outside import note
from dotmac_integration.planes import (
    PLATFORM,
    Binding,
    Checkpoint,
    Installation,
    bindings,
    checkpoints,
    installations,
    owner,
    receipts,
    revisions,
)
from dotmac_integration.sealed_store import (
    NOTHING_SEALED,
    SealedSecrets,
    SecretNotStored,
    sealed_for,
)
from dotmac_integration.secret_refs import SecretValueError
from dotmac_integration.selection import _usable
from dotmac_integration.spi import (
    DEVELOPER_CONFIG_KEY,
    NETWORK_TARGETS_CONFIG_KEY,
    READ_AS_CONFIG_KEY,
    ConnectorMode,
    InboundEvent,
    JobPollHandler,
    NetworkTargetError,
    PollHandler,
    PollPlugin,
    accepts_manifest_digest,
    canonical_digest,
    network_targets_from_json,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from dotmac_integration.capability_registry import CapabilityRegistry
    from dotmac_integration.flows import Kept

__all__ = [
    "CheckpointCreationRaced",
    "CheckpointDefinitionConflict",
    "CheckpointLifecycleError",
    "CursorInvalid",
    "PollBatch",
    "PollConnectorRaised",
    "PollContractError",
    "PollError",
    "PollHandlerUnavailable",
    "PollResult",
    "PollSecretsUnavailable",
    "PollUnavailable",
    "PollingJobRef",
    "PollingJobRegistration",
    "PreparedPoll",
    "ensure_polling_checkpoint",
    "invoke_poll",
    "poll_once",
    "prepare_poll",
    "record_poll_batch",
    "still_current",
]

UnitOfWork = Callable[[], AbstractContextManager[Any]]


class _InitialCursorUnspecified:
    __slots__ = ()


_INITIAL_CURSOR_UNSPECIFIED: Final[_InitialCursorUnspecified] = (
    _InitialCursorUnspecified()
)


class PollError(RuntimeError):
    """A polling cycle could not complete safely."""


class CheckpointLifecycleError(PollError):
    """A polling checkpoint could not be declared safely."""


class CheckpointDefinitionConflict(CheckpointLifecycleError):
    """The checkpoint key already names a different initial position."""


class CheckpointCreationRaced(CheckpointLifecycleError):
    """Another transaction created the checkpoint outside this snapshot."""


class PollUnavailable(PollError):
    """Durable configuration cannot currently serve this polling job."""


class CursorInvalid(PollUnavailable):
    """A checkpoint is not in the opaque cursor envelope this engine owns."""


class PollHandlerUnavailable(PollUnavailable):
    """The connector declares POLL but cannot serve this capability."""


class PollSecretsUnavailable(PollError):
    """Held material could not be resolved; resolver details stay private."""


class PollContractError(PollError):
    """A connector returned something outside the POLL protocol."""


class PollConnectorRaised(PollError):
    """A connector raised; only the exception type is safe to expose."""

    #: The SANITIZED type name, kept as an attribute rather than left only
    #: inside the message. `poll_schedule` persists it, and a persisting caller
    #: that had to recover it by parsing `str(self)` would be one refactor away
    #: from persisting the whole message — which is the connector-authored text
    #: this class exists to keep out of a column.
    exception_type: str

    #: What the connector said the failure means, unjudged.
    engine_outcome: object

    def __init__(self, exception_type: str, engine_outcome: object = None) -> None:
        safe = exception_type if exception_type.isidentifier() else "Exception"
        self.exception_type = safe
        self.engine_outcome = engine_outcome
        super().__init__(f"poll connector raised {safe}")


@dataclass(frozen=True, slots=True)
class PreparedPoll:
    """Everything phase 2 needs, detached from the phase-1 session."""

    checkpoint_id: UUID
    expected_version: int
    installation_id: UUID
    binding_id: UUID
    connector_key: str
    capability_id: str
    job_key: str
    cursor: str | None
    config: dict[str, object]
    secret_refs: dict[str, str]
    config_revision_id: UUID | None
    manifest_digest: str = ""
    config_digest: str | None = None
    config_schema_version: str | None = None
    sealed: SealedSecrets = NOTHING_SEALED
    tenant_id: UUID = PLATFORM
    #: The revision's bound address ranges, as stored; None when it binds none.
    network_targets: list[dict[str, object]] | None = None
    #: The engine's own settings for this run; never part of the revision.
    run_config: dict[str, object] = field(default_factory=dict)

    @property
    def verification_origin(self) -> ReceiptVerificationOrigin:
        _require_prepared_config_snapshot(self)
        return ReceiptVerificationOrigin(
            installation_id=self.installation_id,
            capability_binding_id=self.binding_id,
            connector_key=self.connector_key,
            manifest_digest=self.manifest_digest,
            config_revision_id=self.config_revision_id,
            config_digest=self.config_digest,
            verification_mode="poll",
        )


@dataclass(frozen=True, slots=True, repr=False)
class PollBatch:
    """Normalized provider facts plus the cursor that follows all of them."""

    events: tuple[InboundEvent, ...]
    next_cursor: str | None
    #: The source holds more behind this page (SPI 1.8); nothing acts on it yet.
    has_more: bool = False
    #: What the connector couldn't read this time (SPI 1.9), as codes.
    unread: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PollResult:
    """Detached values safe to read after the unit of work closes."""

    checkpoint_id: UUID
    checkpoint_version: int
    receipt_ids: tuple[UUID, ...]
    recorded: int
    duplicates: int
    has_more: bool = False


@dataclass(frozen=True, slots=True)
class PollingJobRef:
    """A detached polling-job value safe to return beyond the transaction.

    This is not another durable checkpoint declaration. The persisted cursor
    and retry state remain the ``PollingCheckpoint`` row; this value merely
    reports the declaration result after the caller-owned transaction ends.
    """

    id: UUID
    capability_binding_id: UUID
    job_key: str
    version: int
    cursor: str | None


@dataclass(frozen=True, slots=True)
class PollingJobRegistration:
    """The result of declaring one polling job."""

    checkpoint: PollingJobRef
    created: bool


def _cursor(value: dict[str, object] | None) -> str | None:
    if value is None:
        return None
    if not {"cursor"} <= set(value) <= {"cursor", "more"}:
        raise CursorInvalid(
            "polling checkpoint is not the engine-owned opaque cursor envelope"
        )
    cursor = value["cursor"]
    if cursor is not None and not isinstance(cursor, str):
        raise CursorInvalid("polling checkpoint cursor must be a string or null")
    return cursor


def _checkpoint_ref(checkpoint: Checkpoint) -> PollingJobRef:
    return PollingJobRef(
        id=checkpoint.id,
        capability_binding_id=checkpoint.capability_binding_id,
        job_key=checkpoint.job_key,
        version=checkpoint.version,
        cursor=_cursor(checkpoint.cursor_json),
    )


def _poll_binding(
    db: Any,
    *,
    binding_id: UUID,
    registry: ConnectorRegistry,
    require_enabled: bool,
    tenant_id: UUID,
) -> tuple[Binding, Installation]:
    """Resolve one POLL-capable binding without duplicating mode rules."""

    binding = db.get(bindings(tenant_id), binding_id)
    if binding is None:
        raise CheckpointLifecycleError("polling capability binding does not exist")
    installation = db.get(installations(tenant_id), binding.installation_id)
    if installation is None:
        raise CheckpointLifecycleError("polling binding has no connector installation")
    if require_enabled and not _usable(binding, installation):
        raise PollUnavailable("polling binding or installation is not enabled")

    try:
        registry.require_compatible(installation.connector_key)
        plugin = registry.plugin(installation.connector_key)
    except Exception:
        raise CheckpointLifecycleError(
            "poll connector is not installed or compatible"
        ) from None
    if not accepts_manifest_digest(plugin, installation.manifest_digest):
        raise CheckpointLifecycleError(
            "poll connector no longer honours the manifest pin"
        )
    if ConnectorMode.POLL not in plugin.modes or not isinstance(plugin, PollPlugin):
        raise CheckpointLifecycleError(
            "polling binding does not resolve to an executable poll mode"
        )
    try:
        capability = plugin.manifest.require_declares(binding.capability_id)
    except Exception:
        raise CheckpointLifecycleError(
            "polling binding capability is absent from the pinned manifest"
        ) from None
    if capability.modes is not None and ConnectorMode.POLL not in capability.modes:
        raise CheckpointLifecycleError(
            "polling binding capability is not mapped to poll mode"
        )
    return binding, installation


def ensure_polling_checkpoint(
    db: Any,
    *,
    capability_binding_id: UUID,
    job_key: str,
    registry: ConnectorRegistry,
    initial_cursor: str | None | _InitialCursorUnspecified = (
        _INITIAL_CURSOR_UNSPECIFIED
    ),
    tenant_id: UUID = PLATFORM,
) -> PollingJobRegistration:
    """Declare one polling job without offering a second selector or rewind.

    ``poll_schedule.due_polling_jobs`` is the sole scheduling selector. This
    lifecycle owns only the unique ``(binding, job_key)`` declaration and its
    initial cursor. The caller owns the transaction; this function mutates and
    flushes but never creates a session, commits, rolls back, deletes, or
    rewinds a checkpoint.

    Initial-cursor equality is provable only until the first advance. Once the
    cursor moves, the current schema no longer retains initial provenance, so
    an explicit cursor is refused and an omitted one retrieves current state.
    """

    from dotmac_kernel.db import conflict_savepoint
    from sqlalchemy import select
    from sqlalchemy.exc import IntegrityError

    normalized_job_key = job_key.strip()
    if not normalized_job_key:
        raise CheckpointLifecycleError("polling checkpoint job key is required")
    if len(normalized_job_key) > 160:
        raise CheckpointLifecycleError(
            "polling checkpoint job key exceeds 160 characters"
        )
    initial_cursor_was_supplied = not isinstance(
        initial_cursor, _InitialCursorUnspecified
    )
    requested_initial_cursor = (
        None if not initial_cursor_was_supplied else initial_cursor
    )
    if requested_initial_cursor is not None and not isinstance(
        requested_initial_cursor, str
    ):
        raise CheckpointLifecycleError(
            "polling checkpoint initial cursor must be a string or null"
        )

    _poll_binding(
        db,
        binding_id=capability_binding_id,
        registry=registry,
        require_enabled=False,
        tenant_id=tenant_id,
    )
    held = checkpoints(tenant_id)

    def existing_checkpoint() -> Checkpoint | None:
        return cast(
            "Checkpoint | None",
            db.execute(
                select(held).where(
                    held.capability_binding_id == capability_binding_id,
                    held.job_key == normalized_job_key,
                )
            ).scalar_one_or_none(),
        )

    def replay(checkpoint: Checkpoint) -> PollingJobRegistration:
        if checkpoint.version != 1 or checkpoint.advanced_at is not None:
            if initial_cursor_was_supplied:
                raise CheckpointDefinitionConflict(
                    "polling checkpoint has advanced; its initial cursor is no "
                    "longer revalidatable, and rewind is not a lifecycle operation"
                )
        elif _cursor(checkpoint.cursor_json) != requested_initial_cursor:
            raise CheckpointDefinitionConflict(
                "polling checkpoint already has a different initial cursor; "
                "rewind and replacement are not lifecycle operations"
            )
        return PollingJobRegistration(
            checkpoint=_checkpoint_ref(checkpoint), created=False
        )

    existing = existing_checkpoint()
    if existing is not None:
        return replay(existing)

    checkpoint = held(
        **owner(tenant_id),
        capability_binding_id=capability_binding_id,
        job_key=normalized_job_key,
        version=1,
        cursor_json={"cursor": requested_initial_cursor},
    )
    try:
        with conflict_savepoint(db):
            db.add(checkpoint)
            db.flush()
    except IntegrityError:
        winner = existing_checkpoint()
        if winner is None:
            raise CheckpointCreationRaced(
                "a concurrent checkpoint declaration won; retry the same command"
            ) from None
        return replay(winner)
    return PollingJobRegistration(checkpoint=_checkpoint_ref(checkpoint), created=True)


def prepare_poll(
    db: Any,
    *,
    checkpoint_id: UUID,
    registry: ConnectorRegistry,
    tenant_id: UUID = PLATFORM,
) -> PreparedPoll:
    """Resolve and pin a polling job. Database, short, writes nothing."""
    outside = admit_outside(db)  # a poll has no other admission
    if not outside.admitted:
        raise PollUnavailable(outside.detail)
    checkpoint = db.get(checkpoints(tenant_id), checkpoint_id)
    if checkpoint is None:
        raise PollUnavailable("polling checkpoint does not exist")
    try:
        binding, installation = _poll_binding(
            db,
            binding_id=checkpoint.capability_binding_id,
            registry=registry,
            require_enabled=True,
            tenant_id=tenant_id,
        )
    except CheckpointLifecycleError as exc:
        raise PollUnavailable(str(exc)) from None

    revision = (
        db.get(revisions(tenant_id), installation.current_config_revision_id)
        if installation.current_config_revision_id
        else None
    )
    if installation.current_config_revision_id is not None and revision is None:
        raise PollUnavailable("prepared configuration is unavailable or inconsistent")
    # Detach the exact handler inputs before hashing: nested dictionaries must
    # not retain aliases to an ORM configuration changed after preparation.
    config = deepcopy(dict((revision.config_json if revision else {}) or {}))
    secret_refs = deepcopy(dict((revision.secret_refs if revision else {}) or {}))
    # Engine-owned: a configuration never supplies its own targets.
    config.pop(NETWORK_TARGETS_CONFIG_KEY, None)
    targets = deepcopy(revision.network_targets_json) if revision else None
    try:
        network_targets_from_json(targets)
    except NetworkTargetError:
        raise PollUnavailable("bound network targets are malformed") from None
    try:
        config_digest = (
            _prepared_config_digest(
                revision,
                installation_id=installation.id,
                config=config,
                secret_refs=secret_refs,
                network_targets=targets,
            )
            if revision is not None
            else None
        )
    except ExecutionError:
        raise PollUnavailable(
            "prepared configuration is unavailable or inconsistent"
        ) from None
    return PreparedPoll(
        checkpoint_id=checkpoint.id,
        expected_version=checkpoint.version,
        installation_id=installation.id,
        binding_id=binding.id,
        connector_key=installation.connector_key,
        capability_id=binding.capability_id,
        job_key=checkpoint.job_key,
        cursor=_cursor(checkpoint.cursor_json),
        config=config,
        secret_refs=secret_refs,
        config_revision_id=revision.id if revision else None,
        config_digest=config_digest,
        config_schema_version=revision.schema_version if revision else None,
        manifest_digest=installation.manifest_digest,
        sealed=sealed_for(db, installation, revision),
        tenant_id=tenant_id,
        network_targets=targets,
    )


def _handler(prepared: PreparedPoll, registry: ConnectorRegistry) -> PollHandler:
    plugin = registry.plugin(prepared.connector_key)
    if not isinstance(plugin, PollPlugin):  # pragma: no cover - phase 1 refuses
        raise PollHandlerUnavailable("connector does not implement poll mode")
    try:
        handler = plugin.poll_handler_for(prepared.capability_id)
    except Exception:
        raise PollHandlerUnavailable(
            "connector has no handler for capability"
        ) from None
    if not isinstance(handler, PollHandler):
        raise PollHandlerUnavailable("connector returned the wrong poll handler shape")
    return handler


def read_as(prepared: PreparedPoll) -> str:
    """One digest of all an event of this run is recorded as read with: the
    fields of its verification origin."""
    return canonical_digest(
        {
            name: str(getattr(prepared, name))
            for name in (
                "installation_id",
                "binding_id",
                "connector_key",
                "manifest_digest",
                "config_revision_id",
                "config_digest",
            )
        }
    )


def invoke_poll(
    prepared: PreparedPoll,
    *,
    registry: ConnectorRegistry,
) -> PollBatch:
    """Call the connector. No session or transaction exists by signature."""
    refuse_outside("a connector")
    require_task(prepared.tenant_id)
    _require_prepared_config_snapshot(prepared)
    handler = _handler(prepared, registry)
    try:
        secrets = prepared.sealed.open(prepared.secret_refs)
    except (SecretValueError, SecretNotStored) as exc:  # names only
        raise PollSecretsUnavailable(
            f"poll secret material is unavailable: {exc}"
        ) from None
    except Exception:
        raise PollSecretsUnavailable("poll secret material is unavailable") from None
    try:
        _require_prepared_config_snapshot(prepared)
        config = {**prepared.config, **prepared.run_config}
        if prepared.network_targets:
            config = {**config, NETWORK_TARGETS_CONFIG_KEY: prepared.network_targets}
        config.pop(READ_AS_CONFIG_KEY, None)  # the engine's alone to say
        if getattr(handler, "takes_read_as", False):
            config[READ_AS_CONFIG_KEY] = read_as(prepared)
        config.pop(DEVELOPER_CONFIG_KEY, None)  # the engine's alone to say
        if developer_mode():
            config[DEVELOPER_CONFIG_KEY] = True
        has_more = False
        unread: tuple[str, ...] = ()
        try:
            with outbound_call(prepared.connector_key):
                if isinstance(handler, JobPollHandler):
                    page = handler.poll_job(
                        prepared.job_key,
                        prepared.cursor,
                        config=config,
                        secrets=secrets,
                    )
                    returned = (page.events, page.next_cursor)
                    has_more = page.has_more is True
                    unread = tuple(page.unread)
                else:
                    returned = handler.poll(
                        prepared.cursor,
                        config=config,
                        secrets=secrets,
                    )
        except Exception as exc:
            raise PollConnectorRaised(
                type(exc).__name__, getattr(exc, "engine_outcome", None)
            ) from None
    finally:
        secrets = {}

    _require_prepared_config_snapshot(prepared)
    if not isinstance(returned, tuple) or len(returned) != 2:
        raise PollContractError("poll handler must return events and a cursor")
    events, next_cursor = returned
    if not isinstance(events, tuple) or not all(
        isinstance(event, InboundEvent) for event in events
    ):
        raise PollContractError("poll handler events must be a tuple of InboundEvent")
    if next_cursor is not None and not isinstance(next_cursor, str):
        raise PollContractError("poll handler cursor must be a string or null")
    return PollBatch(
        events=events, next_cursor=next_cursor, has_more=has_more, unread=unread
    )


def still_current(db: Any, prepared: PreparedPoll) -> bool:
    """Is the connection still on, with the settings this page was read with?

    Locks the connection and the capability until the transaction ends, so
    neither changes between this and the save.
    """
    held_binding = bindings(prepared.tenant_id)
    held_installation = installations(prepared.tenant_id)
    installation = db.get(
        held_installation,
        prepared.installation_id,
        with_for_update={"read": True},
        populate_existing=True,
    )
    binding = db.get(
        held_binding,
        prepared.binding_id,
        with_for_update={"read": True},
        populate_existing=True,
    )
    if installation is None or binding is None:
        return False
    if not _usable(binding, installation):
        return False
    if installation.current_config_revision_id != prepared.config_revision_id:
        return False
    revision = (
        db.get(revisions(prepared.tenant_id), prepared.config_revision_id)
        if prepared.config_revision_id
        else None
    )
    # A password saved again changes no revision, only the sealed value.
    return bool(sealed_for(db, installation, revision) == prepared.sealed)


class RecordNotKept(PollError):
    """What a list keeps of a record could not be worked out, so nothing of the
    page is stored. It says no more: an error's text can carry the record."""

    def __init__(self) -> None:
        super().__init__("what is kept of a record could not be worked out")


def _kept_of(
    db: Any,
    tenant_id: UUID,
    prepared: PreparedPoll,
    events: tuple[InboundEvent, ...],
) -> tuple[tuple[InboundEvent, ...], dict[int, dict[str, object]]]:
    """The page as it is stored, and by position what the digest is made of
    where that is not the whole payload."""
    if tenant_id == PLATFORM:
        return events, {}
    from dotmac_integration.flows import flows_of

    kept = next(
        (
            flow.kept
            for flow in flows_of(
                prepared.connector_key, prepared.config, (prepared.capability_id,)
            )
            if (flow.resource, flow.capability_id)
            == (prepared.job_key, prepared.capability_id)
        ),
        None,
    )
    if kept is None:
        return events, {}
    stored: list[InboundEvent] = []
    digests: dict[int, dict[str, object]] = {}
    for position, event in enumerate(events):
        failed = False
        said = None
        try:
            said = kept(db, tenant_id, dict(event.payload))
            if said is not None and _changed_beside(event.payload, said):
                failed = True
        except Exception:
            failed = True
        # raised out here, so that no error carries the one it came from
        if failed:
            raise RecordNotKept()
        if said is None:
            stored.append(event)
            continue
        stored.append(replace(event, payload=dict(said.payload)))
        digests[position] = {
            name: value
            for name, value in said.payload.items()
            if name not in said.left_aside
        }
    return tuple(stored), digests


def _changed_beside(came: Mapping[str, object], said: Kept) -> bool:
    """A field not named as left aside is not what came."""
    absent = object()
    return any(
        came.get(name, absent) != said.payload.get(name, absent)
        for name in {*came, *said.payload} - set(said.left_aside)
    )


def record_poll_batch(
    db: Any,
    prepared: PreparedPoll,
    batch: PollBatch,
    *,
    registry: CapabilityRegistry | None = None,
) -> PollResult:
    """Record every event and advance the cursor in the same transaction.

    The observation gate ADR-0024 § 10.4.4 requires is NOT re-implemented here.
    `record_batch` owns it, and this path reaches it by handing over the same
    `prepared` value it already hands over — `PreparedPoll` satisfies
    `ReceiptBatchAddress`, `capability_id` included. A second copy of the check
    on this side would be a second answer to what an observation is, in the one
    module whose docstring says polling must not grow a second inbox.

    A refusal therefore lands BEFORE `advance_checkpoint`, which is the ordering
    that matters here: the cursor is a claim about durable receipts, and
    advancing it past events that were refused would permanently skip provider
    facts nothing ever recorded.
    """
    tenant_id = getattr(prepared, "tenant_id", None)
    if tenant_id is None:  # never guessed: an address says whose it is
        raise EventVerificationOriginUnavailable()
    checkpoint = db.get(checkpoints(tenant_id), prepared.checkpoint_id)
    if checkpoint is None:
        raise PollUnavailable("polling checkpoint disappeared before settlement")

    events, digests = _kept_of(db, tenant_id, prepared, batch.events)
    recorded = record_batch(db, prepared, events, registry=registry, digest_of=digests)
    new = [receipt_id for receipt_id, is_new in recorded if is_new]
    if tenant_id != PLATFORM and new:
        # Which list it came from: the flow that applies it is found by this.
        held = receipts(tenant_id)
        db.execute(
            sa.update(held)
            .where(held.tenant_id == tenant_id, held.id.in_(new))
            .values(job_key=prepared.job_key)
        )
    advance_checkpoint(
        db,
        checkpoint=checkpoint,
        # "more": the source holds more behind this page, so the list hasn't
        # been read to its end (``local.read_connections``)
        cursor={
            "cursor": batch.next_cursor,
            **({"more": True} if batch.has_more else {}),
        },
        expected_version=prepared.expected_version,
    )
    # Deferred: `poll_schedule` imports the exception types defined above, so a
    # module-level import here would be a cycle. Deferring it — rather than
    # moving the retry state into this module — keeps the durable evidence and
    # the selection query in one place instead of splitting one concern across
    # two files to satisfy an import graph.
    from dotmac_integration.poll_schedule import record_poll_success

    # AFTER `advance_checkpoint`, and inside its transaction. A conflict must
    # leave the backoff state exactly as it was: the loser of a cursor race did
    # not succeed, and clearing its `attempt_count` would tell the next
    # selection that a job which has never once settled is perfectly healthy.
    record_poll_success(db, checkpoint_id=checkpoint.id, tenant_id=tenant_id)
    if tenant_id != PLATFORM:
        # the rest of the page is taken; what is missing shows on the connection
        for code in batch.unread:
            note(
                db,
                tenant_id=tenant_id,
                binding_id=prepared.binding_id,
                kind="read",
                code=code,
            )
    return PollResult(
        checkpoint_id=checkpoint.id,
        checkpoint_version=checkpoint.version,
        receipt_ids=tuple(receipt_id for receipt_id, _ in recorded),
        recorded=sum(1 for _, is_new in recorded if is_new),
        duplicates=sum(1 for _, is_new in recorded if not is_new),
        has_more=batch.has_more,
    )


def poll_once(
    *,
    checkpoint_id: UUID,
    registry: ConnectorRegistry,
    unit_of_work: UnitOfWork,
    capabilities: CapabilityRegistry | None = None,
    tenant_id: UUID = PLATFORM,
) -> PollResult:
    """Run the three phases with no transaction spanning provider I/O.

    Two registries, deliberately two names. `registry` is the CONNECTOR registry
    — what is installed and executable. `capabilities` is the declared
    capability vocabulary — what the fleet's payloads MEAN. They are supplied by
    different parties (a deployment installs connectors; an owning application
    publishes contracts), and collapsing them into one argument would be the
    Integrator holding both, which is the ownership split ADR-0024 § 7 draws.

    ## Failure is recorded here, and there is no way to opt out

    Every failing path — a refused preparation, a raising connector, a lost
    cursor race — appends durable evidence and backs the job off through
    `poll_schedule.record_poll_failure` BEFORE the exception continues to the
    caller. The exception is not swallowed and the signature is unchanged; what
    changed is that a caller can no longer end up as the only party that knows
    a poll failed.

    Deliberately not a keyword argument. A `record_evidence=False` would be a
    supported way for an assembly to keep its own attempt counter instead,
    which is the parallel retry ledger this whole seam exists to prevent — and
    a knob nobody should set is not a knob, it is an invitation.
    """
    try:
        with unit_of_work() as db:
            prepared = prepare_poll(
                db,
                checkpoint_id=checkpoint_id,
                registry=registry,
                tenant_id=tenant_id,
            )
        batch = invoke_poll(
            prepared,
            registry=registry,
        )
        with unit_of_work() as db:
            return record_poll_batch(db, prepared, batch, registry=capabilities)
    except Exception as exc:
        # `Exception`, and NOT a list of the families this path can raise
        # (`PollError`, `ExecutionError`, `IngressError`,
        # `CapabilityRegistryError`, …). Such a list is right on the day it is
        # written and silently incomplete the first time a phase grows a new
        # refusal — and the row it then fails to record is the row nobody knows
        # is missing. The property that matters is not which family the error
        # belongs to; it is that an attempt was made and did not settle, which
        # is true of every exception leaving this function.
        #
        # `classify_poll_failure` maps anything it does not recognise to
        # `settlement_failed` rather than inventing a code, so an unfamiliar
        # error is recorded honestly instead of being dropped or mislabelled.
        # Nothing is swallowed: the original always propagates.
        _record_failure(
            checkpoint_id, exc, unit_of_work=unit_of_work, tenant_id=tenant_id
        )
        raise


def _record_failure(
    checkpoint_id: UUID,
    error: BaseException,
    *,
    unit_of_work: UnitOfWork,
    tenant_id: UUID,
) -> None:
    """Append failure evidence in a FRESH unit of work, then get out of the way.

    A new transaction because the one the failure happened in is being rolled
    back — evidence written inside it would roll back with the thing it is
    evidence of, which is the failure mode that makes people give up on
    recording failures at all.

    The recording itself is best-effort, and the direction of that compromise
    is the point. If it raises — the database is unreachable, the row was
    deleted between the attempt and the record — the ORIGINAL exception
    propagates unchanged. Replacing a `PollSecretsUnavailable` with whatever
    the bookkeeping hit would tell the operator the wrong story about the
    outage, and re-raising both is not something a caller's `except PollError`
    can act on.

    Losing a record degrades SAFELY: the floor is not advanced, so the job stays
    eligible and the next pass tries again immediately. The failure mode is more
    polling, never a job that silently stops.
    """
    from dotmac_integration.poll_schedule import PollingJobUnknown, record_poll_failure

    try:
        with unit_of_work() as db:
            record_poll_failure(
                db, checkpoint_id=checkpoint_id, error=error, tenant_id=tenant_id
            )
    except PollingJobUnknown:
        # The checkpoint is gone — retired binding, cascaded delete. There is
        # nothing to back off and nothing this could usefully say.
        return
    except Exception:
        return
