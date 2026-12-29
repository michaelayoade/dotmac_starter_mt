"""The app's sealed store of connection secrets.

A connection's `secret_refs` maps the name a connector asks for to the name of a
value held here. Nothing else is a reference: no scheme, no path. The web process
can store a value and cannot read it back; the worker opens it.

Each value is bound to its connection, name and the connection's network
targets, so a copied row or a changed destination does not open.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.app_keys import register_sealed_store
from dotmac_kernel.settings_crypto import (
    SEALED_PREFIX,
    SealContext,
    SealedValueError,
    open_secret,
    seal_secret,
)

from dotmac_integration.models import (
    SCHEMA,
    ConnectorSecret,
    TenantConnectorSecret,
)
from dotmac_integration.planes import (
    PLATFORM,
    installations,
    owner,
    revisions,
    scope_of,
    secrets_of,
)
from dotmac_integration.sealed_inputs import (
    _SHORTEST,
    destination_of,
    discard_sealed_rows,
)
from dotmac_integration.secret_refs import (
    SecretValueError,
    is_stored_name,
    validate_secret_refs,
)
from dotmac_integration.spi import NetworkTarget, network_targets_to_json

__all__ = [
    "NOTHING_SEALED",
    "ConnectorSecret",
    "SealedSecrets",
    "SecretNotStored",
    "TenantConnectorSecret",
    "open_all",
    "put_connector_secret",
    "stored_names",
    "sealed_for",
]


class SecretNotStored(LookupError):
    """A listed name has no value here that opens. Carries names only."""


def _context(
    targets: object, installation_id: UUID, name: str, tenant_id: UUID = PLATFORM
) -> SealContext:
    hosts, port, mode = destination_of(targets)
    return SealContext(
        tenant_id,
        installation_id,
        json.dumps(["connector", name]),
        hosts,
        port,
        mode,
    )


def _revision(db: Any, installation_id: UUID, tenant_id: UUID) -> Any:
    installation = db.get(installations(tenant_id), installation_id)
    current = installation.current_config_revision_id if installation else None
    return db.get(revisions(tenant_id), current) if current else None


def put_connector_secret(
    db: Any,
    installation: Any,
    name: str,
    value: str,
    *,
    network_targets: Iterable[NetworkTarget] | None = None,
    actor: str | None = None,
) -> None:
    """Store or replace one value, then list its name in a configuration.

    The value is bound to the connection's network targets (`network_targets`,
    or the current revision's) and must be entered again when they change."""
    from dotmac_integration.operations import record_operation

    if not is_stored_name(name):
        raise SecretValueError("a secret name is not a plain name")
    if not isinstance(value, str) or len(value) < _SHORTEST:
        raise SecretValueError(
            f"secret {name!r} is not text of {_SHORTEST} characters or more"
        )
    tenant_id = scope_of(installation)
    secrets = secrets_of(tenant_id)
    if network_targets is None:
        revision = _revision(db, installation.id, tenant_id)
        targets = revision.network_targets_json if revision else None
    else:
        targets = network_targets_to_json(tuple(network_targets))
    row = db.execute(
        sa.select(secrets).where(
            secrets.installation_id == installation.id,
            secrets.name == name,
        )
    ).scalar_one_or_none()
    if row is None:
        row = secrets(installation_id=installation.id, name=name, **owner(tenant_id))
        db.add(row)
    row.network_targets_json = targets
    row.sealed_value = seal_secret(
        value, _context(targets, installation.id, name, tenant_id)
    )
    # A test result belongs to the keys it was made with. An entry is a new
    # one, so no settings of this connection, earlier ones included, are tested.
    written = revisions(tenant_id)
    for revision in db.execute(
        sa.select(written).where(written.installation_id == installation.id)
    ).scalars():
        revision.validation_status = "pending"
        revision.validation_errors = None
    db.flush()
    record_operation(
        db,
        action="connector_secret.set",
        entity_type="connector_installation",
        entity_id=str(installation.id),
        details={"name": name, "actor": actor},
        tenant_id=tenant_id,
    )


def stored_names(
    db: Any, installation_id: UUID, *, tenant_id: UUID = PLATFORM
) -> frozenset[str]:
    return frozenset(_sealed(db, installation_id, tenant_id))


def _sealed(db: Any, installation_id: UUID, tenant_id: UUID) -> dict[str, str]:
    secrets = secrets_of(tenant_id)
    rows = db.execute(
        sa.select(secrets.name, secrets.sealed_value).where(
            secrets.installation_id == installation_id
        )
    )
    return {row.name: row.sealed_value for row in rows}


