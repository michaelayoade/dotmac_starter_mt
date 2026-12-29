"""Template Studio's two tables, bound to the `mod_tstudio` schema (ADR-0006 D1).

Both models carry `schema_table_args(SCHEMA)`, so every SELECT/INSERT the ORM
emits is fully qualified `mod_tstudio.<table>` — never resolved through
`search_path`, which is connection state a pooler or another module can change.
The schema itself is derived from the ledger allocation, never spelled as a
literal here: `module_schema("tstudio")` is the only supported way to build it.

## Why two tables

`templates` is the addressable thing a caller looks up by `(kind, slug)`;
`template_versions` holds immutable revisions of its content. Version history is
intrinsic to a *studio* — an operator edits a customer-facing message and must be
able to see, and go back to, what was sent before — and retrofitting it later
would be a schema break rather than an addition.

`templates.published_version` is an INTEGER (the version number), not a foreign
key to `template_versions`. A FK both ways would make the two tables mutually
dependent, which forces a migration to create one table, then the other, then
circle back to add the constraint — a shape that is fragile to reorder and adds
nothing here, because a version number is already unique within a template.

## Identity is `(tenant_id, slug, channel)` — ADR-0006 § 5b

Channel is part of the identity rather than an attribute of it. One message
routinely exists as an email and an SMS with different wording, and both are the
"same" template to the code that sends it — Sub's seeder relies on exactly this,
seeding one referral-reward code for `push` and `email`. The pre-5b shape keyed on
a `kind` discriminator with channel as a nullable attribute, which could not
represent that at all.

`kind` is gone. The audit disqualified `kind=document`: ERP's document templates
need Jinja control flow, filters and page geometry, and this module renders by
substitution as a deliberate security posture. Documents are a separate owner.

## Tenancy

Both tables are tenant-scoped with a real `tenant_id NOT NULL` column (not an
EXISTS-join subtype), because both are independently queried. `template_versions`
additionally carries a COMPOSITE foreign key `(tenant_id, template_id)` →
`templates (tenant_id, id)` rather than a plain `template_id` FK: a single-column
reference would let one tenant's version row point at another tenant's template
whenever an id leaked. That is the same defence `party_role_grants` uses in the kernel,
and it is why `templates` declares the otherwise-redundant
`uq_templates_tenant_id_id`.
"""

from __future__ import annotations

from datetime import date, datetime
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import table_words
from dotmac_kernel.audit_columns import message_rows
from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import ignored, moves, says
from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column

# The module's immutable namespace. `module_schema` is the only supported way to
# build it (the `mod_` form is structural, not a convention), and `tstudio` is
# the short code allocated in `dotmac_kernel.namespaces.MIGRATION_OWNER_LEDGER`.
SCHEMA = module_schema("tstudio")

# JSONB on Postgres, plain JSON on SQLite — the kernel's own variant pattern.
_JSON_VARIANT = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


