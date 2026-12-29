"""Audit event model + write-side helpers.

Cross-cutting: the audit trail is written from every domain (rbac, auth, ...),
so the model and the write helper live in dotmac_kernel. The audit *read* endpoint
stays in app.features.rbac.

**`action` is a declared code, not free text** (module control-plane directive
step 3). `write_audit_event` validates it against the process-active
`dotmac_kernel.audit_actions.AuditActionRegistry` — built from the installed
manifests' `audit_actions` — before it writes anything, so a typo cannot quietly
create a second near-identical action nobody queries for. The platform writer
enforces the same registry: its callers are installable control-plane modules,
and their `ModuleManifest.audit_actions` declarations own that vocabulary.

**The actor is `(actor_type, actor_id)`, not a party.** `actor_party_id` is
optional accountability *enrichment*, never the primary identity, and
`actor_label` is a write-time display snapshot that carries no authority. That
is not a preference — it is what the data is. Across ERP and Sub production,
**93-98% of audit rows have a non-party actor** (a job, a service principal, an
API key), so a party-primary model would be NULL for almost every row. ERP
independently arrived at the same polymorphic pair, so this is a two-product
contract rather than one product's accommodation.

No actor column in the converging tenant `audit_events` contract gains a foreign
key. An audit row must remain readable after its actor is deleted, which is also
why `actor_label` is stored rather than resolved on read. The kernel's separate
platform audit trail predates this contract and is not changed by this slice.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from contextvars import ContextVar
from datetime import datetime
from typing import Final, cast
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy import DateTime, ForeignKey, String, Uuid, func
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Mapped, Session, mapped_column

from dotmac_kernel.audit_actions import active_audit_actions
from dotmac_kernel.audit_columns import looks_private, withheld
from dotmac_kernel.models import Base, uuid_pk
from dotmac_kernel.models_platform import PlatformAuditEvent
from dotmac_kernel.source_applications import (
    SOURCE_APPLICATION_MAX_LENGTH,
    host_application_or_none,
    validate_source_application,
)

#: The four actor kinds the contract defines. Deliberately a Python constant
#: over a `String` column, NOT a PostgreSQL enum. Actor kinds are kernel-owned
#: semantic categories, so ADR-0008's module-declared-vocabulary trigger does
#: not apply. Plain string storage instead keeps a future, versioned kernel
#: contract addition from requiring enum surgery in every product database.
#:
#: Closed rather than an open registry, because each member carries a defined
#: resolution rule (below). A fifth kind is a contract change with an answer for
#: what its `actor_id` means and whether it can carry a party — not a string a
#: product invents at a call site.
ACTOR_TYPES: frozenset[str] = frozenset({"system", "user", "api_key", "service"})

#: What `actor_id` holds per kind, and whether a party may accompany it:
#:
#:   system    optional component/job identifier        no party
#:   service   service-principal identifier             no party
#:   api_key   the key ID — NEVER the token             optional owning party
#:   user      principal identifier                     party when available


class UnattributedAuditEventError(ValueError):
    """No source application could be resolved for an audit event.

    Fatal for the same reason `MissingAuditActorError` is: the alternative is a
    NULL, or worse a plausible-looking `"system"`, in the one column that is
    supposed to answer "which application did this". An audit trail whose
    attribution is mostly a placeholder is not a partial trail — it is a trail
    that reads as complete and is not.
    """


class MissingAuditActorError(ValueError):
    """The canonical actor pair cannot be resolved from the supplied fields.

    Deliberately fatal rather than defaulting a missing actor to `system` or
    accepting a principal kind with no identifier. Either would manufacture
    false or incomplete forensic data in the one table meant to be trustworthy.
    """


class UnknownAuditActorTypeError(ValueError):
    """An actor type outside the contract's four kinds."""


