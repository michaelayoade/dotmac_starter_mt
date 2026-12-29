"""Incoming calls held for the worker.

A process that can seal and not open cannot check a signature. It stores the
call exactly as it arrived, sealed, and answers 202; the worker opens it,
checks it and only then acts. A call is deleted when its events are recorded,
when its signature is wrong or its check crashes, or when it is too old; until
then it is kept, so a connection that is off for a while loses nothing. Size,
number and age are limited, because whoever knows the address can write here.
Old calls go when the worker runs and when the next one arrives at the same
address.

A provider that needs its own words in the reply, or a challenge answered while
it waits, cannot be served this way.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import table_words
from dotmac_kernel.app_keys import register_sealed_store
from dotmac_kernel.keeping_times import removal_held
from dotmac_kernel.models import Base, uuid_pk
from dotmac_kernel.namespaces import schema_table_args
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_crypto import (
    SEALED_PREFIX,
    SealContext,
    SealedValueError,
    open_secret,
    seal_secret,
)
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
    resolve,
)
from sqlalchemy import ForeignKey, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from dotmac_integration.capability_registry import CapabilityRegistry
from dotmac_integration.discovery import ConnectorRegistry
from dotmac_integration.ingress import (
    Acknowledgement,
    EndpointAddress,
    EndpointRetired,
    IngressCode,
    IngressOutcome,
    IngressRefused,
    PayloadTooLarge,
    SecretsUnavailable,
    UnitOfWork,
    prepare_ingress,
    receive,
    refusal_outcome,
)
from dotmac_integration.models import SCHEMA, _organisation, _own
from dotmac_integration.operations import record_operation
from dotmac_integration.outside import noting
from dotmac_integration.planes import PLATFORM, bindings, owner
from dotmac_integration.sealed_inputs import (
    destination_of,
    discard_sealed_rows,
)
from dotmac_integration.spi import IngressRequest

MAX_HELD_BODY: Final = 256 * 1024
#: Header and query names and values together.
MAX_HELD_FIELDS: Final = 16 * 1024
MAX_HELD_PER_BINDING: Final = 100
#: How long a call that cannot be checked yet is kept: a setting of the platform.
KEEP_HOURS: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("integration"),
    key="held_call.keep_hours",
    value_type=SettingValueType("integer"),
    default=24,
    label="Hours an unchecked incoming call is kept",
    description="An older held call is deleted and recorded in the audit.",
    min_value=1,
    max_value=720,
)
register_specs([KEEP_HOURS])
HELD_AUDIT_ACTIONS: Final = ("held_call.expired",)


class _HeldColumns:
    id: Mapped[UUID] = uuid_pk()
    sealed_value: Mapped[str] = mapped_column(Text, nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False
    )


class HeldCall(Base, _HeldColumns):
    """One call, sealed, waiting for the worker."""

    __tablename__ = "held_calls"
    __table_args__ = (schema_table_args(SCHEMA),)

    installation_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(f"{SCHEMA}.connector_installations.id", ondelete="CASCADE"),
        nullable=False,
    )
    capability_binding_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(f"{SCHEMA}.capability_bindings.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )


class TenantHeldCall(Base, _HeldColumns):
    """``HeldCall`` of one organisation."""

    __tablename__ = "tenant_held_calls"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "id", name="uq_tenant_held_calls_id"),
        _own(
            "tenant_held_calls",
            "installation_id",
            "tenant_connector_installations",
            "installation",
        ),
        _own(
            "tenant_held_calls",
            "capability_binding_id",
            "tenant_capability_bindings",
            "binding",
        ),
        sa.Index("ix_tenant_held_calls_binding", "tenant_id", "capability_binding_id"),
        sa.Index("ix_tenant_held_calls_received", "tenant_id", "received_at"),
        schema_table_args(SCHEMA),
    )

    tenant_id: Mapped[UUID] = _organisation()
    installation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    capability_binding_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)


def held_calls_of(tenant_id: UUID) -> Any:
    return HeldCall if tenant_id == PLATFORM else TenantHeldCall


class HeldCallsFull(IngressRefused):
    """Too many calls wait at this address; the sender tries again."""

    MESSAGE = "too many calls are waiting to be checked"
    CODE = IngressCode.HELD_CALLS_FULL
    STATUS = 429


@dataclass(frozen=True, slots=True)
class HeldRun:
    accepted: int = 0
    rejected: int = 0
    expired: int = 0
    kept: int = 0
    crashed: int = 0


def _context(
    installation_id: UUID, binding_id: UUID, tenant_id: UUID = PLATFORM
) -> SealContext:
    hosts, port, mode = destination_of(None)
    return SealContext(
        tenant_id,
        installation_id,
        json.dumps(["held-call", str(binding_id)]),
        hosts,
        port,
        mode,
    )


def _mine(held: Any, tenant_id: UUID) -> tuple[Any, ...]:
    """The organisation's rows, also for a login that sees all of them."""
    return () if tenant_id == PLATFORM else (held.tenant_id == tenant_id,)