def open_all(
    db: Any, installation_id: UUID, *, tenant_id: UUID = PLATFORM
) -> dict[str, str]:
    """Every value of one connection that opens here, by stored name. Worker."""
    revision = _revision(db, installation_id, tenant_id)
    targets = revision.network_targets_json if revision else None
    opened = {}
    for name, sealed in _sealed(db, installation_id, tenant_id).items():
        context = _context(targets, installation_id, name, tenant_id)
        try:
            opened[name] = open_secret(sealed, context)
        except SealedValueError:
            continue
    return opened


@dataclass(frozen=True, slots=True, repr=False)
class SealedSecrets:
    """One connection's sealed values, read with the prepare step and opened
    by the engine at the call. No application supplies a reader."""

    connection: str
    installation_id: UUID
    targets: object
    rows: Mapping[str, str]
    tenant_id: UUID = PLATFORM

    def open(self, secret_refs: Mapping[str, object]) -> dict[str, str]:
        """The value of every listed name, under the name the connector asks for.

        :raises SecretValueError: a listed reference is not a plain name.
        :raises SecretNotStored: a name has no value that opens in this process.
        """
        try:
            validate_secret_refs(secret_refs)
        except SecretValueError as exc:  # logical names only
            raise SecretValueError(f"connection {self.connection!r}: {exc}") from None
        found: dict[str, str] = {}
        for asked, name in secret_refs.items():
            if name not in self.rows:
                found.clear()  # an error report records local variables
                raise SecretNotStored(
                    f"connection {self.connection!r}: no stored secret {name!r}"
                )
            try:
                found[asked] = open_secret(
                    self.rows[str(name)],
                    _context(
                        self.targets,
                        self.installation_id,
                        str(name),
                        self.tenant_id,
                    ),
                )
            except SealedValueError:
                found.clear()
                raise SecretNotStored(
                    f"connection {self.connection!r}: stored secret {name!r} does "
                    "not open here: enter it again"
                ) from None
        return found


#: A connection that lists nothing.
NOTHING_SEALED: Final = SealedSecrets("", UUID(int=0), None, {})


def fingerprint(db: Any, installation_id: UUID, *, tenant_id: UUID) -> str:
    """Changes whenever a stored value is entered, replaced or removed."""
    rows = sorted(_sealed(db, installation_id, tenant_id).items())
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()


def sealed_for(db: Any, installation: Any, revision: Any) -> SealedSecrets:
    """What the prepare step carries to the call."""
    tenant_id = scope_of(installation)
    if revision is None or not revision.secret_refs:
        return SealedSecrets(installation.name, installation.id, None, {}, tenant_id)
    return SealedSecrets(
        installation.name,
        installation.id,
        revision.network_targets_json,
        _sealed(db, installation.id, tenant_id),
        tenant_id,
    )


class _Store:
    """`dotmac-app-key rewrite`: move the rows onto the active key."""

    def rewrite(self, connection: Any, active_key_id: str) -> int:
        return sum(
            _rewrite(connection, table, active_key_id)
            for table in (ConnectorSecret, TenantConnectorSecret)
        )

    def discard(self, connection: Any, key_ids: Sequence[str] | None) -> int:
        return sum(
            discard_sealed_rows(connection, table, key_ids)
            for table in (ConnectorSecret, TenantConnectorSecret)
        )


def _rewrite(connection: Any, table: Any, active_key_id: str) -> int:
    mapped = connection.get_execution_options().get("schema_translate_map", {})
    if not sa.inspect(connection).has_table(
        table.__tablename__, schema=mapped.get(SCHEMA, SCHEMA)
    ):
        return 0  # installed but not migrated here: there is nothing to move
    columns = [
        table.id,
        table.installation_id,
        table.name,
        table.sealed_value,
        table.network_targets_json,
    ]
    if table is TenantConnectorSecret:
        columns.append(table.tenant_id)
    rows = connection.execute(
        sa.select(*columns).where(
            table.sealed_value.not_like(f"{SEALED_PREFIX}{active_key_id}:%")
        )
    ).all()
    moved = 0
    for row in rows:
        context = _context(
            row.network_targets_json,
            row.installation_id,
            row.name,
            row.tenant_id if table is TenantConnectorSecret else PLATFORM,
        )
        try:
            sealed = seal_secret(open_secret(row.sealed_value, context), context)
        except SealedValueError:
            continue  # left as it is: `retire` then refuses and counts it
        moved += connection.execute(
            sa.update(table)
            .where(table.id == row.id, table.sealed_value == row.sealed_value)
            .values(sealed_value=sealed)
        ).rowcount
    return moved


register_sealed_store(_Store())