#: Keys an audit `details` document may never carry, at any depth. The trail is
#: retained and widely readable; a position is neither, so a coordinate that
#: reaches it is a disclosure that cannot be taken back. Matching is on the
#: casefolded key, EXACTLY: `Latitude` and `LNG` are refused, `latency` and
#: `geometry_version` are not. The list is deliberately short and literal --
#: a fuzzy match would refuse legitimate keys and be bypassed by the first
#: spelling nobody anticipated, so a producer that needs to record that a
#: position was involved records the position's opaque reference, never its
#: value. Extending this set is a contract change, not a call-site decision.
AUDIT_FORBIDDEN_DETAIL_KEYS: frozenset[str] = frozenset(
    {
        "coordinates",
        "geo",
        "lat",
        "latitude",
        "lng",
        "lon",
        "longitude",
        "point",
    }
)

#: Deepest nesting the canary will inspect. Anything deeper is refused rather
#: than skipped: an uninspected subtree is exactly where a coordinate would
#: hide, and a self-referencing structure can never be serialized anyway.
AUDIT_DETAILS_MAX_DEPTH = 32


class AuditDetailsCoordinateError(ValueError):
    """An audit `details` document carries a coordinate-like key.

    `key_paths` names WHERE (`details.route.0.lat`), never the value: the value
    is the thing being kept out of the trail, so it must not reappear in a log
    line, traceback or API error either.
    """

    def __init__(self, key_paths: tuple[str, ...], *, reason: str | None = None):
        self.key_paths = key_paths
        shown = ", ".join(key_paths[:5]) + (", ..." if len(key_paths) > 5 else "")
        super().__init__(
            reason
            or (
                f"audit details carry coordinate-like key(s) at {shown}. The "
                "audit trail refuses positions at any depth "
                f"(forbidden keys: {sorted(AUDIT_FORBIDDEN_DETAIL_KEYS)}). "
                "Record an opaque reference to the position instead; the "
                "value stays with the module that owns it."
            )
        )


def refuse_coordinate_details(details: object) -> None:
    """Raise `AuditDetailsCoordinateError` if `details` holds a forbidden key.

    Walks mappings, lists, tuples and sets at any depth up to
    `AUDIT_DETAILS_MAX_DEPTH`. Pure: it reads, never mutates, and it collects
    every offending path before raising so one run reports the whole defect.
    """
    found: list[str] = []
    _scan_details(details, "details", 0, found)
    if found:
        raise AuditDetailsCoordinateError(tuple(found))


def _scan_details(node: object, path: str, depth: int, found: list[str]) -> None:
    if isinstance(node, dict):
        children: list[tuple[str, object, bool]] = [
            (str(key), value, isinstance(key, str) and _forbidden(key))
            for key, value in node.items()
        ]
    elif isinstance(node, list | tuple | set | frozenset):
        children = [(str(index), value, False) for index, value in enumerate(node)]
    else:
        return
    for name, value, forbidden in children:
        child_path = f"{path}.{name}"
        if forbidden:
            found.append(child_path)
        if isinstance(value, dict | list | tuple | set | frozenset):
            if depth + 1 >= AUDIT_DETAILS_MAX_DEPTH:
                raise AuditDetailsCoordinateError(
                    (child_path,),
                    reason=(
                        "audit details nest deeper than "
                        f"{AUDIT_DETAILS_MAX_DEPTH} levels at {child_path}; "
                        "the coordinate canary cannot inspect them and refuses "
                        "rather than assume they are clean"
                    ),
                )
            _scan_details(value, child_path, depth + 1, found)


