"""The control-plane tables, bound to `mod_intg` (ADR-0006 D1, ADR-0023).

## Two planes

Connections exist twice. The ``tenant_`` tables hold an organisation's own,
under row security; the tables without the prefix hold the platform's. The two
share their columns and the functions that move them (``planes``), and never a
row. The rest of the module is platform-plane only so far.

A platform table has no ``tenant_id`` and no RLS, is granted to the platform
roles and REVOKEd from ``app_user``. These rows are control-plane facts about
the fleet's integrations, and none belongs to a tenant of a product.

The source agrees. Not one of `dotmac_sub`'s seven integration tables carries a
`tenant_id`: Sub runs one operator tenant and built this control-plane-scoped
from the start. An organisation's own connections came later, for applications
that run the module in their own database.

## Binding multiplicity: enabled is not selected

`(installation_id, capability_id)` is unique — an installation binds a
capability once. **`capability_id` alone is deliberately NOT unique**: many
installations may implement one capability, which is what ADR-0024 § 7's
"each `(installation, capability)`" actually says.

Choosing between them is a DISPATCH concern, not a schema one. See
`dotmac_integration.selection`: exactly one enabled binding is resolved per
dispatch, and absent, stale or ambiguous routing fails closed.

`scope_json` appears on the binding for parity with the source, where its only
consumer displays configured domains. It is **not** in any uniqueness
constraint and must not be: JSON equality cannot detect overlapping scopes, so
a constraint over it would claim a guarantee it cannot make. Scoped routing, if
it ever gains a real consumer, needs a typed route contract with canonical keys
and overlap rules.

## Configuration revisions are immutable

A revision is inserted, never updated. `config_digest` is what makes that
checkable rather than asserted, and `current_config_revision_id` on the
installation is the only mutable pointer — so "what was this connector
configured with on the 3rd?" is answerable, which is the question an incident
asks.

`secret_refs` holds REFERENCES only. See `dotmac_integration.secret_refs` for the
refusal that keeps it that way.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_kernel import table_words
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.record_secrets import Secret, SecretValue
from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column

#: The module's immutable namespace, from the ledger allocation.
SCHEMA = module_schema("intg")

_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")

#: An installation's lifecycle. `quarantined` is distinct from `disabled`: an
#: operator disabled the first, the platform stopped trusting the second.
INSTALLATION_STATES: tuple[str, ...] = (
    "draft",
    "validating",
    "enabled",
    "disabled",
    "quarantined",
    "retired",
)
BINDING_STATES: tuple[str, ...] = ("disabled", "enabled")


class _InstallationColumns(TimestampMixin):
    id: Mapped[UUID] = uuid_pk()
    #: Matches a discovered `ConnectorManifest.connector_key`. Not an FK —
    #: connectors are independently released distributions, not rows.
    connector_key: Mapped[str] = mapped_column(String(120), nullable=False)
    connector_version: Mapped[str] = mapped_column(String(32), nullable=False)
    #: The SPI range the installed distribution declared, STORED rather than
    #: only compared. This is what lets a later module upgrade refuse a
    #: previously activated binding — the case that actually bites, where the
    #: plugin did not change but the host did.
    spi_range: Mapped[str] = mapped_column(String(64), nullable=False)
    manifest_digest: Mapped[str] = mapped_column(String(64), nullable=False)

    name: Mapped[str] = mapped_column(String(160), nullable=False)
    environment: Mapped[str] = mapped_column(
        String(24), nullable=False, server_default="production"
    )
    state: Mapped[str] = mapped_column(
        String(24), nullable=False, server_default="draft"
    )
    state_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    validated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    enabled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    retired_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: Actor identifiers, deliberately not FKs: this module is composed by a
    #: control-plane assembly whose identity model it must not presume.
    created_by: Mapped[str | None] = mapped_column(String(160), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(160), nullable=True)


class ConnectorInstallation(Base, _InstallationColumns):
    """One configured instance of an installed connector distribution."""

    __tablename__ = "connector_installations"
    __table_args__ = (
        UniqueConstraint(
            "connector_key", "name", name="uq_connector_installations_key_name"
        ),
        CheckConstraint(
            "state IN ('draft', 'validating', 'enabled', 'disabled', "
            "'quarantined', 'retired')",
            name="ck_connector_installations_state",
        ),
        CheckConstraint(
            "environment IN ('production', 'sandbox', 'test')",
            name="ck_connector_installations_environment",
        ),
        Index("ix_connector_installations_key_state", "connector_key", "state"),
        schema_table_args(SCHEMA),
    )

    #: The only mutable pointer into the immutable revision history. A REAL
    #: foreign key, `use_alter` because the two tables reference each other:
    #: without it a deleted revision leaves an installation pointing at nothing
    #: and "what is this connector configured with?" has no answer.
    current_config_revision_id: Mapped[UUID | None] = mapped_column(
        Uuid(),
        ForeignKey(
            f"{SCHEMA}.connector_config_revisions.id",
            name="fk_connector_installations_current_revision",
            use_alter=True,
        ),
        nullable=True,
    )


class _RevisionColumns:
    id: Mapped[UUID] = uuid_pk()
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    schema_version: Mapped[str] = mapped_column(String(32), nullable=False)

    config_json: Mapped[dict[str, object]] = mapped_column(_JSON, nullable=False)
    #: Installation-scoped fleet targets (SPI 1.7, ig_0017), in the canonical
    #: `spi.network_targets_to_json` form and covered by `config_digest` when
    #: declared. NULL means the revision predates the declaration; an empty
    #: list is an explicit deny-all. Validated against the pinned manifest's
    #: fleet ceiling before the revision is written (`lifecycle`).
    network_targets_json: Mapped[list[object] | None] = mapped_column(
        _JSON, nullable=True
    )
    #: Secret REFERENCES only — never values. `dotmac_integration.secret_refs`
    #: refuses anything that looks like material rather than a pointer.
    secret_refs: Mapped[dict[str, object]] = mapped_column(_JSON, nullable=False)
    #: Over config + refs. Immutability is checkable rather than asserted.
    config_digest: Mapped[str] = mapped_column(String(64), nullable=False)

    validation_status: Mapped[str] = mapped_column(
        String(24), nullable=False, server_default="pending"
    )
    validation_errors: Mapped[list[object] | None] = mapped_column(_JSON, nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(160), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


@audited(record=False, private=("secret_refs",))
class ConnectorConfigRevision(Base, _RevisionColumns):
    """An immutable configuration revision. Inserted, never updated."""

    __tablename__ = "connector_config_revisions"
    __table_args__ = (
        UniqueConstraint(
            "installation_id", "revision", name="uq_connector_config_revisions_number"
        ),
        # Restored from the source. Re-submitting an IDENTICAL configuration
        # must not mint a new revision — otherwise every reconcile inflates the
        # history and "when did this last change?" stops being answerable.
        UniqueConstraint(
            "installation_id",
            "config_digest",
            name="uq_connector_config_revisions_digest",
        ),
        CheckConstraint(
            "validation_status IN ('pending', 'valid', 'invalid')",
            name="ck_connector_config_revisions_validation",
        ),
        CheckConstraint("revision >= 1", name="ck_connector_config_revisions_revision"),
        Index(
            "ix_connector_config_revisions_installation",
            "installation_id",
            "revision",
        ),
        schema_table_args(SCHEMA),
    )

    installation_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(f"{SCHEMA}.connector_installations.id", ondelete="CASCADE"),
        nullable=False,
    )


class _BindingColumns(TimestampMixin):
    id: Mapped[UUID] = uuid_pk()
    #: A capability CONTRACT id, e.g. `ticket.observation.v1`. Must be declared
    #: by the installation's connector manifest — see `activation`.
    capability_id: Mapped[str] = mapped_column(String(160), nullable=False)
    #: The ONE stable identifier an ingress URL addresses, and NULL until
    #: minted. The IDENTITY is the binding — installation, connector,
    #: capability, pinned manifest, active config revision and secret
    #: references are all derived from it — while the KEY is the rotatable
    #: bearer credential that addresses it.
    #:
    #: Three properties the primary key cannot offer:
    #:
    #: * **minted** — an endpoint is a deliberate act. With the PK as the
    #:   address every binding in the fleet, delivery-only ones included, would
    #:   carry a live URL a stranger could drive the SPI through.
    #: * **rotatable** — the PK is FK-referenced `ON DELETE CASCADE` from three
    #:   tables and copied onto receipt rows, so changing it after a leak means
    #:   rewriting the inbox history. Rotating this column keeps every receipt,
    #:   because receipts are keyed on the BINDING.
    #: * **undisclosed** — the PK is already interpolated into operator-facing
    #:   error text (`selection`, `dispatch`) and destined for an admin UI.
    #:
    #: Never a `(connector_key, capability_id)` pair: several installations may
    #: serve one such pair (a production and a test provider account, or two
    #: operators'), so the pair names a SET rather than an endpoint.
    ingress_endpoint_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    state: Mapped[str] = mapped_column(
        String(24), nullable=False, server_default="disabled"
    )

    #: Parity with the source, where its only consumer DISPLAYS configured
    #: domains. Never in a uniqueness constraint and never read by routing.
    scope_json: Mapped[dict[str, object] | None] = mapped_column(_JSON, nullable=True)
    #: Selection policy. `{"default": true}` marks the binding chosen when a
    #: dispatch does not name one and several are enabled.
    policy_json: Mapped[dict[str, object] | None] = mapped_column(_JSON, nullable=True)

    enabled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_by: Mapped[str | None] = mapped_column(String(160), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(160), nullable=True)


class CapabilityBinding(Base, _BindingColumns):
    """This installation implements this capability.

    ENABLED, not SELECTED. Being enabled means capable and permitted; it does
    not mean chosen. Many installations may be enabled for one capability, and
    picking one is `dotmac_integration.selection`'s job.
    """

    __tablename__ = "capability_bindings"
    __table_args__ = (
        # The ADR-0024 § 7 tuple: an installation binds a capability ONCE.
        UniqueConstraint(
            "installation_id",
            "capability_id",
            name="uq_capability_bindings_installation_capability",
        ),
        CheckConstraint(
            "state IN ('disabled', 'enabled')", name="ck_capability_bindings_state"
        ),
        # Supports the selection query; deliberately NOT unique — see the module
        # docstring.
        Index("ix_capability_bindings_capability_state", "capability_id", "state"),
        # A unique INDEX rather than a UniqueConstraint: Postgres treats NULLs
        # as distinct in a unique index, so every UNMINTED binding coexists
        # while a minted key can never be claimed by two bindings.
        Index(
            "uq_capability_bindings_ingress_endpoint",
            "ingress_endpoint_key",
            unique=True,
        ),
        schema_table_args(SCHEMA),
    )

    installation_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(f"{SCHEMA}.connector_installations.id", ondelete="CASCADE"),
        nullable=False,
    )


def _organisation() -> Mapped[UUID]:
    return mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )


def _own(table: str, column: str, target: str, name: str) -> ForeignKeyConstraint:
    """A key that cannot reach into another organisation's rows."""
    return ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{SCHEMA}.{target}.tenant_id", f"{SCHEMA}.{target}.id"],
        name=f"fk_{table}_{name}",
        ondelete="CASCADE",
    )


