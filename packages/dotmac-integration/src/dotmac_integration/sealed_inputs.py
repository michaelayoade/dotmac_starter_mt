"""Secrets an owner supplies with a provisioning plan.

A step input names a secret: one supplied with the plan, or one the connection
already lists. A caller never says where a secret is read from. A supplied value
is sealed before any row exists, to the app's outside key: the web process stores
them and cannot read them back. Each is bound to its installation, operation,
step, name and the installation's network targets, so a copied row or a changed
destination does not open. Erased when the operation reaches a final state. An
organisation's values are bound to it as well.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import unquote, unquote_plus
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import table_words
from dotmac_kernel.app_keys import register_sealed_store
from dotmac_kernel.models import Base, uuid_pk
from dotmac_kernel.namespaces import schema_table_args
from dotmac_kernel.settings_crypto import (
    SEALED_PREFIX,
    SealContext,
    SealedValueError,
    open_secret,
    seal_secret,
)
from sqlalchemy import ForeignKey, String, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from dotmac_integration.models import (
    SCHEMA,
    ConnectorConfigRevision,
    TenantConnectorConfigRevision,
    _organisation,
    _own,
)
from dotmac_integration.planes import PLATFORM, owner, revisions, scope_of
from dotmac_integration.spi import (
    ProvisioningResult,
    network_targets_from_json,
    network_targets_to_json,
)

_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_SHORTEST = 4
_FINAL = ("succeeded", "failed", "cancelled", "reconciliation_required")
Destination = tuple[tuple[str, ...], int, str]


class _StepSecretColumns:
    id: Mapped[UUID] = uuid_pk()
    step_key: Mapped[str] = mapped_column(String(160), nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    #: The immutable revision whose targets the value was bound to.
    config_revision_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    sealed_value: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


class ProvisionStepSecret(Base, _StepSecretColumns):
    """One sealed value of one step. The column name `sealed_value` is what the
    key command counts and the database guard watches."""

    __tablename__ = "provision_step_secrets"
    __table_args__ = (
        UniqueConstraint("step_id", "name", name="uq_provision_step_secrets_name"),
        schema_table_args(SCHEMA),
    )

    operation_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(f"{SCHEMA}.provision_operations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    step_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(f"{SCHEMA}.provision_step_attempts.id", ondelete="CASCADE"),
        nullable=False,
    )


class TenantProvisionStepSecret(Base, _StepSecretColumns):
    """``ProvisionStepSecret`` of one organisation."""

    __tablename__ = "tenant_provision_step_secrets"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tenant_step_secrets_id"),
        UniqueConstraint(
            "tenant_id", "step_id", "name", name="uq_tenant_step_secrets_name"
        ),
        _own(
            "tenant_step_secrets",
            "operation_id",
            "tenant_provision_operations",
            "operation",
        ),
        _own(
            "tenant_step_secrets", "step_id", "tenant_provision_step_attempts", "step"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "config_revision_id"],
            [
                f"{SCHEMA}.tenant_connector_config_revisions.tenant_id",
                f"{SCHEMA}.tenant_connector_config_revisions.id",
            ],
            name="fk_tenant_step_secrets_revision",
        ),
        sa.Index("ix_tenant_step_secrets_operation", "tenant_id", "operation_id"),
        schema_table_args(SCHEMA),
    )

    tenant_id: Mapped[UUID] = _organisation()
    operation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    step_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)


def step_secrets_of(tenant_id: UUID) -> Any:
    return ProvisionStepSecret if tenant_id == PLATFORM else TenantProvisionStepSecret


def destination_of(targets_json: object) -> Destination:
    """What `SealContext` binds as hosts, port and mode."""
    targets = network_targets_to_json(network_targets_from_json(targets_json))
    digest = hashlib.sha256(json.dumps(targets, sort_keys=True).encode()).hexdigest()
    hosts = tuple(sorted({str(t["cidr"]) for t in targets})) or ("none",)
    ports = [int(str(t["first_port"])) for t in targets]
    return hosts, min(ports, default=1), f"targets:{digest[:32]}"


def _context(
    destination: Destination,
    installation_id: UUID,
    operation_id: UUID,
    step_key: str,
    name: str,
    tenant_id: UUID = PLATFORM,
) -> SealContext:
    hosts, port, mode = destination
    return SealContext(
        tenant_id,
        installation_id,
        json.dumps(["provision", str(operation_id), step_key, name]),
        hosts,
        port,
        mode,
    )


def _names_in(node: object) -> Iterable[str]:
    if isinstance(node, Mapping):
        for key, value in node.items():
            if key in ("secret", "secret_ref") and isinstance(value, str):
                yield value
            yield from _names_in(value)
    elif isinstance(node, list | tuple):
        for value in node:
            yield from _names_in(value)


def _strings_in(node: object) -> Iterable[str]:
    if isinstance(node, Mapping):
        for key, value in node.items():
            yield str(key)
            yield from _strings_in(value)
    elif isinstance(node, list | tuple):
        for value in node:
            yield from _strings_in(value)
    elif node is not None:
        yield str(node)


_ESCAPES = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}
_ESCAPE = re.compile(r'\\(u[0-9a-fA-F]{4}|["\\/bfnrt])')
_BASE64 = re.compile(r"[A-Za-z0-9+/_-]{6,}={0,2}")
_HEX = re.compile(r"(?:[0-9a-fA-F]{2}){4,}")


def _unescaped(text: str) -> str:
    def plain(match: re.Match[str]) -> str:
        found = match.group(1)
        if found.startswith("u"):
            return chr(int(found[1:], 16))
        return _ESCAPES.get(found, found)

    return _ESCAPE.sub(plain, text)


def _decoded(text: str) -> Iterable[str]:
    # Line breaks removed as well: base64 is often wrapped.
    joined = text.replace("\r", "").replace("\n", "")
    for token in {*_BASE64.findall(text), *_BASE64.findall(joined)}:
        whole = token.rstrip("=").translate(str.maketrans("-_", "+/"))
        # `/` and `-` are base64 characters too, so a value after one of them
        # may start at any of the four alignments.
        for start in range(4):
            body = whole[start:]
            body = body[: len(body) - 1] if len(body) % 4 == 1 else body
            padded = body + "=" * (-len(body) % 4)
            yield base64.b64decode(padded).decode("utf-8", "ignore")
    for token in _HEX.findall(text):
        yield bytes.fromhex(token).decode("utf-8", "ignore")


def _readings(texts: Iterable[str]) -> set[str]:
    """Each text as written, and as JSON, URL, base64 or hex would read it."""
    seen = set(texts)
    latest = list(seen)
    for _ in range(2):  # twice: JSON inside a URL, base64 inside JSON
        found = {
            reading
            for text in latest
            for reading in (
                _unescaped(text),
                unquote(text),
                unquote_plus(text),
                *_decoded(text),
            )
        }
        latest = list(found - seen)
        seen |= found
    return seen


def _holds(node: object, values: Iterable[str]) -> bool:
    # Under four characters a match is coincidence, not evidence.
    texts = _readings(_strings_in(node))
    return any(len(v) >= _SHORTEST and v in text for v in values for text in texts)


@dataclass(frozen=True)
class StepSecrets:
    values: Mapping[str, str] = field(repr=False)
    by_step: Mapping[str, tuple[str, ...]]
    declared: frozenset[str]

    @classmethod
    def check(
        cls,
        db: Any,
        installation: Any,
        secrets: Mapping[str, str] | None,
        inputs: Mapping[str, object],
        *,
        plain: tuple[str, ...],
    ) -> StepSecrets:
        """Refuse before any row. Messages carry names, never values."""
        from dotmac_integration.secret_refs import SecretValueError

        values = dict(secrets or {})
        revision = _revision(db, installation)
        held = frozenset((revision.secret_refs if revision else None) or {})
        for name, value in values.items():
            if not _NAME.fullmatch(name):
                raise SecretValueError("a secret name is not a plain name")
            if name in held:
                raise SecretValueError(f"secret {name!r} is already the connection's")
            if not isinstance(value, str) or len(value) < _SHORTEST:
                # A shorter one cannot be searched for in what comes back.
                raise SecretValueError(
                    f"secret {name!r} is not text of {_SHORTEST} characters or more"
                )
        by_step = {
            key: tuple(sorted(set(_names_in(node)) & set(values)))
            for key, node in inputs.items()
        }
        unused = set(values) - {n for names in by_step.values() for n in names}
        if unused:
            raise SecretValueError(f"no step names secret {sorted(unused)[0]!r}")
        if _holds([list(plain), dict(inputs)], values.values()):
            raise SecretValueError("a secret value also appears in the clear plan")
        return cls(values, by_step, held | frozenset(values))

    def require_same(self, db: Any, operation: Any) -> None:
        """A replay names the same secrets. Values cannot be compared here."""
        if operation.state in _FINAL:
            return
        stored = {(row.step_key, row.name) for row in _rows(db, operation)}
        if stored != {(s, n) for s, names in self.by_step.items() for n in names}:
            from dotmac_integration.provisioning import ProvisionConflict

            raise ProvisionConflict("provision command id names other secrets")


def _revision(db: Any, installation: Any) -> Any:
    if not installation.current_config_revision_id:
        return None
    return db.get(
        revisions(scope_of(installation)), installation.current_config_revision_id
    )


def _side(operation: Any) -> UUID:
    from dotmac_integration.provisioning import operation_scope

    return operation_scope(operation)


def _rows(db: Any, operation: Any) -> list[Any]:
    held = step_secrets_of(_side(operation))
    return list(
        db.execute(sa.select(held).where(held.operation_id == operation.id)).scalars()
    )


def store_secrets(
    db: Any,
    operation: Any,
    step_rows: Iterable[Any],
    installation: Any,
    supplied: StepSecrets,
) -> None:
    if not supplied.values:
        return
    revision = _revision(db, installation)
    destination = destination_of(revision.network_targets_json if revision else None)
    tenant_id = _side(operation)
    held = step_secrets_of(tenant_id)
    for step in step_rows:
        for name in supplied.by_step.get(step.step_key, ()):
            db.add(
                held(
                    **owner(tenant_id),
                    operation_id=operation.id,
                    step_id=step.id,
                    step_key=step.step_key,
                    name=name,
                    config_revision_id=revision.id if revision else None,
                    sealed_value=seal_secret(
                        supplied.values[name],
                        _context(
                            destination,
                            installation.id,
                            operation.id,
                            step.step_key,
                            name,
                            tenant_id,
                        ),
                    ),
                )
            )
    db.flush()


def load_secrets(db: Any, operation: Any, revision: Any) -> dict[str, Any]:
    """The `PreparedProvision` fields: still sealed."""
    rows = _rows(db, operation)
    return {
        "step_secrets": tuple((r.step_key, r.name, r.sealed_value) for r in rows),
        "destination": destination_of(
            revision.network_targets_json if revision else None
        ),
    }


def open_secrets(prepared: Any) -> dict[str, str] | None:
    """This unit's values (all of them for `plan`), or None if one will not
    open. Needs the worker's private key."""
    opened: dict[str, str] = {}
    for step_key, name, sealed in prepared.step_secrets:
        if prepared.step_key not in (None, step_key):
            continue
        try:
            opened[name] = open_secret(
                sealed,
                _context(
                    prepared.destination,
                    prepared.installation_id,
                    prepared.operation_id,
                    step_key,
                    name,
                    prepared.tenant_id,
                ),
            )
        except SealedValueError:
            return None
    return opened