def _forbidden(key: str) -> bool:
    # NFKC first, so a compatibility spelling (fullwidth letters, ligatures)
    # folds to the plain key before the casefold; casefold, not lower, so
    # case-insensitive equivalents beyond ASCII also match.
    folded = unicodedata.normalize("NFKC", key).casefold()
    return folded in AUDIT_FORBIDDEN_DETAIL_KEYS


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        sa.Index(
            "ix_audit_events_record_time", "tenant_id", "entity_type", "occurred_at"
        ),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # The canonical forensic actor. Nullable only because rows written before
    # 0023 never recorded a kind — see that migration for why they are not
    # backfilled.
    actor_type: Mapped[str | None] = mapped_column(String(32), index=True)
    actor_id: Mapped[str | None] = mapped_column(String(120), index=True)
    #: Display snapshot resolved at write time. Never authority, never joined —
    #: it survives deletion of the actor it names, which is the point.
    actor_label: Mapped[str | None] = mapped_column(String(160), index=True)
    #: Optional accountability enrichment. NOT a foreign key: an audit row must
    #: outlive the party it references.
    actor_party_id: Mapped[UUID | None] = mapped_column(Uuid(), index=True)
    #: WHICH APPLICATION issued this. A different question from the actor pair:
    #: `("api_key", "<key id>")` says a machine did it, and this says whose
    #: machine. Nullable only because rows written before `0028_machine_
    #: attribution` never recorded one — exactly the reason `actor_type` is
    #: nullable, and with the same non-backfill: an application nobody can name
    #: from the row is not recoverable by guessing, and a guess written into an
    #: audit column is indistinguishable from a fact.
    source_application: Mapped[str | None] = mapped_column(
        String(SOURCE_APPLICATION_MAX_LENGTH), index=True
    )
    action: Mapped[str] = mapped_column(String(120), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(160), nullable=False)
    entity_id: Mapped[str | None] = mapped_column(String(120))
    # Request forensics. All nullable: a scheduled job, a reconciler or an
    # internal transition has no HTTP interaction at all, and `status_code`
    # NOT NULL would force every such event to invent a meaningless 200 —
    # destroying the field as a filter, since "succeeded with 200" would stop
    # being distinguishable from "not an HTTP request".
    request_id: Mapped[str | None] = mapped_column(String(120), index=True)
    status_code: Mapped[int | None] = mapped_column(sa.Integer())
    is_success: Mapped[bool | None] = mapped_column(sa.Boolean())
    ip_address: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(255))
    details: Mapped[dict[str, object]] = mapped_column(
        sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
        nullable=False,
        default=dict,
    )
    #: Domain event time — when the thing happened. Caller-supplyable, and NOT
    #: an alias for `created_at`: a reconstruction or a scheduled effect carries
    #: a time that is not its insertion time.
    occurred_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        index=True,
        server_default=func.now(),
    )
    #: Persistence time — server-assigned for ordinary writes. Historical rows
    #: may retain NULL when their original persistence time is unknowable.
    created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        server_default=func.now(),
    )


def resolve_audit_actor(
    *,
    actor_type: str | None,
    actor_id: str | None,
    actor_party_id: UUID | None,
) -> tuple[str, str | None]:
    """Return the `(actor_type, actor_id)` to record, or raise.

    The canonical pair must be explicit. `actor_party_id` is optional
    accountability enrichment and never substitutes for either member: a
    Party can own an API key, while the actor that performed the operation is
    still that key. Deriving `user` from the mere presence of a Party destroys
    that distinction and records a caller defect as forensic fact.
    """
    resolved_id = actor_id if actor_id is not None and actor_id.strip() else None

    if actor_type is None:
        raise MissingAuditActorError(
            "an audit event needs an explicit actor_type (one of "
            f"{sorted(ACTOR_TYPES)}). actor_party_id is accountability "
            "enrichment, not an actor type. Refusing to default to 'system' or "
            "derive 'user' — either would record a caller defect as fact."
        )

    if actor_type not in ACTOR_TYPES:
        raise UnknownAuditActorTypeError(
            f"unknown audit actor type {actor_type!r}; "
            f"the contract defines {sorted(ACTOR_TYPES)}"
        )
    if actor_type == "system":
        return actor_type, resolved_id

    if resolved_id is None:
        raise MissingAuditActorError(
            f"audit actor type {actor_type!r} needs an explicit non-empty actor_id; "
            "actor_party_id does not substitute for the canonical identifier"
        )

    return actor_type, resolved_id