class TenantConnectorInstallation(Base, _InstallationColumns):
    """``ConnectorInstallation`` of one organisation."""

    __tablename__ = "tenant_connector_installations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tenant_installations_id"),
        UniqueConstraint(
            "tenant_id",
            "connector_key",
            "name",
            name="uq_tenant_installations_key_name",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "current_config_revision_id"],
            [
                f"{SCHEMA}.tenant_connector_config_revisions.tenant_id",
                f"{SCHEMA}.tenant_connector_config_revisions.id",
            ],
            name="fk_tenant_installations_current_revision",
            use_alter=True,
        ),
        CheckConstraint(
            "state IN ('draft', 'validating', 'enabled', 'disabled', "
            "'quarantined', 'retired')",
            name="ck_tenant_installations_state",
        ),
        CheckConstraint(
            "environment IN ('production', 'sandbox', 'test')",
            name="ck_tenant_installations_environment",
        ),
        Index(
            "ix_tenant_installations_key_state", "tenant_id", "connector_key", "state"
        ),
        schema_table_args(SCHEMA),
    )

    tenant_id: Mapped[UUID] = _organisation()
    current_config_revision_id: Mapped[UUID | None] = mapped_column(
        Uuid(), nullable=True
    )


@audited(record=False, private=("secret_refs",))
class TenantConnectorConfigRevision(Base, _RevisionColumns):
    """``ConnectorConfigRevision`` of one organisation's connection."""

    __tablename__ = "tenant_connector_config_revisions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tenant_revisions_id"),
        UniqueConstraint(
            "tenant_id",
            "installation_id",
            "revision",
            name="uq_tenant_revisions_number",
        ),
        UniqueConstraint(
            "tenant_id",
            "installation_id",
            "config_digest",
            name="uq_tenant_revisions_digest",
        ),
        _own(
            "tenant_revisions",
            "installation_id",
            "tenant_connector_installations",
            "installation",
        ),
        CheckConstraint(
            "validation_status IN ('pending', 'valid', 'invalid')",
            name="ck_tenant_revisions_validation",
        ),
        CheckConstraint("revision >= 1", name="ck_tenant_revisions_revision"),
        schema_table_args(SCHEMA),
    )

    tenant_id: Mapped[UUID] = _organisation()
    installation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)