def _expire(db: Any, moment: datetime, tenant_id: UUID, *where: Any) -> int:
    """Delete what is too old, with one audit line for each and no content.

    The audit, not a logger: this module installs none.
    """
    if tenant_id != PLATFORM and removal_held(db, tenant_id):  # a legal hold
        return 0
    organisation = None if tenant_id == PLATFORM else tenant_id
    kept_for = timedelta(hours=resolve(db, KEEP_HOURS, tenant_id=organisation))
    held = held_calls_of(tenant_id)
    gone = db.execute(
        sa.delete(held)
        .where(held.received_at < moment - kept_for, *_mine(held, tenant_id), *where)
        .returning(held.id, held.capability_binding_id)
    ).all()
    for call_id, binding_id in gone:
        record_operation(
            db,
            action=HELD_AUDIT_ACTIONS[0],
            entity_type="held_call",
            entity_id=str(call_id),
            details={"binding_id": str(binding_id)},
            tenant_id=tenant_id,
        )
    return len(gone)


def hold_call(
    open_unit_of_work: UnitOfWork,
    *,
    endpoint: EndpointAddress,
    request: IngressRequest,
    registry: ConnectorRegistry,
    now: datetime | None = None,
    tenant_id: UUID = PLATFORM,
) -> IngressOutcome:
    """Store one delivery for the worker. Needs no key that opens."""
    moment = now or datetime.now(UTC)
    fields = (*request.headers.items(), *request.params.items())
    if (
        len(request.raw_body) > MAX_HELD_BODY
        or sum(len(k) + len(v) for k, v in fields) > MAX_HELD_FIELDS
    ):
        return refusal_outcome(PayloadTooLarge())
    written = json.dumps(
        {
            "body": base64.b64encode(request.raw_body).decode(),
            "headers": dict(request.headers),
            "params": dict(request.params),
        }
    )
    held = held_calls_of(tenant_id)
    bound = bindings(tenant_id)
    try:
        with open_unit_of_work() as db:
            prepared = prepare_ingress(
                db, endpoint=endpoint, registry=registry, tenant_id=tenant_id
            )
            db.execute(  # one writer counts at a time
                sa.select(bound.id)
                .where(bound.id == prepared.binding_id)
                .with_for_update()
            )
            here = held.capability_binding_id == prepared.binding_id
            _expire(db, moment, tenant_id, here)
            waiting = db.execute(
                sa.select(sa.func.count()).select_from(held).where(here)
            ).scalar_one()
            if waiting >= MAX_HELD_PER_BINDING:
                raise HeldCallsFull()
            db.add(
                held(
                    **owner(tenant_id),
                    installation_id=prepared.installation_id,
                    capability_binding_id=prepared.binding_id,
                    sealed_value=seal_secret(
                        written,
                        _context(
                            prepared.installation_id, prepared.binding_id, tenant_id
                        ),
                    ),
                    received_at=moment,
                )
            )
    except EndpointRetired as exc:
        if tenant_id != PLATFORM:  # counted, so that someone sees it still calls
            noting(
                open_unit_of_work,
                tenant_id=tenant_id,
                binding_id=exc.binding_id,
                kind="call",
                code="retired_connection",
                size=len(request.raw_body),
            )
        return refusal_outcome(exc)
    except IngressRefused as exc:
        return refusal_outcome(exc)
    except SealedValueError:
        return refusal_outcome(SecretsUnavailable())
    finally:  # an error report records local variables
        written = fields = request = None  # type: ignore[assignment]
    return IngressOutcome(
        status_code=202,
        code=IngressCode.HELD,
        installation_id=prepared.installation_id,
        binding_id=prepared.binding_id,
        acknowledgement=Acknowledgement().resolved("text/plain"),
    )