def resolve_event_attribution(source_application: str | None) -> str:
    """Return the source application to record, or raise.

    Two legitimate answers, and they are not a fallback chain from a good one to
    a bad one — they are two different true statements:

    * an EXPLICIT value, which is what a caller passes when the operation was
      issued by somebody else: a machine-authenticated request passes
      `request.state.source_application`, set from the credential;
    * the HOST identity, which is what this process IS. An operator clicking a
      button in this application's own admin portal really was issued by this
      application, and recording that is the truth rather than a default.

    What is NOT here is a third answer for "we could not work it out". Neither
    `None` nor `"system"` nor `"unknown"` is produced: a process that never
    declared its identity raises, and the message says so, because the failure
    is a startup wiring omission and fixing it anywhere else makes the column
    lie.
    """
    if source_application is not None:
        return validate_source_application(source_application)
    host = host_application_or_none()
    if host is None:
        raise UnattributedAuditEventError(
            "no source application for this audit event: none was passed and "
            "this process never declared which application it is. Pass "
            "`source_application=` (for a machine-authenticated caller, "
            "`request.state.source_application`), or call "
            "`dotmac_kernel.source_applications.install_host_application(...)` "
            "at startup. Refusing to record 'system' or NULL — an attribution "
            "column that is mostly a placeholder reads as complete and is not."
        )
    return host


#: The audience of the action being run, set by the runner: every line written
#: while it is set says who was asking, without the command having to.
audit_audience: ContextVar[str | None] = ContextVar("audit_audience", default=None)


def _current_audit_event_values(
    *,
    tenant_id: UUID,
    actor_party_id: UUID | None = None,
    actor_type: str,
    actor_id: str | None = None,
    actor_label: str | None = None,
    source_application: str | None = None,
    action: str,
    entity_type: str,
    entity_id: str | None = None,
    request_id: str | None = None,
    status_code: int | None = None,
    is_success: bool | None = None,
    ip_address: str | None = None,
    user_agent: str | None = None,
    occurred_at: datetime | None = None,
    details: dict[str, object] | None = None,
) -> dict[str, object]:
    """Validate current-event vocabulary/identity/attribution before mutation."""
    active_audit_actions().require(action)
    refuse_coordinate_details(details)
    resolved_type, resolved_id = resolve_audit_actor(
        actor_type=actor_type,
        actor_id=actor_id,
        actor_party_id=actor_party_id,
    )
    # Validated with `action` and the actor pair, BEFORE anything is added to
    # the session, for the same reason those two are: a rejected write must
    # leave no partial state behind in the caller's transaction.
    resolved_application = resolve_event_attribution(source_application)
    stored = _hide_named(entity_type, details)
    if audience := audit_audience.get():
        stored.setdefault("audience", audience)
    return {
        "tenant_id": tenant_id,
        "actor_type": resolved_type,
        "actor_id": resolved_id,
        "actor_label": actor_label,
        "actor_party_id": actor_party_id,
        "source_application": resolved_application,
        "action": action,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "request_id": request_id,
        "status_code": status_code,
        "is_success": is_success,
        "ip_address": ip_address,
        "user_agent": user_agent,
        "occurred_at": occurred_at,
        "details": stored,
    }


def _hide_named(
    entity_type: str, details: dict[str, object] | None
) -> dict[str, object]:
    """What a hand-written line stores. At any depth, a key the name rules call
    sensitive keeps its name and loses its value, and a field entry
    (``{"field": ..}``, or ``changes`` by field name) also obeys the column
    declarations."""
    hidden = _hidden_under(entity_type, "", dict(details or {}))
    return cast("dict[str, object]", hidden)


#: Named like a credential and only says which one: its writer reads them back.
_CREDENTIAL_REFERENCES: Final = frozenset({"credential_id", "credential_version"})


