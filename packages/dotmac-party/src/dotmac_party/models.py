"""Tenant Party context tables in the immutable ``mod_party`` namespace."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import table_words
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Record,
    Use,
    described,
    existing,
    flag,
    kept,
    kind,
    link_outside,
    moment,
    none,
    reference,
    restricted,
    secret,
)
from dotmac_kernel.doctype import (
    text as text_field,
)
from dotmac_kernel.models import Base, Party, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import by_hook, holds, ignored, moves, says
from dotmac_kernel.prerequisites import PARTY_PERSON_CATALOG_V1
from dotmac_kernel.record_secrets import Secret
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column

SCHEMA = module_schema("party")
_JSON_VARIANT = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


class PartyRole(Base, TimestampMixin):
    """One concurrent, temporal business capacity held by a kernel Party."""

    __tablename__ = "party_roles"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_party_roles_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "party_id",
            "role_type",
            "role_key",
            name="uq_party_roles_tenant_party_type_key",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "party_id"],
            ["parties.tenant_id", "parties.id"],
            ondelete="CASCADE",
            name="fk_party_roles_tenant_party",
        ),
        CheckConstraint(
            "status IN ('pending', 'active', 'suspended', 'ended')",
            name="ck_party_roles_status",
        ),
        CheckConstraint(
            "valid_until IS NULL OR valid_from IS NULL OR valid_until > valid_from",
            name="ck_party_roles_valid_window",
        ),
        Index("ix_party_roles_tenant_type_status", "tenant_id", "role_type", "status"),
        Index("ix_party_roles_tenant_party", "tenant_id", "party_id", "status"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    party_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    role_type: Mapped[str] = mapped_column(String(63), nullable=False)
    role_key: Mapped[str] = mapped_column(
        String(80), nullable=False, default="default", server_default="default"
    )
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="pending", server_default="pending"
    )
    valid_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source: Mapped[str | None] = mapped_column(String(120))
    metadata_: Mapped[dict[str, object] | None] = mapped_column(
        "metadata", _JSON_VARIANT
    )


class PartyRelationship(Base, TimestampMixin):
    """A directional business fact between two exact Party capacities."""

    __tablename__ = "party_relationships"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_party_relationships_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "subject_role_id",
            "object_role_id",
            "relationship_type",
            "relationship_key",
            name="uq_party_relationships_tenant_roles_type_key",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "subject_role_id"],
            [f"{SCHEMA}.party_roles.tenant_id", f"{SCHEMA}.party_roles.id"],
            ondelete="CASCADE",
            name="fk_party_relationships_subject_role",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "object_role_id"],
            [f"{SCHEMA}.party_roles.tenant_id", f"{SCHEMA}.party_roles.id"],
            ondelete="CASCADE",
            name="fk_party_relationships_object_role",
        ),
        CheckConstraint(
            "subject_role_id <> object_role_id",
            name="ck_party_relationships_not_self",
        ),
        CheckConstraint(
            "status IN ('pending', 'active', 'inactive', 'ended')",
            name="ck_party_relationships_status",
        ),
        CheckConstraint(
            "valid_until IS NULL OR valid_from IS NULL OR valid_until > valid_from",
            name="ck_party_relationships_valid_window",
        ),
        Index(
            "ix_party_relationships_tenant_subject",
            "tenant_id",
            "subject_role_id",
            "relationship_type",
            "status",
        ),
        Index(
            "ix_party_relationships_tenant_object",
            "tenant_id",
            "object_role_id",
            "relationship_type",
            "status",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    subject_role_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    object_role_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    relationship_type: Mapped[str] = mapped_column(String(63), nullable=False)
    relationship_key: Mapped[str] = mapped_column(
        String(80), nullable=False, default="default", server_default="default"
    )
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="active", server_default="active"
    )
    valid_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source: Mapped[str | None] = mapped_column(String(120))
    metadata_: Mapped[dict[str, object] | None] = mapped_column(
        "metadata", _JSON_VARIANT
    )


class PartyMembership(Base, TimestampMixin):
    """A Person Party's explicit Organization Party context and bounded scope."""

    __tablename__ = "party_memberships"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_party_memberships_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "person_party_id",
            "organization_party_id",
            "membership_type",
            "membership_key",
            name="uq_party_memberships_tenant_parties_type_key",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "person_party_id"],
            ["parties.tenant_id", "parties.id"],
            ondelete="CASCADE",
            name="fk_party_memberships_tenant_person_party",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "organization_party_id"],
            ["parties.tenant_id", "parties.id"],
            ondelete="CASCADE",
            name="fk_party_memberships_tenant_organization_party",
        ),
        ForeignKeyConstraint(
            ["person_party_id"],
            ["party_persons.party_id"],
            ondelete="CASCADE",
            name="fk_party_memberships_person_profile",
        ),
        ForeignKeyConstraint(
            ["organization_party_id"],
            ["party_organizations.party_id"],
            ondelete="CASCADE",
            name="fk_party_memberships_organization_profile",
        ),
        CheckConstraint(
            "person_party_id <> organization_party_id",
            name="ck_party_memberships_not_self",
        ),
        CheckConstraint(
            "status IN ('invited', 'active', 'suspended', 'ended')",
            name="ck_party_memberships_status",
        ),
        CheckConstraint(
            "valid_until IS NULL OR valid_from IS NULL OR valid_until > valid_from",
            name="ck_party_memberships_valid_window",
        ),
        Index(
            "ix_party_memberships_tenant_person",
            "tenant_id",
            "person_party_id",
            "status",
        ),
        Index(
            "ix_party_memberships_tenant_organization",
            "tenant_id",
            "organization_party_id",
            "status",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    person_party_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    organization_party_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    membership_type: Mapped[str] = mapped_column(String(63), nullable=False)
    membership_key: Mapped[str] = mapped_column(
        String(80), nullable=False, default="default", server_default="default"
    )
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="invited", server_default="invited"
    )
    access_scope: Mapped[dict[str, object]] = mapped_column(
        _JSON_VARIANT, nullable=False, default=dict, server_default=sa.text("'{}'")
    )
    valid_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    valid_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source: Mapped[str | None] = mapped_column(String(120))
    metadata_: Mapped[dict[str, object] | None] = mapped_column(
        "metadata", _JSON_VARIANT
    )