def _delete(open_unit_of_work: UnitOfWork, call_id: UUID, tenant_id: UUID) -> None:
    held = held_calls_of(tenant_id)
    with open_unit_of_work() as db:
        db.execute(sa.delete(held).where(held.id == call_id, *_mine(held, tenant_id)))


def _heard(open_unit_of_work: UnitOfWork, call_id: UUID, tenant_id: UUID) -> None:
    """A verified call is a real answer: the connection is no longer untested."""
    from dotmac_integration import connections

    with open_unit_of_work() as db:
        row = db.get(held_calls_of(tenant_id), call_id)
        if row is not None:
            connections.mark_read(db, tenant_id, row.installation_id)


def process_held_calls(
    open_unit_of_work: UnitOfWork,
    *,
    registry: ConnectorRegistry,
    capabilities: CapabilityRegistry | None = None,
    limit: int = 1000,
    now: datetime | None = None,
    tenant_id: UUID = PLATFORM,
) -> HeldRun:
    """Check and apply what is waiting. Worker only.

    Whatever fails on our side, a connection that is off included, is kept for
    the next run until it is too old; a repeat changes nothing, because events
    are recorded once.
    """
    moment = now or datetime.now(UTC)
    counts = {"accepted": 0, "rejected": 0, "kept": 0, "crashed": 0}
    with open_unit_of_work() as db:
        expired = _expire(db, moment, tenant_id)
        held = held_calls_of(tenant_id)
        waiting = list(
            db.execute(
                sa.select(held.id)
                .where(*_mine(held, tenant_id))
                .order_by(held.received_at)
                .limit(limit)
            ).scalars()
        )
    for call_id in waiting:
        try:
            result = _check(
                open_unit_of_work,
                call_id,
                registry=registry,
                capabilities=capabilities,
                tenant_id=tenant_id,
            )
        except Exception:  # one call never stops the others; counted as kept
            result = "kept"
        if result is None:
            continue
        if result == "accepted" and tenant_id != PLATFORM:
            _heard(open_unit_of_work, call_id, tenant_id)
        if result != "kept":
            _delete(open_unit_of_work, call_id, tenant_id)
        counts[result] += 1
    return HeldRun(expired=expired, **counts)