def missing(prepared: Any, secrets: Mapping[str, object]) -> list[str]:
    """Names this unit's input asks for that are not at hand: checked again
    before anything is sent, as the connection may have changed since submit."""
    steps = prepared.steps if prepared.step is None else (prepared.step,)
    named = {name for step in steps for name in _names_in(step.input)}
    return sorted(named - set(secrets))


def reason_holds_a_secret(
    db: Any, operation: Any, revision: Any, connection_values: Mapping[str, str]
) -> bool:
    """A cancel reason against every value this operation can know. Worker."""
    fields = load_secrets(db, operation, revision)
    values = list(connection_values.values())
    for step_key, name, sealed in fields["step_secrets"]:
        context = _context(
            fields["destination"],
            operation.installation_id,
            operation.id,
            step_key,
            name,
            _side(operation),
        )
        try:
            values.append(open_secret(sealed, context))
        except SealedValueError:
            continue
    return _holds(operation.cancel_reason, values)


def leaked(result: ProvisioningResult, values: Iterable[object]) -> bool:
    return _holds(
        [dict(result.evidence), result.error_code, result.provider_operation_ref],
        [v for v in values if isinstance(v, str)],
    )


def erase_secrets(db: Any, operation: Any) -> None:
    if operation.state in _FINAL:
        held = step_secrets_of(_side(operation))
        db.execute(
            sa.delete(held)
            .where(held.operation_id == operation.id)
            .execution_options(synchronize_session=False)
        )