class TenantCapabilityBinding(Base, _BindingColumns):
    """``CapabilityBinding`` of one organisation's connection."""

    __tablename__ = "tenant_capability_bindings"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tenant_bindings_id"),
        UniqueConstraint(
            "tenant_id",
            "installation_id",
            "capability_id",
            name="uq_tenant_bindings_installation_capability",
        ),
        _own(
            "tenant_bindings",
            "installation_id",
            "tenant_connector_installations",
            "installation",
        ),
        CheckConstraint(
            "state IN ('disabled', 'enabled')", name="ck_tenant_bindings_state"
        ),
        Index(
            "ix_tenant_bindings_capability_state", "tenant_id", "capability_id", "state"
        ),
        # A callback address names the organisation and then the key.
        Index(
            "uq_tenant_bindings_ingress_endpoint",
            "tenant_id",
            "ingress_endpoint_key",
            unique=True,
        ),
        schema_table_args(SCHEMA),
    )

    tenant_id: Mapped[UUID] = _organisation()
    installation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)


class CapabilityDestinationRevision(Base):
    """WHERE a capability's traffic lands. Appended, never updated.

    Split out of the connector's `config_json` deliberately. A destination is a
    ROUTING authority — it decides which application receives a stream — while a
    config revision holds endpoints, tuning and secret references. Keeping the
    two in one blob gave them one lifecycle and one set of writers, so an
    operator editing a timeout touched the same immutable object that decides
    where a customer's messages go, and "when did this route change?" could only
    be answered by diffing JSON across revisions.

    Append-only, like `connector_config_revisions` and for the same reason: the
    CURRENT destination is the highest `revision` for the binding, and every
    prior answer stays readable. An incident asking "what was this routed to on
    the 3rd?" reads a row rather than reconstructing a blob.

    The owner check is applied at BOTH ends — `establish_destination` refuses to
    write a row naming an application that did not declare the capability, and
    `resolve_destination` re-checks on read. The write-side check is the useful
    one for operators (the mistake is refused where it is made); the read-side
    check is the load-bearing one, because a row can also arrive by a route that
    never ran the writer.
    """

    __tablename__ = "capability_destination_revisions"
    __table_args__ = (
        UniqueConstraint(
            "capability_binding_id",
            "revision",
            name="uq_capability_destination_revisions_number",
        ),
        CheckConstraint(
            "revision >= 1", name="ck_capability_destination_revisions_revision"
        ),
        Index(
            "ix_capability_destination_revisions_current",
            "capability_binding_id",
            "revision",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    capability_binding_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(f"{SCHEMA}.capability_bindings.id", ondelete="CASCADE"),
        nullable=False,
    )
    revision: Mapped[int] = mapped_column(Integer, nullable=False)

    #: The destination application. Checked against the capability's DECLARED
    #: owner; never taken from a payload.
    application: Mapped[str] = mapped_column(String(160), nullable=False)
    #: The destination's OWN vocabulary for the stream, carried opaquely. Two
    #: columns rather than a JSON blob so the shape is a schema statement and a
    #: malformed scope is a write failure, not a resolution-time surprise.
    scope_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    scope_ref: Mapped[str] = mapped_column(String(320), nullable=False)
    #: The contract version in force when the route was established.
    contract_version: Mapped[int] = mapped_column(Integer, nullable=False)

    # Product-owned port descriptor snapshot (ig_0009). All nullable for
    # pre-descriptor history, but the migration constrains the group to be
    # entirely absent or entirely present. The existing destination columns
    # remain the queryable routing facts; these fields prove where they came
    # from and how the product said to reach its two typed ports.
    descriptor_schema_version: Mapped[str | None] = mapped_column(
        String(80), nullable=True
    )
    descriptor_owner_module: Mapped[str | None] = mapped_column(
        String(160), nullable=True
    )
    descriptor_capability_summary: Mapped[str | None] = mapped_column(
        String(500), nullable=True
    )
    product_binding_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    delivery_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    mirror_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    product_activation_state: Mapped[str | None] = mapped_column(
        String(32), nullable=True
    )
    descriptor_source_revision: Mapped[str | None] = mapped_column(
        String(64), nullable=True
    )
    descriptor_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: The product wire the assembly must render after a receipt is claimed.
    #: Descriptor protocol versions are deliberately independent of this value:
    #: v3 can carry both the messaging envelope and generic observation wire.
    product_wire_schema_version: Mapped[str | None] = mapped_column(
        String(100), nullable=True
    )
    #: The exact product-owned capability payload declaration carried by
    #: descriptor v3. JSON rather than columns because JSON Schema is itself a
    #: versioned document; the owning product and CapabilityContract validate
    #: its meaning before this immutable snapshot is written.
    descriptor_contract_json: Mapped[dict[str, object] | None] = mapped_column(
        _JSON, nullable=True
    )

    established_by: Mapped[str | None] = mapped_column(String(160), nullable=True)
    #: Why the route changed. Free text, operator-supplied, never parsed.
    reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


class _SecretColumns:
    id: Mapped[UUID] = uuid_pk()
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    #: The targets the value is bound to.
    network_targets_json: Mapped[object] = mapped_column(sa.JSON(), nullable=True)
    sealed_value: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


class ConnectorSecret(Base, _SecretColumns):
    """One sealed value of one connection of the platform."""

    __tablename__ = "connector_secrets"
    __table_args__ = (
        UniqueConstraint("installation_id", "name", name="uq_connector_secrets_name"),
        schema_table_args(SCHEMA),
    )

    installation_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(f"{SCHEMA}.connector_installations.id", ondelete="CASCADE"),
        nullable=False,
    )


class TenantConnectorSecret(Base, _SecretColumns):
    """One sealed value of one organisation's connection."""

    __tablename__ = "tenant_connector_secrets"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "installation_id",
            "name",
            name="uq_tenant_connector_secrets_name",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "installation_id"],
            [
                f"{SCHEMA}.tenant_connector_installations.tenant_id",
                f"{SCHEMA}.tenant_connector_installations.id",
            ],
            name="fk_tenant_connector_secrets_installation",
            ondelete="CASCADE",
        ),
        schema_table_args(SCHEMA),
    )

    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    installation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)