class PartyContactPoint(Base, TimestampMixin):
    """Reachability evidence; a value is never proof that two Parties are one."""

    __tablename__ = "party_contact_points"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_party_contact_points_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "party_id",
            "channel_type",
            "normalized_value",
            "scope_key",
            name="uq_party_contact_points_tenant_party_channel_value_scope",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "party_id"],
            ["parties.tenant_id", "parties.id"],
            ondelete="CASCADE",
            name="fk_party_contact_points_tenant_party",
        ),
        CheckConstraint(
            "verification_status IN ('unverified', 'pending', 'verified', 'failed')",
            name="ck_party_contact_points_verification",
        ),
        CheckConstraint(
            "consent_status IN ('unknown', 'opted_in', 'opted_out', 'not_applicable')",
            name="ck_party_contact_points_consent",
        ),
        CheckConstraint(
            "(provider IS NULL AND provider_account_id IS NULL AND "
            "external_subject_id IS NULL) OR "
            "(provider IS NOT NULL AND provider_account_id IS NOT NULL AND "
            "external_subject_id IS NOT NULL)",
            name="ck_party_contact_points_provider_identity_complete",
        ),
        Index(
            "ix_party_contact_points_tenant_lookup",
            "tenant_id",
            "channel_type",
            "normalized_value",
            "is_active",
        ),
        Index(
            "uq_party_contact_points_tenant_primary",
            "tenant_id",
            "party_id",
            "channel_type",
            "scope_key",
            unique=True,
            postgresql_where=sa.text("is_primary AND is_active"),
            sqlite_where=sa.text("is_primary AND is_active"),
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    party_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    channel_type: Mapped[str] = mapped_column(String(63), nullable=False)
    normalized_value: Mapped[str] = mapped_column(String(320), nullable=False)
    display_value: Mapped[str | None] = mapped_column(String(320))
    scope_key: Mapped[str] = mapped_column(
        String(200), nullable=False, default="default", server_default="default"
    )
    provider: Mapped[str | None] = mapped_column(String(80))
    provider_account_id: Mapped[str | None] = mapped_column(String(200))
    external_subject_id: Mapped[str | None] = mapped_column(String(200))
    is_primary: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa.false()
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=sa.true()
    )
    verification_status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="unverified", server_default="unverified"
    )
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verification_source: Mapped[str | None] = mapped_column(String(120))
    consent_status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="unknown", server_default="unknown"
    )
    consent_captured_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    consent_source: Mapped[str | None] = mapped_column(String(120))
    source: Mapped[str | None] = mapped_column(String(120))
    metadata_: Mapped[dict[str, object] | None] = mapped_column(
        "metadata", _JSON_VARIANT
    )
    #: Of the value only; ``updated_at`` also moves with consent.
    value_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    value_changed_by: Mapped[UUID | None] = mapped_column(Uuid())