def discard_sealed_rows(
    connection: Any, table: Any, key_ids: Sequence[str] | None
) -> int:
    """`dotmac-app-key` `detach-copy` and `reset-lost`: the owner's own delete."""
    mapped = connection.get_execution_options().get("schema_translate_map", {})
    if not sa.inspect(connection).has_table(
        table.__tablename__, schema=mapped.get(SCHEMA, SCHEMA)
    ):
        return 0  # installed but not migrated here: there is nothing to delete
    statement = sa.delete(table)
    if key_ids is not None:
        if not key_ids:
            return 0
        statement = statement.where(
            sa.or_(*(table.sealed_value.like(f"{SEALED_PREFIX}{k}:%") for k in key_ids))
        )
    return int(connection.execute(statement).rowcount)


class _Store:
    """`dotmac-app-key rewrite`: move the rows onto the active key."""

    def rewrite(self, connection: Any, active_key_id: str) -> int:
        from dotmac_integration.provisioning import (
            ProvisionOperation,
            TenantProvisionOperation,
        )

        return _rewrite(
            connection,
            ProvisionStepSecret,
            ProvisionOperation,
            ConnectorConfigRevision,
            active_key_id,
        ) + _rewrite(
            connection,
            TenantProvisionStepSecret,
            TenantProvisionOperation,
            TenantConnectorConfigRevision,
            active_key_id,
        )

    def discard(self, connection: Any, key_ids: Sequence[str] | None) -> int:
        return sum(
            discard_sealed_rows(connection, table, key_ids)
            for table in (ProvisionStepSecret, TenantProvisionStepSecret)
        )