class TenantBroughtContent(Base):
    """One sealed export a connection brought in for one module."""

    __tablename__ = "tenant_brought_content"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tenant_brought_content_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    #: The module that asked; only it is handed the content.
    owner: Mapped[str] = mapped_column(String(64), nullable=False)
    installation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    capability_id: Mapped[str] = mapped_column(String(160), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size: Mapped[int] = mapped_column(Integer(), nullable=False)
    brought_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    content_secret_sealed: Mapped[SecretValue | None] = mapped_column(Secret())


class TenantOutsideFault(Base):
    """One thing that keeps going wrong outside, on one connection. Counted,
    not listed one by one; nothing of what was sent or received is kept."""

    __tablename__ = "tenant_outside_faults"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tenant_outside_faults_id"),
        UniqueConstraint(
            "tenant_id",
            "installation_id",
            "kind",
            "capability_id",
            "code",
            name="uq_tenant_outside_faults_one",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    installation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    connection: Mapped[str] = mapped_column(String(200), nullable=False)
    #: "action", "call" or "read".
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    capability_id: Mapped[str] = mapped_column(String(160), nullable=False)
    code: Mapped[str] = mapped_column(String(120), nullable=False)
    reason: Mapped[str] = mapped_column(String(200), nullable=False)
    times: Mapped[int] = mapped_column(Integer(), nullable=False)
    #: How often since ``recent_since``; what a sudden rise is told from.
    recent: Mapped[int] = mapped_column(Integer(), nullable=False)
    recent_since: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    first_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: Size of the last rejected call, in bytes.
    size: Mapped[int | None] = mapped_column(Integer())
    #: The send or list that may safely be tried again; None: none may.
    retry_id: Mapped[UUID | None] = mapped_column(Uuid())


class TenantAppliedRecord(Base):
    """The newest version applied of one record another application publishes;
    see ``feed_versions``."""

    __tablename__ = "tenant_applied_records"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tenant_applied_records_id"),
        UniqueConstraint(
            "tenant_id",
            "installation_id",
            "resource",
            "record_id",
            name="uq_tenant_applied_records_one",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    installation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    #: The application the connection names; versions are compared across its
    #: connections.
    source_application: Mapped[str] = mapped_column(
        String(120), nullable=False, default="", server_default=""
    )
    resource: Mapped[str] = mapped_column(String(100), nullable=False)
    record_id: Mapped[str] = mapped_column(String(100), nullable=False)
    #: The publisher's restore mark the version was counted under.
    mark: Mapped[str] = mapped_column(String(128), nullable=False)
    version: Mapped[int] = mapped_column(sa.BigInteger(), nullable=False)
    #: When the applied record arrived here.
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class TenantSourceMark(Base):
    """The restore mark of one application that sends change lists here; see
    ``source_marks``."""

    __tablename__ = "tenant_source_marks"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tenant_source_marks_id"),
        UniqueConstraint("tenant_id", "application", name="uq_tenant_source_marks_one"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    application: Mapped[str] = mapped_column(String(120), nullable=False)
    #: The mark records are taken under. Empty: the publisher has none. NULL: a
    #: person confirmed a restore, and the next record brings it.
    mark: Mapped[str | None] = mapped_column(String(128))
    #: The mark left at the last confirmation: the only one that is older while
    #: the new one is not yet known.
    left_mark: Mapped[str | None] = mapped_column(String(128))
    #: Records received before this under another mark are older.
    mark_since: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    #: Set while everything from this application waits for a person.
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    seen_mark: Mapped[str] = mapped_column(
        String(128), nullable=False, default="", server_default=""
    )
    seen_connection: Mapped[UUID | None] = mapped_column(Uuid())
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confirmed_by: Mapped[UUID | None] = mapped_column(Uuid())
    #: When and by whom what was restored was compared and said ready (D-2057).
    #: Older than ``confirmed_at``: not for this restore.
    compared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    compared_by: Mapped[UUID | None] = mapped_column(Uuid())


class TenantRecordSubscription(Base):
    """Which outside address is told about which records; see
    ``record_telling``."""

    __tablename__ = "tenant_record_subscriptions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tenant_record_subscriptions_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    connection_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    connection_name: Mapped[str] = mapped_column(String(200), nullable=False)
    record_kind: Mapped[str] = mapped_column(String(120), nullable=False)
    on_event: Mapped[str] = mapped_column(String(16), nullable=False)
    to_state: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    sent_fields: Mapped[str] = mapped_column(String(120), nullable=False)
    #: only for "on a schedule": how often, and how far the last run came
    every_hours: Mapped[int | None] = mapped_column(Integer())
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: the connection's address was changed: nothing is told until confirmed
    address_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    new_address: Mapped[str | None] = mapped_column(String(300))
    #: how many happenings were not told while the address waited
    not_told: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=sa.text("0")
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confirmed_by_name: Mapped[str | None] = mapped_column(String(200))
    #: the latest change told on the schedule
    last_change_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    failures: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class TenantRecordSend(Base):
    """One event noted for one subscription. No value of the record is kept."""

    __tablename__ = "tenant_record_sends"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tenant_record_sends_id"),
        _own(
            "tenant_record_sends",
            "subscription_id",
            "tenant_record_subscriptions",
            "subscription",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    subscription_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    record_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    happened: Mapped[str] = mapped_column(String(200), nullable=False)
    #: a scheduled one: the record's change that was noted
    changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    #: waiting, sent, delivered, failed or dropped.
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    delivery_id: Mapped[UUID | None] = mapped_column(Uuid())


#: An organisation's tables, each under forced row security.
TENANT_TABLES: tuple[str, ...] = (
    "tenant_connector_installations",
    "tenant_connector_config_revisions",
    "tenant_capability_bindings",
    "tenant_connector_secrets",
    "tenant_brought_content",
    "tenant_outside_faults",
    "tenant_applied_records",
    "tenant_source_marks",
    "tenant_record_subscriptions",
    "tenant_record_sends",
    "tenant_inbox_receipts",
    "tenant_delivery_attempts",
    "tenant_polling_checkpoints",
)
PLATFORM_TABLES: tuple[str, ...] = (
    "connector_installations",
    "connector_config_revisions",
    "capability_bindings",
    "capability_destination_revisions",
    "event_subscriptions",
    "inbox_receipts",
    "delivery_attempts",
    "polling_checkpoints",
)


__all__ = [
    "BINDING_STATES",
    "INSTALLATION_STATES",
    "PLATFORM_TABLES",
    "TenantConnectorInstallation",
    "TenantConnectorConfigRevision",
    "TenantCapabilityBinding",
    "TenantConnectorSecret",
    "TenantDeliveryAttempt",
    "TenantInboxReceipt",
    "TenantPollingCheckpoint",
    "SCHEMA",
    "TENANT_TABLES",
    "CapabilityBinding",
    "ConnectorSecret",
    "CapabilityDestinationRevision",
    "ConnectorConfigRevision",
    "ConnectorInstallation",
    "DeliveryAttempt",
    "EventSubscription",
    "InboxReceipt",
    "PollingCheckpoint",
]


class EventSubscription(Base, TimestampMixin):
    """Which event types a binding wants delivered.

    The seventh table, and the one the first port dropped. Without it the outbox
    has no declaration of WHAT to deliver: every enqueue would be an implicit
    subscription decided by whatever called it, and turning a noisy event type
    off would mean changing code rather than configuration.

    `(capability_binding_id, event_type)` is unique — a binding subscribes to an
    event type once. `filter_json` narrows within a type; `payload_policy_json`
    says how much of the payload may cross the boundary, which is where a
    product limits what an external system is told.
    """

    __tablename__ = "event_subscriptions"
    __table_args__ = (
        UniqueConstraint(
            "capability_binding_id",
            "event_type",
            name="uq_event_subscriptions_binding_event",
        ),
        CheckConstraint(
            "state IN ('disabled', 'enabled')", name="ck_event_subscriptions_state"
        ),
        Index("ix_event_subscriptions_event_state", "event_type", "state"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    capability_binding_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(f"{SCHEMA}.capability_bindings.id", ondelete="CASCADE"),
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(String(160), nullable=False)
    state: Mapped[str] = mapped_column(
        String(24), nullable=False, server_default="disabled"
    )
    #: Narrows within an event type. Structural filtering only — a filter that
    #: encoded a business rule would put product policy in the control plane.
    filter_json: Mapped[dict[str, object] | None] = mapped_column(_JSON, nullable=True)
    #: How much of the payload may leave. This is where a product limits what an
    #: external system is told about its domain.
    payload_policy_json: Mapped[dict[str, object] | None] = mapped_column(
        _JSON, nullable=True
    )

    created_by: Mapped[str | None] = mapped_column(String(160), nullable=True)
    updated_by: Mapped[str | None] = mapped_column(String(160), nullable=True)


# ── Execution machinery (slice 2) ───────────────────────────────────────────


class _ReceiptColumns:
    id: Mapped[UUID] = uuid_pk()
    provider_event_id: Mapped[str] = mapped_column(String(240), nullable=False)
    event_type: Mapped[str] = mapped_column(String(160), nullable=False)
    payload_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[dict[str, object] | None] = mapped_column(_JSON, nullable=True)
    headers_json: Mapped[dict[str, object] | None] = mapped_column(_JSON, nullable=True)
    #: Original engine context, never copied from payload or today's binding.
    #: Null tuple is legacy/unknown, not an invitation to backfill.
    verification_connector_key: Mapped[str | None] = mapped_column(
        String(120), nullable=True
    )
    verification_manifest_digest: Mapped[str | None] = mapped_column(
        String(64), nullable=True
    )
    verification_config_revision_id: Mapped[UUID | None] = mapped_column(
        Uuid(), nullable=True
    )
    verification_config_digest: Mapped[str | None] = mapped_column(
        String(64), nullable=True
    )
    verification_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)

    state: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="verified"
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    #: What the receipt CAUSED, recorded so a replay can be compared against it
    #: rather than guessed at.
    consequence_json: Mapped[dict[str, object] | None] = mapped_column(
        _JSON, nullable=True
    )
    #: A CONNECTOR's vocabulary. Stored, never branched on — see `retry`.
    error_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    # ── Receipt-to-product delivery (ig_0005) ──────────────────────────────
    # A delivery is a STATE OF THE RECEIPT, not a row in a second table. The
    # specific failure ADR-0014 records is a parallel ledger: "did this land?"
    # answered in two places with no tiebreak. Every column below is nullable
    # because a receipt exists, and is meaningful, before anything has tried to
    # deliver it.
    #
    #: The claim's time bound. A lease, not a boolean flag: a worker that dies
    #: mid-call releases the receipt by the clock rather than by cleanup that
    #: may never run.
    leased_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: When this receipt is next DUE. Honours the retry curve `retry` computes,
    #: so a backed-off receipt is passed over by the claim predicate itself
    #: rather than claimed and immediately abandoned.
    next_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: Over the request this engine built. Replay vs conflict: the same
    #: identity carrying a DIFFERENT request is a conflict, and this is what
    #: makes that detectable rather than assumed.
    #: Null is unknown legacy history, never evidence of an unstarted dispatch.
    delivery_snapshot_json: Mapped[dict[str, object] | None] = mapped_column(
        _JSON, nullable=True
    )
    delivery_fingerprint: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: The key the PRODUCT deduplicates on, recorded so a reconciler can ask the
    #: product about the same delivery this engine attempted. Without it,
    #: reconciliation has to reconstruct the key and hope it matches.
    delivery_idempotency_key: Mapped[str | None] = mapped_column(
        String(240), nullable=True
    )
    correlation_id: Mapped[str | None] = mapped_column(String(120), nullable=True)

    #: The product's TYPED answer, not a transport status. Stored as the
    #: declared vocabulary rather than an enum column (ADR-0008).
    product_acceptance: Mapped[str | None] = mapped_column(String(32), nullable=True)
    #: The product's own identifier for what it created. Reconciliation
    #: evidence: it is how "the product says it has this" is checkable.
    product_ref: Mapped[str | None] = mapped_column(String(240), nullable=True)

    #: Where this was actually delivered, as PROVENANCE — deliberately a copy,
    #: not a join. The live route can change afterwards, and an incident asking
    #: "where did this one go?" must get the answer for THIS delivery rather
    #: than for whatever the route says today.
    destination_application: Mapped[str | None] = mapped_column(
        String(160), nullable=True
    )
    destination_contract_version: Mapped[int | None] = mapped_column(
        Integer, nullable=True
    )
    destination_revision_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)

    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class InboxReceipt(Base, _ReceiptColumns):
    """A verified inbound provider event, recorded once.

    `(capability_binding_id, provider_event_id)` is the DEDUPLICATION key — the
    BINDING, not the installation, matching both the constraint below and
    `receive_verified`'s query. It is a database constraint rather than a
    service check because two webhook workers racing the same redelivery is the
    normal case, not the edge case.

    `payload_digest` makes the stronger statement: the same event id arriving
    with DIFFERENT content is a provider identity collision, and the service
    raises rather than silently treating it as a duplicate. Deduping it would
    discard real content on the assumption the provider is well-behaved.
    """

    __tablename__ = "inbox_receipts"
    __table_args__ = (
        # BINDING-scoped, as in the source. The binding is what determines
        # which capability handles an event, so two bindings legitimately
        # observing one upstream event are two receipts with two consequences —
        # deduplicating them at the installation would silently drop one.
        UniqueConstraint(
            "capability_binding_id",
            "provider_event_id",
            name="uq_inbox_receipts_binding_event",
        ),
        CheckConstraint(
            "state IN ('verified', 'processing', 'processed', 'retryable', "
            "'reconciliation_required', 'dead_letter')",
            name="ck_inbox_receipts_state",
        ),
        CheckConstraint(
            "(verification_connector_key IS NULL "
            "AND verification_manifest_digest IS NULL "
            "AND verification_config_revision_id IS NULL "
            "AND verification_config_digest IS NULL "
            "AND verification_mode IS NULL) OR "
            "(verification_connector_key IS NOT NULL "
            "AND length(trim(verification_connector_key)) > 0 "
            "AND verification_connector_key = trim(verification_connector_key) "
            "AND verification_manifest_digest IS NOT NULL "
            "AND length(verification_manifest_digest) = 64 "
            "AND verification_mode IS NOT NULL "
            "AND verification_mode IN ('ingress', 'poll') "
            "AND ((verification_config_revision_id IS NULL "
            "AND verification_config_digest IS NULL) OR "
            "(verification_config_revision_id IS NOT NULL "
            "AND verification_config_digest IS NOT NULL "
            "AND length(verification_config_digest) = 64)))",
            name="ck_inbox_receipts_verification_origin",
        ),
        CheckConstraint(
            "verification_manifest_digest IS NULL "
            "OR verification_manifest_digest ~ '^[0-9a-f]{64}$'",
            name="ck_inbox_receipts_origin_digest",
        ).ddl_if(dialect="postgresql"),
        CheckConstraint(
            "verification_config_digest IS NULL "
            "OR verification_config_digest ~ '^[0-9a-f]{64}$'",
            name="ck_inbox_receipts_origin_config_digest",
        ).ddl_if(dialect="postgresql"),
        CheckConstraint(
            "mod_intg.valid_dispatch_snapshot(delivery_snapshot_json) IS TRUE",
            name="ck_inbox_receipts_dispatch_snapshot",
        ).ddl_if(dialect="postgresql"),
        Index("ix_inbox_receipts_state_received", "state", "received_at"),
        # The claim predicate's index. A sweeper scanning for due, unleased
        # receipts is the hottest read on this table once delivery is running.
        Index(
            "ix_inbox_receipts_due",
            "state",
            "next_attempt_at",
            "leased_until",
        ),
        schema_table_args(SCHEMA),
    )

    installation_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(f"{SCHEMA}.connector_installations.id", ondelete="CASCADE"),
        nullable=False,
    )
    #: NOT NULL, as in the source: an inbound event that is not routed to a
    #: capability has nothing that could process it, and admitting one would
    #: create a receipt no consequence can ever be attached to.
    capability_binding_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(f"{SCHEMA}.capability_bindings.id", ondelete="CASCADE"),
        nullable=False,
    )


class _DeliveryColumns:
    id: Mapped[UUID] = uuid_pk()
    event_type: Mapped[str] = mapped_column(String(160), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(240), nullable=False)
    payload_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[dict[str, object] | None] = mapped_column(_JSON, nullable=True)

    state: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="pending"
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    next_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: A worker's claim. Without it two dispatchers deliver the same row twice,
    #: which no downstream idempotency can fully repair once a provider has
    #: seen both.
    leased_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    error_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    error_detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Typed provider evidence only. Arbitrary response bodies deliberately
    #: stay out of these fields: they are content, not retry/correlation evidence.
    provider_reference: Mapped[str | None] = mapped_column(String(500), nullable=True)
    provider_status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: The domain-normalized result, validated against the owning capability's
    #: result schema before settlement. This is product content, not provider
    #: evidence, and ages out with the outbound payload under the same hold.
    result_json: Mapped[dict[str, object] | None] = mapped_column(_JSON, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    delivered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: When the attempt BECAME terminal (delivered, dead_letter or
    #: reconciliation_required), set in the same UPDATE as the state change and
    #: cleared when an operator re-arms the row. It is the retention clock:
    #: payload age is measured from here, not from `created_at`, so a row that
    #: waited or ran long before failing keeps its full repair window. NULL
    #: means live work, or a row written before ig_0019.
    terminal_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class DeliveryAttempt(Base, _DeliveryColumns):
    """One outbound delivery and its retry state — the outbox.

    `idempotency_key` is unique per installation: the same logical effect
    enqueued twice is one row, which is what makes "at most once" a property of
    the QUEUE rather than a hope about callers.

    Execution at-most-once is NOT owned here. `dotmac_integration.execution`
    adapts `dotmac_kernel.idempotency.execute_once_platform`, because ADR-0014
    gives that exactly one owner in the fleet and a second ledger beside it is
    the failure that ADR records.
    """

    __tablename__ = "delivery_attempts"
    __table_args__ = (
        UniqueConstraint(
            "installation_id",
            "idempotency_key",
            name="uq_delivery_attempts_installation_key",
        ),
        CheckConstraint(
            "state IN ('pending', 'in_flight', 'delivered', 'retryable', "
            "'reconciliation_required', 'dead_letter')",
            name="ck_delivery_attempts_state",
        ),
        CheckConstraint("attempt_count >= 0", name="ck_delivery_attempts_attempts"),
        CheckConstraint(
            "provider_status_code IS NULL OR provider_status_code BETWEEN 100 AND 599",
            name="ck_delivery_attempts_provider_status",
        ),
        # The dispatcher's query: what is due, oldest first.
        Index("ix_delivery_attempts_state_next", "state", "next_attempt_at"),
        schema_table_args(SCHEMA),
    )

    installation_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(f"{SCHEMA}.connector_installations.id", ondelete="CASCADE"),
        nullable=False,
    )
    capability_binding_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)


class _CheckpointColumns:
    id: Mapped[UUID] = uuid_pk()
    #: Which poll this is. A binding may run several (backfill vs live tail).
    job_key: Mapped[str] = mapped_column(String(160), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    cursor_json: Mapped[dict[str, object] | None] = mapped_column(_JSON, nullable=True)
    advanced_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )

    # ── Retry state (owned by `dotmac_integration.poll_schedule`) ───────────
    #: Consecutive FAILED attempts since the last success. Reset to 0 by
    #: `record_poll_success`, incremented under a row lock by
    #: `record_poll_failure`. The backoff curve reads this and nothing else.
    attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    #: The floor: this job is not eligible before this moment. NOT NULL so the
    #: keyset ordering key is total — a nullable column would need a COALESCE in
    #: every comparison, and a COALESCE in a keyset predicate is how a page
    #: boundary silently stops using the index.
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )
    last_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_success_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_failure_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: One of `poll_schedule.POLL_FAILURE_CODES` — this ENGINE's closed
    #: vocabulary, never a connector's `error_code` and never a message. See
    #: that module for why there is no free-text column here at all.
    last_failure_code: Mapped[str | None] = mapped_column(String(40), nullable=True)


class PollingCheckpoint(Base, _CheckpointColumns):
    """Where a polling job got to, with an OPTIMISTIC LOCK and its RETRY STATE.

    `version` is the whole point of the first half. Two workers advancing one
    cursor without it silently lose events: the slower write wins and the window
    between the two cursors is never polled again. A conditional update on
    `version` turns that into a refusal the caller can retry.

    The second half is the retry state, and it lives on THIS row rather than in
    a scheduler because the alternative is a parallel ledger. Before it existed,
    a poll that failed left nothing behind: the engine could not say how many
    times in a row this job had failed, when it might safely be tried again, or
    what kind of failure it was — so every assembly that ran a poll worker had
    to invent its own attempt counter and its own backoff, which is two answers
    to one question and a second writer of a decision this module owns.

    Four invariants hold these columns together, each of them checkable:

    * `attempt_count` counts CONSECUTIVE failures since the last success, not
      lifetime attempts. A success resets it to zero, so it reads as "how deep
      into the backoff curve is this job right now", which is the question a
      retry decision actually asks.
    * `next_attempt_at` is NOT NULL and means "not before". It is a FLOOR, never
      a cadence: the engine refuses to say "poll every five minutes", because a
      polling interval is a deployment's decision about a provider and inventing
      one here would put a schedule in a library. A success sets it to the
      moment of that success, which makes the ordering `(next_attempt_at, id)`
      a least-recently-polled queue for healthy jobs and a backoff queue for
      failing ones — with one index and no second concept.
    * failure bookkeeping NEVER touches `version`. The version is a claim about
      the CURSOR, and a failed attempt moved no cursor; bumping it would make a
      concurrent in-flight settle raise `CheckpointConflict` for a race that did
      not happen.
    * `last_failure_code` and `last_failure_at` are written and cleared
      together. A code with no time (or a time with no code) is a half-written
      record that reads as evidence, so the check constraint refuses it.

    The per-attempt history lives in
    :class:`dotmac_integration.poll_schedule.PollingAttemptFailure`; these
    columns are the CURRENT state that a selection query can index.
    """

    __tablename__ = "polling_checkpoints"
    __table_args__ = (
        UniqueConstraint(
            "capability_binding_id",
            "job_key",
            name="uq_polling_checkpoints_binding_job",
        ),
        CheckConstraint("version >= 1", name="ck_polling_checkpoints_version"),
        CheckConstraint(
            "attempt_count >= 0", name="ck_polling_checkpoints_attempt_count"
        ),
        CheckConstraint(
            "(last_failure_code IS NULL) = (last_failure_at IS NULL)",
            name="ck_polling_checkpoints_failure_pairing",
        ),
        # The keyset ordering key, indexed as a pair rather than as two
        # separate indexes: the selection walks `(next_attempt_at, id)` as one
        # tuple, and a single-column index on the timestamp would leave the
        # tiebreak to a sort.
        Index("ix_polling_checkpoints_due", "next_attempt_at", "id"),
        schema_table_args(SCHEMA),
    )

    capability_binding_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(f"{SCHEMA}.capability_bindings.id", ondelete="CASCADE"),
        nullable=False,
    )


# ── An organisation's receipts, outbox and cursors ──────────────────────────


class TenantInboxReceipt(Base, _ReceiptColumns):
    """``InboxReceipt`` of one organisation."""

    __tablename__ = "tenant_inbox_receipts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tenant_receipts_id"),
        UniqueConstraint(
            "tenant_id",
            "capability_binding_id",
            "provider_event_id",
            name="uq_tenant_receipts_binding_event",
        ),
        _own(
            "tenant_receipts",
            "installation_id",
            "tenant_connector_installations",
            "installation",
        ),
        _own(
            "tenant_receipts",
            "capability_binding_id",
            "tenant_capability_bindings",
            "binding",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "verification_config_revision_id"],
            [
                f"{SCHEMA}.tenant_connector_config_revisions.tenant_id",
                f"{SCHEMA}.tenant_connector_config_revisions.id",
            ],
            name="fk_tenant_receipts_origin_revision",
        ),
        CheckConstraint(
            "state IN ('verified', 'processing', 'processed', 'retryable', "
            "'reconciliation_required', 'dead_letter')",
            name="ck_tenant_receipts_state",
        ),
        Index("ix_tenant_receipts_state_received", "tenant_id", "state", "received_at"),
        Index(
            "ix_tenant_receipts_due",
            "tenant_id",
            "state",
            "next_attempt_at",
            "leased_until",
        ),
        schema_table_args(SCHEMA),
    )

    #: The list it was read from; empty for one that was not polled.
    job_key: Mapped[str | None] = mapped_column(String(160), nullable=True)

    #: When it first failed; how long it is tried again counts from here.
    first_failed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    tenant_id: Mapped[UUID] = _organisation()
    installation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    capability_binding_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)