def _check(
    open_unit_of_work: UnitOfWork,
    call_id: UUID,
    *,
    registry: ConnectorRegistry,
    capabilities: CapabilityRegistry | None,
    tenant_id: UUID,
) -> str | None:
    """What becomes of one call. `None`: another worker has removed it."""
    with open_unit_of_work() as db:
        row = db.get(held_calls_of(tenant_id), call_id)
        if row is None or (tenant_id != PLATFORM and row.tenant_id != tenant_id):
            return None
        binding = db.get(bindings(tenant_id), row.capability_binding_id)
        key = binding.ingress_endpoint_key if binding else None
        received = row.received_at
        sealed = row.sealed_value
        binding_id = row.capability_binding_id
        context = _context(row.installation_id, row.capability_binding_id, tenant_id)
    if received.tzinfo is None:  # SQLite keeps no zone
        received = received.replace(tzinfo=UTC)
    verified: list[object] = []  # filled once the signature check has returned
    try:
        written: Any = json.loads(open_secret(sealed, context))
        size = len(written["body"]) * 3 // 4  # base64, near enough
        outcome = receive(
            open_unit_of_work,
            endpoint=EndpointAddress(key or ""),
            request=IngressRequest(
                raw_body=base64.b64decode(written["body"]),
                headers=written["headers"],
                params=written["params"],
                received_at=received,
            ),
            registry=registry,
            observe_verification=verified.append,
            capabilities=capabilities,
            tenant_id=tenant_id,
        )
    except SealedValueError:
        return "kept"
    finally:
        written = None
    if outcome.status_code < 300:
        return "accepted"
    if outcome.code is IngressCode.SIGNATURE_REJECTED:
        if tenant_id != PLATFORM:
            noting(
                open_unit_of_work,
                tenant_id=tenant_id,
                binding_id=binding_id,
                kind="call",
                code="signature_rejected",
                size=size,
            )
        return "rejected"
    broke = (IngressCode.CONNECTOR_RAISED, IngressCode.CONNECTOR_CONTRACT)
    return "crashed" if outcome.code in broke and not verified else "kept"


class _Store:
    """`dotmac-app-key rewrite`: move waiting calls onto the active key."""

    def rewrite(self, connection: Any, active_key_id: str) -> int:
        return sum(
            _rewrite(connection, table, active_key_id)
            for table in (HeldCall, TenantHeldCall)
        )

    def discard(self, connection: Any, key_ids: Sequence[str] | None) -> int:
        return sum(
            discard_sealed_rows(connection, table, key_ids)
            for table in (HeldCall, TenantHeldCall)
        )


def _rewrite(connection: Any, table: Any, active_key_id: str) -> int:
    mapped = connection.get_execution_options().get("schema_translate_map", {})
    if not sa.inspect(connection).has_table(
        table.__tablename__, schema=mapped.get(SCHEMA, SCHEMA)
    ):
        return 0
    columns = [
        table.id,
        table.installation_id,
        table.capability_binding_id,
        table.sealed_value,
    ]
    if table is TenantHeldCall:
        columns.append(table.tenant_id)
    rows = connection.execute(
        sa.select(*columns).where(
            table.sealed_value.not_like(f"{SEALED_PREFIX}{active_key_id}:%")
        )
    ).all()
    moved = 0
    for row in rows:
        context = _context(
            row.installation_id,
            row.capability_binding_id,
            row.tenant_id if table is TenantHeldCall else PLATFORM,
        )
        try:
            sealed = seal_secret(open_secret(row.sealed_value, context), context)
        except SealedValueError:
            continue
        moved += connection.execute(
            sa.update(table)
            .where(table.id == row.id, table.sealed_value == row.sealed_value)
            .values(sealed_value=sealed)
        ).rowcount
    return moved


register_sealed_store(_Store())

# -- the register: tables that are no record (docs/RELATIONSHIP_WORDS.md) ------

table_words.say(
    TenantHeldCall,
    written_by=(
        "dotmac_integration.held_calls:hold_call",
        "dotmac_integration.held_calls:_delete",
        "dotmac_integration.held_calls:_expire",
        "dotmac_integration.held_calls:_rewrite",
        "dotmac_integration.sealed_inputs:discard_sealed_rows",
    ),
    shown=False,
)

__all__ = [
    "HELD_AUDIT_ACTIONS",
    "KEEP_HOURS",
    "HeldCall",
    "HeldCallsFull",
    "HeldRun",
    "TenantHeldCall",
    "held_calls_of",
    "MAX_HELD_BODY",
    "MAX_HELD_FIELDS",
    "MAX_HELD_PER_BINDING",
    "hold_call",
    "process_held_calls",
]