class Template(Base, TimestampMixin):
    """A tenant's addressable template: `(slug, channel)` within one tenant."""

    __tablename__ = "templates"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "slug", "channel", name="uq_templates_tenant_slug_channel"
        ),
        # Referenced by `template_versions`' composite FK — see the module
        # docstring. Redundant on its own; load-bearing for tenant integrity.
        UniqueConstraint("tenant_id", "id", name="uq_templates_tenant_id_id"),
        Index("ix_templates_tenant_id", "tenant_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        # The COLUMN OBJECT, not a string. The kernel's own tables are in the
        # `public` compatibility namespace but are registered in
        # `Base.metadata` UNQUALIFIED (they declare no `schema=`), so the
        # qualified string `"public.tenants.id"` resolves to no metadata key and
        # raises `NoReferencedTableError`, while the bare `"tenants.id"` would
        # be exactly the search_path-dependent spelling D1 forbids. Referencing
        # the column directly sidesteps string resolution altogether and is
        # unambiguous on both engines. The MIGRATION, which emits the real DDL,
        # still spells `public.tenants.id` in full.
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"),
        nullable=False,
    )
    slug: Mapped[str] = mapped_column(String(100), nullable=False)
    # Delivery channel (`email`, `sms`, …). NOT NULL and part of the identity —
    # see the module docstring. An open registered string, never an enum: a
    # product names the channels it actually delivers on (ADR-0008).
    channel: Mapped[str] = mapped_column(String(20), nullable=False)
    # The registered `RenderContext` whose variables this template's revisions
    # are validated against. A plain string, resolved through
    # `dotmac_template_studio.contexts` — the module owns the CHECKING, the
    # product owns the vocabulary.
    context: Mapped[str] = mapped_column(String(60), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(String(500), nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa.true()
    )
    # The version number currently published, or NULL while a template has only
    # drafts. An integer, not an FK — see the module docstring.
    published_version: Mapped[int | None] = mapped_column(Integer, nullable=True)


class TemplateVersion(Base, TimestampMixin):
    """One immutable revision of a template's content."""

    __tablename__ = "template_versions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "template_id", "version", name="uq_template_versions_number"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "template_id"],
            [f"{SCHEMA}.templates.tenant_id", f"{SCHEMA}.templates.id"],
            ondelete="CASCADE",
            name="fk_template_versions_template",
        ),
        Index("ix_template_versions_tenant_id", "tenant_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        # Column object, for the reason `Template.tenant_id` documents.
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"),
        nullable=False,
    )
    template_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    # Monotonic within `(tenant_id, template_id)`, allocated by the service.
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    # Notification subject line. NULL for a document.
    subject: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # The TEXT part. Always present; an html part, when there is one, is
    # `html_body` below.
    body: Mapped[str] = mapped_column(Text, nullable=False)
    # The optional html part (§ 5h), stored AFTER sanitizing. NULL means "no html
    # part" — every row that predates `ts_0004` is exactly that.
    html_body: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Optional opt-in to a tenant email layout (TS-5): the slug of a template on
    # channel `email_layout`. NULL (every row before `ts_0005`) means no layout.
    layout_slug: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # The placeholder names this revision declares, e.g. `["customer_name"]`.
    # Stored as data so the renderer can report an unknown or missing variable
    # without parsing the body twice.
    variables: Mapped[list[str]] = mapped_column(
        _JSON_VARIANT, nullable=False, server_default=sa.text("'[]'")
    )
    # The party who authored the revision, for the audit trail. A bare UUID
    # column, not an FK: `parties` is another authority's table, and a module
    # never joins its way into one (cross-authority references are ids, per the
    # repo's cross-feature rule).
    author_party_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


__all__ = [
    "SCHEMA",
    "Template",
    "TemplateVersion",
]