def _rewrite(
    connection: Any, table: Any, operations: Any, held: Any, active_key_id: str
) -> int:
    mapped = connection.get_execution_options().get("schema_translate_map", {})
    if not sa.inspect(connection).has_table(
        table.__tablename__, schema=mapped.get(SCHEMA, SCHEMA)
    ):
        return 0  # installed but not migrated here: there is nothing to move
    tenant_side = table is TenantProvisionStepSecret
    columns = [
        table.id,
        table.operation_id,
        table.step_key,
        table.name,
        table.sealed_value,
        operations.installation_id,
        held.network_targets_json,
    ]
    if tenant_side:
        columns.append(table.tenant_id)
    rows = connection.execute(
        sa.select(*columns)
        .join(operations, operations.id == table.operation_id)
        .outerjoin(held, held.id == table.config_revision_id)
        .where(table.sealed_value.not_like(f"{SEALED_PREFIX}{active_key_id}:%"))
    ).all()
    moved = 0
    for row in rows:
        context = _context(
            destination_of(row.network_targets_json),
            row.installation_id,
            row.operation_id,
            row.step_key,
            row.name,
            row.tenant_id if tenant_side else PLATFORM,
        )
        try:
            sealed = seal_secret(open_secret(row.sealed_value, context), context)
        except SealedValueError:
            # Left as it is: `retire` then refuses and counts it.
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
    TenantProvisionStepSecret,
    written_by=(
        "dotmac_integration.sealed_inputs:store_secrets",
        "dotmac_integration.sealed_inputs:erase_secrets",
        "dotmac_integration.sealed_inputs:_rewrite",
        "dotmac_integration.sealed_inputs:discard_sealed_rows",
    ),
    shown=False,
)