class TenantDeliveryAttempt(Base, _DeliveryColumns):
    """``DeliveryAttempt`` of one organisation."""

    __tablename__ = "tenant_delivery_attempts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tenant_deliveries_id"),
        UniqueConstraint(
            "tenant_id",
            "installation_id",
            "idempotency_key",
            name="uq_tenant_deliveries_installation_key",
        ),
        _own(
            "tenant_deliveries",
            "installation_id",
            "tenant_connector_installations",
            "installation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "capability_binding_id"],
            [
                f"{SCHEMA}.tenant_capability_bindings.tenant_id",
                f"{SCHEMA}.tenant_capability_bindings.id",
            ],
            name="fk_tenant_deliveries_binding",
        ),
        CheckConstraint(
            "state IN ('pending', 'in_flight', 'delivered', 'retryable', "
            "'reconciliation_required', 'dead_letter')",
            name="ck_tenant_deliveries_state",
        ),
        CheckConstraint("attempt_count >= 0", name="ck_tenant_deliveries_attempts"),
        CheckConstraint(
            "provider_status_code IS NULL OR provider_status_code BETWEEN 100 AND 599",
            name="ck_tenant_deliveries_provider_status",
        ),
        Index(
            "ix_tenant_deliveries_state_next", "tenant_id", "state", "next_attempt_at"
        ),
        schema_table_args(SCHEMA),
    )

    #: When it first failed; how long it is tried again counts from here.
    first_failed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    tenant_id: Mapped[UUID] = _organisation()
    installation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    capability_binding_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)