class NoticeRule(Base, TimestampMixin):
    """What an administrator decided for one declared notice type."""

    __tablename__ = "notice_rules"
    __table_args__ = (
        UniqueConstraint("tenant_id", "notice_code", name="uq_notice_rules_code"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"),
        nullable=False,
    )
    notice_code: Mapped[str] = mapped_column(String(80), nullable=False)
    #: How old a message may be and still be sent; empty: what the kind
    #: declares; 0: never too old.
    stale_after_hours: Mapped[int | None] = mapped_column(Integer, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # channel -> template slug
    channels: Mapped[dict[str, str]] = mapped_column(_JSON_VARIANT, nullable=False)
    audiences: Mapped[list[str]] = mapped_column(_JSON_VARIANT, nullable=False)
    roles: Mapped[list[str]] = mapped_column(_JSON_VARIANT, nullable=False)
    #: Groups other modules offer (a team, those on duty), as ``<kind>:<id>``.
    groups: Mapped[list[str]] = mapped_column(
        _JSON_VARIANT, nullable=False, default=list, server_default="[]"
    )
    # "HH:MM" in the organisation's time zone; both or neither.
    quiet_start: Mapped[str | None] = mapped_column(String(5), nullable=True)
    quiet_end: Mapped[str | None] = mapped_column(String(5), nullable=True)
    may_opt_out: Mapped[bool] = mapped_column(Boolean, nullable=False)


class NoticeOptOut(Base, TimestampMixin):
    """A person's choice not to get one notice type over one channel."""

    __tablename__ = "notice_opt_outs"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "party_id",
            "notice_code",
            "channel",
            name="uq_notice_opt_outs_choice",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"),
        nullable=False,
    )
    party_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    notice_code: Mapped[str] = mapped_column(String(80), nullable=False)
    channel: Mapped[str] = mapped_column(String(20), nullable=False)


@message_rows()
class NoticeMessage(Base, TimestampMixin):
    """One raised notice for one person on one channel. Content and delivery
    outcome stay with the kernel dispatch named by `dispatch_id`; a message on
    screen has no dispatch and keeps its own text. A recipient who is not a
    person is named by ``recipient_ref``; an occurrence that reached nobody has
    a row with neither."""

    __tablename__ = "notice_messages"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "notice_code",
            "dedupe_key",
            "party_id",
            "channel",
            name="uq_notice_messages_once",
        ),
        Index(
            "uq_notice_messages_nobody",
            "tenant_id",
            "notice_code",
            "dedupe_key",
            unique=True,
            postgresql_where=sa.text("party_id IS NULL AND recipient_ref IS NULL"),
            sqlite_where=sa.text("party_id IS NULL AND recipient_ref IS NULL"),
        ),
        Index(
            "uq_notice_messages_ref",
            "tenant_id",
            "notice_code",
            "dedupe_key",
            "recipient_ref",
            "channel",
            unique=True,
            postgresql_where=sa.text("recipient_ref IS NOT NULL"),
            sqlite_where=sa.text("recipient_ref IS NOT NULL"),
        ),
        Index("ix_notice_messages_stops", "tenant_id", "stops_on"),
        Index("ix_notice_messages_dispatch", "tenant_id", "dispatch_id"),
        Index("ix_notice_messages_person", "tenant_id", "party_id", "visible_at"),
        Index("ix_notice_messages_created", "tenant_id", "created_at"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"),
        nullable=False,
    )
    notice_code: Mapped[str] = mapped_column(String(80), nullable=False)
    dedupe_key: Mapped[str] = mapped_column(String(200), nullable=False)
    party_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    channel: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(100), nullable=True)
    dispatch_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    subject: Mapped[str | None] = mapped_column(String(300), nullable=True)
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    visible_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    read_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    not_after: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: The kind has its own check, which must answer before anything is sent.
    needs_check: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa.false()
    )
    #: "<record kind>:<id>:<slot>" for an address the owning module holds.
    recipient_ref: Mapped[str | None] = mapped_column(String(200), nullable=True)
    #: The customer, or whoever speaks for them; not a copy to staff.
    for_customer: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa.false()
    )
    #: The day the service stops, for a warning of that.
    stops_on: Mapped[date | None] = mapped_column(sa.Date(), nullable=True)
    sent_again: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sa.text("0")
    )


# who these name when two are put together or one is retired (party_held)
says(NoticeMessage.party_id, ignored("a message as it was sent"))
# the same stop on both: the kept one's stands, the other stays as history
says(NoticeOptOut.party_id, moves("stop for notices", "false", keeps_one=True))

# -- the register: tables that are no record (docs/RELATIONSHIP_WORDS.md) ------

table_words.say(
    TemplateVersion,
    read=("template_studio.templates.read", "template_studio.templates.manage"),
    written_by=(
        "dotmac_template_studio.service:create_version",
        "dotmac_template_studio.service:update_version",
        "dotmac_template_studio.service:publish_version",
    ),
    sees=table_words.STAFF,
)


# what a merge and a retiring do with each column that may name a person
says(NoticeMessage.subject, ignored("words, not a person"))
says(
    TemplateVersion.author_party_id, ignored("history, kept in the name it was made in")
)
says(TemplateVersion.subject, ignored("words, not a person"))


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        NoticeMessage,
        "party_id",
        reference(
            "Sent to",
            why=(
                "The person the notice was written to; it decides which notices "
                "they find in their own list."
            ),
        ),
    ),
    (
        NoticeMessage,
        "dispatch_id",
        reference(
            "Dispatch",
            why="The number of the handing over to the sender.",
        ),
    ),
    (
        TemplateVersion,
        "author_party_id",
        reference(
            "Written by",
            why=(
                "Who wrote this version; where two people are asked, they may not "
                "publish it."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)