def _hidden_under(entity_type: str, key: object, value: object) -> object:
    # ``apiKey`` and ``x-api-key`` read as ``api_key``.
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", str(key)).replace("-", "_").lower()
    if (
        # A yes, no or nothing, empty text included, cannot hold a secret.
        not (value is None or isinstance(value, bool) or value == "")
        and name not in _CREDENTIAL_REFERENCES
        and looks_private(name)
        and withheld(entity_type, name, unknown=False)
    ):
        return "•••"
    if name == "changes" and isinstance(value, Mapping):
        return {
            field: "•••"
            if withheld(entity_type, str(field), unknown=False)
            else _hidden_under(entity_type, field, entry)
            for field, entry in value.items()
        }
    if isinstance(value, Mapping):
        field = value.get("field")
        if isinstance(field, str) and withheld(entity_type, field, unknown=False):
            return {"field": field, "private": True}
        return {k: _hidden_under(entity_type, k, v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_hidden_under(entity_type, "", item) for item in value]
    return value


def write_audit_event(
    db: Session,
    *,
    tenant_id: UUID,
    actor_party_id: UUID | None = None,
    actor_type: str,
    actor_id: str | None = None,
    actor_label: str | None = None,
    source_application: str | None = None,
    action: str,
    entity_type: str,
    entity_id: str | None = None,
    request_id: str | None = None,
    status_code: int | None = None,
    is_success: bool | None = None,
    ip_address: str | None = None,
    user_agent: str | None = None,
    occurred_at: datetime | None = None,
    details: dict[str, object] | None = None,
) -> AuditEvent:
    """Record a tenant-scoped audit event.

    `action` MUST be declared by an installed module's manifest
    (`audit_actions`) — raises `UndeclaredAuditActionError` otherwise, BEFORE
    anything is added to the session, so a rejected write leaves no partial
    state. See this module's docstring for why the trail's vocabulary is a
    declaration rather than free text.

    `source_application` says WHICH APPLICATION issued the operation, and every
    row carries one — see `resolve_event_attribution` for the two legitimate
    answers and why there is no third. Pass it explicitly whenever the operation
    arrived from another application (a machine-authenticated request has it on
    `request.state.source_application`); leave it unset for something this
    application originated itself and the host identity is recorded.

    The actor is resolved by `resolve_audit_actor`: pass `actor_type` and, for
    every non-system actor, an explicit `actor_id`. `actor_party_id` is optional
    accountability enrichment and never supplies the canonical pair. An
    incomplete pair raises `MissingAuditActorError` — validated with `action`,
    before anything is added to the session, for the same reason.

    `occurred_at` is the DOMAIN time and is optional; leave it unset for an
    ordinary current event and the database supplies `now()`. Supply it for a
    reconstruction or delayed observation whose domain time differs from its
    persistence time (`created_at`, always server-assigned). Do not pass
    `created_at` — it is not a parameter, because a caller cannot know when the
    row will be written.
    """
    # here: audit_record stands on this module
    from dotmac_kernel.audit_record import service_acting

    # a writer that says "user" of whoever asks is put right for an actor that
    # is not a person: the history must be able to tell
    if actor_type == "user" and actor_id and service_acting(db) == actor_id:
        actor_type, actor_party_id = "service", None
    event = AuditEvent(
        **_current_audit_event_values(
            tenant_id=tenant_id,
            actor_party_id=actor_party_id,
            actor_type=actor_type,
            actor_id=actor_id,
            actor_label=actor_label,
            source_application=source_application,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            request_id=request_id,
            status_code=status_code,
            is_success=is_success,
            ip_address=ip_address,
            user_agent=user_agent,
            occurred_at=occurred_at,
            details=details,
        )
    )
    db.add(event)
    db.flush()
    return event


def _write_audit_event_on_connection(
    connection: Connection,
    *,
    tenant_id: UUID,
    actor_party_id: UUID | None = None,
    actor_type: str,
    actor_id: str | None = None,
    actor_label: str | None = None,
    source_application: str | None = None,
    action: str,
    entity_type: str,
    entity_id: str | None = None,
    request_id: str | None = None,
    status_code: int | None = None,
    is_success: bool | None = None,
    ip_address: str | None = None,
    user_agent: str | None = None,
    occurred_at: datetime | None = None,
    details: dict[str, object] | None = None,
) -> UUID:
    """Append a current event on the caller's PostgreSQL/psycopg transaction.

    Private audit-owner mechanism, not maintenance authorization. The caller
    must supply an active root on a non-autocommit psycopg connection. Logical
    begin before the first SQL is supported; no DBAPI INTRANS state is required.
    Unsupported or unverifiable drivers refuse. No Session, transaction control,
    historical import, or created_at override is introduced here.
    """
    values = _current_audit_event_values(
        tenant_id=tenant_id,
        actor_party_id=actor_party_id,
        actor_type=actor_type,
        actor_id=actor_id,
        actor_label=actor_label,
        source_application=source_application,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        request_id=request_id,
        status_code=status_code,
        is_success=is_success,
        ip_address=ip_address,
        user_agent=user_agent,
        occurred_at=occurred_at,
        details=details,
    )
    if connection.closed or connection.invalidated:
        raise ValueError("audit append requires a live caller transaction")
    root = connection.get_transaction()
    if root is None or not root.is_active or not connection.in_transaction():
        raise ValueError("audit append requires an active caller transaction")
    if (
        connection.dialect.name != "postgresql"
        or connection.dialect.driver != "psycopg"
    ):
        raise ValueError("audit append requires a PostgreSQL psycopg connection")
    if connection.get_execution_options().get("isolation_level") == "AUTOCOMMIT":
        raise ValueError("audit append refuses autocommit")
    autocommit = getattr(connection.connection.driver_connection, "autocommit", None)
    if autocommit is not False:
        raise ValueError("audit append requires verified non-autocommit psycopg")
    # The ORM's ordinary None handling omits this server-defaulted value.
    # Core must do the same so a current event gets the database's now().
    if values["occurred_at"] is None:
        del values["occurred_at"]
    statement = (
        sa.insert(cast(sa.Table, AuditEvent.__table__))
        .values(**values)
        .returning(AuditEvent.id)
    )
    return connection.execute(statement).scalar_one()


def write_platform_audit_event(
    db: Session,
    *,
    actor_admin_id: UUID | None,
    action: str,
    entity_type: str,
    entity_id: str | None = None,
    details: dict[str, object] | None = None,
) -> PlatformAuditEvent:
    """Record a PLATFORM-level audit event (no tenant context). Same add/flush
    contract as `write_audit_event`; the actor is a `PlatformAdmin` and the
    action must be declared by an installed manifest."""
    active_audit_actions().require(action)
    refuse_coordinate_details(details)
    event = PlatformAuditEvent(
        actor_admin_id=actor_admin_id,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        details=_hide_named(entity_type, details),
    )
    db.add(event)
    db.flush()
    return event


__all__ = [
    "ACTOR_TYPES",
    "AUDIT_DETAILS_MAX_DEPTH",
    "AUDIT_FORBIDDEN_DETAIL_KEYS",
    "AuditDetailsCoordinateError",
    "AuditEvent",
    "MissingAuditActorError",
    "PlatformAuditEvent",
    "UnattributedAuditEventError",
    "UnknownAuditActorTypeError",
    "resolve_audit_actor",
    "refuse_coordinate_details",
    "resolve_event_attribution",
    "write_audit_event",
    "write_platform_audit_event",
    "insert_platform_audit_event",
]


def insert_platform_audit_event(
    connection: Connection,
    *,
    action: str,
    entity_type: str,
    entity_id: str | None = None,
    details: dict[str, object] | None = None,
) -> None:
    """`write_platform_audit_event` for an offline command, which holds one
    database connection and builds no session. Same declaration and detail
    checks; no actor, because the command has no signed-in administrator."""
    active_audit_actions().require(action)
    refuse_coordinate_details(details)
    connection.execute(
        sa.insert(PlatformAuditEvent).values(
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            details=details or {},
        )
    )