class TenantPollingCheckpoint(Base, _CheckpointColumns):
    """``PollingCheckpoint`` of one organisation."""

    __tablename__ = "tenant_polling_checkpoints"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tenant_checkpoints_id"),
        UniqueConstraint(
            "tenant_id",
            "capability_binding_id",
            "job_key",
            name="uq_tenant_checkpoints_binding_job",
        ),
        _own(
            "tenant_checkpoints",
            "capability_binding_id",
            "tenant_capability_bindings",
            "binding",
        ),
        CheckConstraint("version >= 1", name="ck_tenant_checkpoints_version"),
        CheckConstraint(
            "attempt_count >= 0", name="ck_tenant_checkpoints_attempt_count"
        ),
        CheckConstraint(
            "(last_failure_code IS NULL) = (last_failure_at IS NULL)",
            name="ck_tenant_checkpoints_failure_pairing",
        ),
        Index("ix_tenant_checkpoints_due", "tenant_id", "next_attempt_at", "id"),
        schema_table_args(SCHEMA),
    )

    #: ``stop`` or ``ask_person``: the list is not read until somebody resumes
    #: it. ``paused_code`` says why, from a fixed list.
    paused_as: Mapped[str | None] = mapped_column(String(16), nullable=True)
    paused_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    paused_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: The list stands still if it has not succeeded by then; empty when off.
    success_due_by: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    tenant_id: Mapped[UUID] = _organisation()
    capability_binding_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)