class PartyExternalReference(Base, TimestampMixin):
    """Source-labelled import provenance; never native lookup authority."""

    __tablename__ = "party_external_references"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_party_external_refs_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "party_id",
            "source_system",
            "entity_type",
            "external_id",
            name="uq_party_external_refs_tenant_party_source_entity_external",
        ),
        UniqueConstraint(
            "tenant_id",
            "source_system",
            "entity_type",
            "external_id",
            name="uq_party_external_refs_tenant_source_entity_external",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "party_id"],
            ["parties.tenant_id", "parties.id"],
            ondelete="CASCADE",
            name="fk_party_external_refs_tenant_party",
        ),
        CheckConstraint(
            "length(trim(source_system)) > 0 AND length(trim(entity_type)) > 0 "
            "AND length(trim(external_id)) > 0 AND length(trim(source)) > 0",
            name="ck_party_external_refs_required_evidence",
        ),
        Index("ix_party_external_refs_tenant_party", "tenant_id", "party_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    party_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    source_system: Mapped[str] = mapped_column(String(120), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(120), nullable=False)
    external_id: Mapped[str] = mapped_column(String(255), nullable=False)
    source: Mapped[str] = mapped_column(String(120), nullable=False)
    metadata_: Mapped[dict[str, object] | None] = mapped_column(
        "metadata", _JSON_VARIANT
    )


def _party_key(table: str, column: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["tenant_id", column],
        ["parties.tenant_id", "parties.id"],
        ondelete="RESTRICT",
        name=f"fk_{table}_{column}",
    )


@described()
@audited(
    record=False,
    private=(
        "date_of_birth",
        "gender",
        "tax_number",
        "identity_number_secret_sealed",
        "consent_how",
    ),
)
class PartyIdentity(Base, TimestampMixin):
    """Identity details of one party. No pages: read and written only through
    ``dotmac_party.identity``, under the identity rights."""

    __tablename__ = "party_identity"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_party_identity_tenant_id_id"),
        UniqueConstraint("tenant_id", "party_id", name="uq_party_identity_party"),
        _party_key("party_identity", "party_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    party_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    date_of_birth: Mapped[date | None] = mapped_column(sa.Date())
    died_on: Mapped[date | None] = mapped_column(sa.Date())
    gender: Mapped[str | None] = mapped_column(String(16))
    tax_number: Mapped[str | None] = mapped_column(String(80))
    website: Mapped[str | None] = mapped_column(String(255))
    #: The identity number, the kernel's standard sealed field.
    identity_number_secret_sealed: Mapped[Any] = mapped_column(Secret(), nullable=True)
    number_changed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consent_how: Mapped[str | None] = mapped_column(String(200))
    consent_recorded_by: Mapped[UUID | None] = mapped_column(Uuid())


class CompanyContact(Record):
    """A person to call or write to for a company that is not a customer."""

    __tablename__ = "company_contacts"
    __kind__ = kind(
        "company_contact",
        "Company contact",
        read="party.company_contact.read",
        change="party.company_contact.change",
        lifecycle=none("active or ended"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="role_or_function",
        ends="active",
    )
    __table_args__ = (
        _party_key("company_contacts", "company_party_id"),
        _party_key("company_contacts", "person_party_id"),
        Index("ix_company_contacts_company", "tenant_id", "company_party_id"),
        Index("ix_company_contacts_person", "tenant_id", "person_party_id"),
        {"schema": SCHEMA},
    )

    company_party_id: Mapped[UUID] = link_outside(
        "kernel",
        "party",
        "Company",
        prerequisite=PARTY_PERSON_CATALOG_V1.name,
        uses=Use.LIST | Use.CREATE | Use.FILTER,
    )
    person_party_id: Mapped[UUID] = link_outside(
        "kernel",
        "party",
        "Person",
        prerequisite=PARTY_PERSON_CATALOG_V1.name,
        # asked on the form as a question: one already known, or a new name
        uses=Use.LIST | Use.FILTER,
    )
    role_or_function: Mapped[str | None] = text_field(
        "Relationship or function", 120, uses=Use.LIST | Use.CREATE | Use.CHANGE
    )
    emergency: Mapped[bool] = flag(
        "For emergencies", False, uses=Use.LIST | Use.CREATE | Use.CHANGE
    )
    notes: Mapped[str | None] = restricted(
        text_field("Notes", uses=Use.CREATE | Use.CHANGE),
        "party.company_contact.change",
    )
    active: Mapped[bool] = flag("Active", True, uses=Use.LIST | Use.CHANGE)


class PartyMerge(Record):
    """That one party was merged into another, by whom and why."""

    __tablename__ = "party_merges"
    __kind__ = kind(
        "party_merge",
        "Merge",
        read="party.merge.read",
        change="party.merge",
        lifecycle=none("history"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="reason",
        fixed="The record of a merge.",
        ends=kept("The record of a merge."),
        made_by=("party.double.merge", "dotmac_party.directory:merge"),
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "merged_party_id", name="uq_party_merges_once"),
        _party_key("party_merges", "kept_party_id"),
        _party_key("party_merges", "merged_party_id"),
        {"schema": SCHEMA},
    )

    kept_party_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    merged_party_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    merged_by: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    reason: Mapped[str] = text_field("Reason")
    #: What this merge changed, by "moved|ended schema.table.column": the ids,
    #: so that a wrong merge can be named line by line.
    moved_rows: Mapped[dict[str, list[str]]] = mapped_column(
        _JSON_VARIANT, nullable=False, default=dict, server_default=sa.text("'{}'")
    )


class OpenerRegistration(Record):
    """An opener's declaration, kept for when its module is not loaded."""

    __tablename__ = "party_openers"
    __kind__ = kind(
        "party_opener",
        "Opener",
        read="party.opener.read",
        change="party.opener.change",
        lifecycle=none("a declaration"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="code",
        ends=kept("Read while its module is off."),
        made_by=("dotmac_party.openers:remember",),
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "code", name="uq_party_openers_code"),
        {"schema": SCHEMA},
    )

    code: Mapped[str] = text_field("Code", 80)
    schema_name: Mapped[str] = text_field("Schema", 63)
    table_name: Mapped[str] = text_field("Table", 63)
    party_column: Mapped[str] = text_field("Column", 63)
    state_column: Mapped[str] = text_field("State column", 63)
    ended: Mapped[str] = text_field("Ended states", 200)
    change_right: Mapped[str] = text_field("Right", 120)


# Definitions on tables that exist. Columns holding a secret, phone or e-mail
# value stay private until the field kinds for them exist, so nothing shows early.
# The commands write their own history, so the flush records nothing.
_PARTY_PRIVATE = ("email", "custom_fields")
_WAY_PRIVATE = (
    "normalized_value",
    "display_value",
    "provider_account_id",
    "external_subject_id",
    "metadata",
)
audited(record=False, private=_PARTY_PRIVATE)(Party)
audited(record=False, private=_WAY_PRIVATE)(PartyContactPoint)
existing(
    Party,
    kind(
        "party",
        "Person or company",
        read="party.party.read",
        change="party.party.change",
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="display_name",
        ends="is_active",
        made_by=(
            "dotmac_kernel.identity_storage:create_person",
            "dotmac_party.directory:insert_company",
        ),
    ),
    private=_PARTY_PRIVATE,
)
existing(
    PartyContactPoint,
    kind(
        "contact_point",
        "Contact way",
        read="party.contact_point.read",
        change="party.contact_point.change",
        lifecycle=none("active or not"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="channel_type",
        ends="is_active",
        made_by=(
            "party.contact_point.create",
            "party.contact_point.change",
            "dotmac_party.directory:yes_for_offers",
            "dotmac_party.directory:_add_reach",
            "dotmac_party.directory:add_contact_value",
            "dotmac_party.directory:note_work_address",
            "dotmac_party.directory:record_own_confirmation",
            "dotmac_party.directory:say_yes",
        ),
    ),
    # the value shows in lists; the history still withholds it
    private=tuple(n for n in _WAY_PRIVATE if n != "display_value"),
    display_value=text_field("Phone or e-mail", 320),
    channel_type=text_field("Kind", 63),
    is_primary=flag("Main", False),
    is_active=flag("Active", True),
)
existing(
    PartyIdentity,
    kind(
        "party_identity",
        "Identity details",
        read="party.identity.read",
        change="party.identity.change",
        lifecycle=none("history"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="website",
        ends=kept("Identity evidence of a party."),
    ),
    forms=True,
    private=("date_of_birth", "gender", "tax_number", "consent_how"),
    identity_number_secret_sealed=secret(
        "Identity number", changed="number_changed_at", show="party.identity.show"
    ),
    party_id=link_outside(
        "kernel",
        "party",
        "Person or company",
        prerequisite=PARTY_PERSON_CATALOG_V1.name,
        uses=Use.LIST | Use.CREATE | Use.FILTER,
    ),
    website=text_field(
        "Website", 255, uses=Use.LIST | Use.CREATE | Use.CHANGE | Use.PAGE
    ),
    consent_at=moment("Consent for a check", uses=Use.LIST | Use.PAGE),
    number_changed_at=moment("Identity number changed", uses=Use.PAGE),
)


class AddressAsk(Base):
    """When an address was last asked to confirm a yes, by whichever road."""

    __tablename__ = "address_asks"
    __table_args__ = ({"schema": SCHEMA},)

    tenant_id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True)
    channel: Mapped[str] = mapped_column(sa.String(32), primary_key=True)
    address: Mapped[str] = mapped_column(sa.String(320), primary_key=True)
    asked_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True))


table_words.say(
    AddressAsk,
    written_by=("dotmac_party.address_asks:address_asked",),
    shown=False,
    goes="once older than the days between two questions (address_ask_days)",
)


TENANT_TABLES = (
    "address_asks",
    "party_roles",
    "party_relationships",
    "party_memberships",
    "party_contact_points",
    "party_external_references",
    "party_identity",
    "company_contacts",
    "identity_captures",
    "party_merges",
    "party_openers",
)


def metadata_table(name: str) -> sa.Table:
    return Base.metadata.tables[f"{SCHEMA}.{name}"]


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        PartyContactPoint,
        "value_changed_by",
        reference(
            "Changed by",
            why=(
                "The staff member who last changed it; empty when the person "
                "claimed it themselves."
            ),
        ),
    ),
    (
        PartyIdentity,
        "consent_recorded_by",
        reference(
            "Consent recorded by",
            why="Who recorded the consent.",
        ),
    ),
    (
        PartyMerge,
        "merged_by",
        reference(
            "Merged by",
            why="Who put the two together.",
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

__all__ = [
    "CompanyContact",
    "OpenerRegistration",
    "PartyIdentity",
    "PartyMerge",
    "PartyContactPoint",
    "PartyExternalReference",
    "PartyMembership",
    "PartyRelationship",
    "PartyRole",
    "SCHEMA",
    "TENANT_TABLES",
    "metadata_table",
]


# who these name when two are put together or one is retired (party_held)
says(PartyRole.party_id, by_hook("role", "status <> 'ended'"))
says(PartyContactPoint.party_id, by_hook("phone or e-mail", "false"))
says(PartyExternalReference.party_id, by_hook("outside reference", "false"))
says(PartyIdentity.party_id, by_hook("identity", "false"))
says(
    PartyMembership.person_party_id,
    holds("membership", "status <> 'ended'", merge_any=True),
)
says(
    PartyMembership.organization_party_id,
    holds("membership", "status <> 'ended'", merge_any=True),
)
says(CompanyContact.company_party_id, moves("company contact", "active"))
says(CompanyContact.person_party_id, moves("company contact", "active"))
says(PartyMerge.kept_party_id, ignored("the history of merges"))
says(PartyMerge.merged_party_id, ignored("the history of merges"))
table_words.say(
    PartyRelationship,
    written_by=(table_words.NOTHING,),
    shown=False,
    goes=(
        "with the organisation; no program removes a party role or a " "relationship"
    ),
)

table_words.say(
    PartyMembership,
    written_by=(table_words.NOTHING,),
    shown=False,
    goes=(
        "with the organisation; nothing removes one, and while it stands its "
        "person or organisation is not deleted and keeps its kind"
    ),
)
