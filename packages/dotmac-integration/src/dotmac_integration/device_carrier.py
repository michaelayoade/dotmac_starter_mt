"""The integrator as a device module asks for it: by connection name.

Reads are queries made with no transaction open; changes are queued as a
provision operation in the caller's transaction and carried out by the engine,
which never sends an uncertain one again. The shape is the device module's
``Carrier``; neither side imports the other.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from datetime import datetime
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa

from dotmac_integration import brought
from dotmac_integration.capability_registry import capability_registry
from dotmac_integration.connector_source import connector_registry
from dotmac_integration.device_sessions import DeviceBusy, session_slot
from dotmac_integration.engine_context import running_in_task
from dotmac_integration.export_sink import taking
from dotmac_integration.outside import noting
from dotmac_integration.planes import bindings, installations
from dotmac_integration.provisioning import (
    ProvisionError,
    operations_of,
    refusal_of,
    request_provision_cancel,
    submit_provision_operation,
)
from dotmac_integration.query_contract import (
    QueryInvocationError,
    QueryPreparationError,
    execute_prepared_query,
    prepare_query,
)
from dotmac_integration.spi import ProvisionStep, QueryStatus

_OUTCOMES: Final = {
    "planned": "waiting",
    "applying": "waiting",
    "succeeded": "done",
    "failed": "refused",
    "cancelled": "not_sent",
    "reconciliation_required": "unknown",
}


def _plain(value: object) -> Any:
    if isinstance(value, Mapping):
        return {key: _plain(held) for key, held in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(held) for held in value]
    return value


class IntegratorCarrier:
    def _binding(
        self, db: Any, tenant_id: UUID, connection: str, capability_id: str
    ) -> UUID:
        installation, binding = installations(tenant_id), bindings(tenant_id)
        found = (
            db.execute(
                sa.select(binding.id)
                .join(installation, installation.id == binding.installation_id)
                .where(
                    installation.tenant_id == tenant_id,
                    installation.name == connection,
                    binding.capability_id == capability_id,
                    binding.state == "enabled",
                )
            )
            .scalars()
            .all()
        )
        if len(found) != 1:
            raise LookupError("no connection of that name does this")
        return found[0]

    def device_connections(
        self, db: Any, tenant_id: UUID, capability_ids: tuple[str, ...]
    ) -> list[str]:
        """The names of the connections set up to do any of these."""
        installation, binding = installations(tenant_id), bindings(tenant_id)
        return sorted(
            set(
                db.scalars(
                    sa.select(installation.name)
                    .join(binding, binding.installation_id == installation.id)
                    .where(
                        installation.tenant_id == tenant_id,
                        binding.capability_id.in_(capability_ids),
                        binding.state == "enabled",
                    )
                ).all()
            )
        )

    def served(self, db: Any, tenant_id: UUID) -> frozenset[str]:
        """What the organisation's connections can be asked, on or off."""
        installation = installations(tenant_id)
        keys = db.scalars(
            sa.select(installation.connector_key).where(
                installation.tenant_id == tenant_id,
                installation.state != "retired",
            )
        ).all()
        registry = connector_registry()
        return frozenset(
            declared.capability_id
            for key in set(keys)
            if key in registry.keys
            for declared in registry.plugin(key).manifest.capabilities
        )

    def read(
        self,
        open_session: Callable[[], AbstractContextManager[Any]],
        tenant_id: UUID,
        connection: str,
        capability_id: str,
        payload: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        registry = connector_registry()
        binding_id = None

        def noted(code: str) -> None:
            if binding_id is not None:
                noting(
                    open_session,
                    tenant_id=tenant_id,
                    binding_id=binding_id,
                    kind="read",
                    code=code,
                )

        try:
            with open_session() as db:
                binding_id = self._binding(db, tenant_id, connection, capability_id)
                prepared = prepare_query(
                    db,
                    binding_id,
                    payload,
                    registry=registry,
                    capability_registry=capability_registry(),
                    tenant_id=tenant_id,
                )
            with (
                running_in_task(),
                session_slot(
                    registry.plugin(prepared.connector_key),
                    prepared.installation_id,
                    "read",
                ),
            ):
                result = execute_prepared_query(
                    prepared,
                    registry=registry,
                    capability_registry=capability_registry(),
                )
        except DeviceBusy:
            raise LookupError("device_busy") from None
        except (QueryPreparationError, QueryInvocationError, ValueError) as exc:
            noted(type(exc).__name__)
            raise LookupError(type(exc).__name__) from None
        if result.status is not QueryStatus.SUCCEEDED:
            noted(result.status.value)
            raise LookupError(result.status.value)
        return _plain(result.observation)

    # ── exports: sealed here, handed only to the module that asked ──────────

    def bring(
        self,
        open_session: Callable[[], AbstractContextManager[Any]],
        tenant_id: UUID,
        connection: str,
        capability_id: str,
        payload: Mapping[str, Any],
        *,
        owner: str,
        expires_at: datetime,
    ) -> Mapping[str, Any]:
        """A read whose content the connector hands to the sealed store: the
        answer holds its reference. ``open_session`` commits on leaving.
        ``LookupError("no_key")`` before the device is asked."""
        with open_session() as db:
            limit = brought.limit_for(db, tenant_id)
            binding = self._binding(db, tenant_id, connection, capability_id)
            installation = db.get(bindings(tenant_id), binding).installation_id
        with taking(limit) as box:
            try:
                answer = self.read(
                    open_session, tenant_id, connection, capability_id, payload
                )
            except LookupError:
                if box.too_big:
                    raise LookupError("too_big") from None
                raise
            reference = str(answer.get("reference"))
            held = box.taken.get(reference)
            if held is None or held[0] != installation:
                raise LookupError("nothing_brought")
            content = held[1]
        with open_session() as db:
            brought.keep(
                db,
                tenant_id,
                reference,
                owner=owner,
                installation_id=installation,
                capability_id=capability_id,
                content=content,
                expires_at=expires_at,
            )
        return answer

    def brought(self, db: Any, tenant_id: UUID, reference: str, *, owner: str) -> bytes:
        return brought.opened(db, tenant_id, reference, owner=owner)

    def keep_until(
        self,
        db: Any,
        tenant_id: UUID,
        reference: str,
        *,
        owner: str,
        expires_at: datetime,
    ) -> None:
        brought.keep_until(db, tenant_id, reference, owner=owner, expires_at=expires_at)

    def discard(self, db: Any, tenant_id: UUID, reference: str, *, owner: str) -> None:
        brought.discard(db, tenant_id, reference, owner=owner)

    def device_connection_ids(
        self, db: Any, tenant_id: UUID, capability_ids: tuple[str, ...]
    ) -> dict[str, UUID]:
        """As `device_connections`, each name with its id; a name two
        connections share is left out."""
        installation, binding = installations(tenant_id), bindings(tenant_id)
        found: dict[str, set[UUID]] = {}
        for name, held in db.execute(
            sa.select(installation.name, installation.id)
            .join(binding, binding.installation_id == installation.id)
            .where(
                installation.tenant_id == tenant_id,
                binding.capability_id.in_(capability_ids),
                binding.state == "enabled",
            )
        ).all():
            found.setdefault(name, set()).add(held)
        return {name: min(ids) for name, ids in found.items() if len(ids) == 1}

    def send(
        self,
        db: Any,
        tenant_id: UUID,
        connection: str,
        capability_id: str,
        operation: str,
        step_input: Mapping[str, Any],
        command_id: str,
        secrets: Mapping[str, str] | None = None,
    ) -> str:
        try:
            queued, _ = submit_provision_operation(
                db,
                capability_binding_id=self._binding(
                    db, tenant_id, connection, capability_id
                ),
                command_id=command_id,
                steps=[
                    ProvisionStep(
                        step_key="change",
                        endpoint_code=operation,
                        input={**step_input, "operation": operation},
                    )
                ],
                registry=connector_registry(),
                contracts=capability_registry(),
                secrets=secrets,
                tenant_id=tenant_id,
            )
        except (ProvisionError, LookupError) as exc:
            raise ValueError(type(exc).__name__) from None
        return str(queued.id)

    def withdraw(self, db: Any, tenant_id: UUID, operation_ref: str) -> None:
        held = db.get(operations_of(tenant_id), UUID(operation_ref))
        if held is not None and held.tenant_id == tenant_id:
            request_provision_cancel(db, held, reason="device taken back")

    def outcome(self, db: Any, tenant_id: UUID, operation_ref: str) -> str:
        held = db.get(operations_of(tenant_id), UUID(operation_ref))
        if held is None or held.tenant_id != tenant_id:
            return "not_sent"
        return _OUTCOMES.get(held.state, "unknown")

    def why(self, db: Any, tenant_id: UUID, operation_ref: str) -> str:
        held = db.get(operations_of(tenant_id), UUID(operation_ref))
        if held is None or held.tenant_id != tenant_id:
            return ""
        return refusal_of(db, held)


__all__ = ["IntegratorCarrier"]