# -- the register: tables that are no record (docs/RELATIONSHIP_WORDS.md) ------

table_words.say(
    TenantCapabilityBinding,
    read=("integration.connections.read",),
    written_by=(
        "dotmac_integration.lifecycle:add_binding",
        "dotmac_integration.lifecycle:set_binding_scope",
        "dotmac_integration.lifecycle:set_binding_selection_policy",
        "dotmac_integration.lifecycle:set_binding_enabled",
        "dotmac_integration.lifecycle:mint_ingress_endpoint",
        "dotmac_integration.lifecycle:rotate_ingress_endpoint",
        "dotmac_integration.lifecycle:revoke_ingress_endpoint",
        "dotmac_integration.lifecycle:_invalidate_activation",
        "dotmac_integration.connections:pause",
    ),
    sees=table_words.STAFF,
)

# A bank account's page offers each bank connection by the last four
# characters of the account number in its settings (banking.statement_feed).
table_words.say(
    TenantConnectorConfigRevision,
    read=("integration.connections.read", "banking.account.change"),
    written_by=(
        "dotmac_integration.lifecycle:put_config_revision",
        "dotmac_integration.lifecycle:_record_validation_failure",
        "dotmac_integration.lifecycle:enable",
        "dotmac_integration.connection_test:run",
        "dotmac_integration.connection_test:_changed",
        "dotmac_integration.connections:mark_read",
        "dotmac_integration.sealed_store:put_connector_secret",
        "dotmac_integration.web:test_connection",
    ),
    sees=table_words.STAFF,
)

table_words.say(
    TenantConnectorSecret,
    written_by=(
        "dotmac_integration.sealed_store:put_connector_secret",
        "dotmac_integration.sealed_store:_rewrite",
        "dotmac_integration.sealed_inputs:discard_sealed_rows",
    ),
    shown=False,
)

# Shown on the connection's page as a failure (what, why, when), never its content.
table_words.say(
    TenantDeliveryAttempt,
    read=("integration.connections.read",),
    written_by=(
        "dotmac_integration.execution:enqueue_delivery",
        "dotmac_integration.execution:ambiguate_expired_delivery_leases",
        "dotmac_integration.execution:claim_delivery",
        "dotmac_integration.execution:record_delivery_outcome",
        "dotmac_integration.tasks:send",
        "dotmac_integration.tasks:_later",
        "dotmac_integration.dispatch:claim_question",
        "dotmac_integration.dispatch:settle",
        "dotmac_integration.outstanding:hold",
        "dotmac_integration.outstanding:dont_send",
        "dotmac_integration.operations:replay_delivery",
        "dotmac_integration.retention:redact_delivery",
        "dotmac_integration.admission:apply_provider_cooldown",
        "dotmac_integration.failed:send_again",
    ),
    sees=table_words.STAFF,
)

table_words.say(
    TenantInboxReceipt,
    read=("integration.connections.read",),
    written_by=(
        "dotmac_integration.execution:receive_verified",
        "dotmac_integration.execution:claim_receipt",
        "dotmac_integration.execution:record_receipt_outcome",
        "dotmac_integration.ingress:record_batch",
        "dotmac_integration.polling:record_poll_batch",
        "dotmac_integration.local:apply_waiting",
        "dotmac_integration.messages:apply_reports",
        "dotmac_integration.operations:replay_receipt",
        "dotmac_integration.failed:send_again",
        "dotmac_integration.retention:redact_receipt",
        "dotmac_integration.retention:purge_expired_replay_evidence",
    ),
    sees=table_words.STAFF,
)

table_words.say(
    TenantPollingCheckpoint,
    read=("integration.connections.read",),
    written_by=(
        "dotmac_integration.polling:ensure_polling_checkpoint",
        "dotmac_integration.execution:advance_checkpoint",
        "dotmac_integration.poll_schedule:record_poll_failure",
        "dotmac_integration.poll_schedule:_pause_if_needed",
        "dotmac_integration.poll_schedule:resume_flow",
        "dotmac_integration.poll_schedule:record_poll_success",
        "dotmac_integration.tasks:poll",
        "dotmac_integration.tasks:_next_time",
        "dotmac_integration.connections:ready_lists",
        "dotmac_integration.connections:_ready_report_list",
        "dotmac_integration.copying:read_again",
    ),
    sees=table_words.STAFF,
)

# Shown as numbers only: what a subscription left untold, and what a connection
# that is off still has waiting.
table_words.say(
    TenantRecordSend,
    read=("integration.record_subscription.read", "integration.connections.read"),
    written_by=(
        "dotmac_integration.record_telling:_note",
        "dotmac_integration.record_telling:_collect",
        "dotmac_integration.record_telling:_send",
        "dotmac_integration.record_telling:_ended",
        "dotmac_integration.record_telling:tell_waiting",
        "dotmac_integration.record_telling:address_changed",
        "dotmac_integration.definitions:_confirm_address",
        "dotmac_integration.outstanding:dont_send_all",
        "dotmac_integration.restored:_restored_records",
    ),
    sees=table_words.STAFF,
    goes=(
        "once it has ended: after the days failures outside are kept, a scheduled "
        "one once no run can meet it; never while its message may still be sent "
        "again"
    ),
)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        TenantAppliedRecord,
        "installation_id",
        reference(
            "Connection",
            why="The connection the applied record came by.",
        ),
    ),
    (
        TenantBroughtContent,
        "installation_id",
        reference(
            "Connection",
            why="The connection that brought the export in.",
        ),
    ),
    (
        TenantInboxReceipt,
        "destination_revision_id",
        reference(
            "Destination",
            why="The version of the destination the received message was for.",
        ),
    ),
    (
        TenantOutsideFault,
        "installation_id",
        reference(
            "Connection",
            why="The connection on which it keeps going wrong.",
        ),
    ),
    (
        TenantOutsideFault,
        "retry_id",
        reference(
            "What may be retried",
            why=(
                "The send or list that may safely be tried again; empty when none "
                "may."
            ),
        ),
    ),
    (
        TenantRecordSend,
        "record_id",
        reference(
            "Record",
            why="The record that is told of; its subscription says of which kind.",
        ),
    ),
    (
        TenantRecordSend,
        "delivery_id",
        reference(
            "Message",
            why="The message it was handed over in; empty until then.",
        ),
    ),
    (
        TenantRecordSubscription,
        "connection_id",
        reference(
            "Connection",
            why="The connection that is told about the records.",
        ),
    ),
    (
        TenantSourceMark,
        "seen_connection",
        reference(
            "Seen on",
            why="The connection on which a newer restore mark was last seen.",
        ),
    ),
    (
        TenantSourceMark,
        "confirmed_by",
        reference(
            "Confirmed by",
            why="Who confirmed the restore mark.",
        ),
    ),
    (
        TenantSourceMark,
        "compared_by",
        reference(
            "Compared by",
            why="Who compared what was restored and said it is ready.",
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)
