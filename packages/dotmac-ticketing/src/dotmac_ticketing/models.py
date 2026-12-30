"""Ticketing's tables, bound to the `mod_tkt` schema (ADR-0006 D1, ADR-0023).

Every model carries `schema_table_args(SCHEMA)`, so the ORM emits fully
qualified `mod_tkt.<table>` rather than resolving through `search_path` —
connection state a pooler or another module can change.

## Two planes, one lifecycle

This module is dual-plane (ADR-0023). The lifecycle, the status vocabulary, the
transition guards and the reason registry are **shared** — they are pure Python
and know nothing about persistence. What is duplicated, deliberately, is the
STORAGE:

| | tenant plane | platform plane |
|---|---|---|
| models | `TenantTicket(Comment)` | `PlatformTicket(Comment)` |
| tables | `tickets`, `ticket_comments` | the same two, `platform_`-prefixed |
| `tenant_id` | `NOT NULL` | absent |
| isolation | FORCEd RLS + policy | grants only; `app_user` REVOKEd |
| number unique | per tenant | control-plane-wide |
| link helper | `link_tenant_subject()` | `link_platform_subject()` |

A product data plane (ERP, Sub) uses the tenant plane. A control plane (the
vendor CP) uses the platform plane. Neither can reach the other's rows: the
tenant tables' RLS predicate needs a tenant GUC a platform session never sets,
and the platform tables are REVOKEd from the tenant role outright.

**The bare name is the tenant plane.** `tickets` carries a `tenant_id`;
`platform_tickets` is the prefixed exception. Tenancy is this fleet's default
(multi-tenant always), so prefixing both would imply a third, unprefixed thing
exists. The Python classes are both explicit because a bare `Ticket` in a
product's imports is exactly the ambiguity this split removes.

## What is here, and what deliberately is not

`tickets` is the request; `ticket_comments` is what was said about it. That is
the whole core, on each plane. Notably absent:

* **No subject columns.** No `subscriber_id`, no `project_id`. A ticket has
  many subjects (Sub's has six, ERP's five) and they live in product-owned link
  tables — see :mod:`dotmac_ticketing.linking` for why, at length.
* **No category, no team-routing rules, no automation table.** Those are policy
  a product owns. This module holds the lifecycle and the trail.
* **No `resolution` text column.** ERP has one; it is a comment with a flag, and
  giving it a dedicated column means two places to look for the same sentence.

## Status is a string column, not a native enum

The nine standard statuses are closed at the *Python* layer
(:class:`dotmac_ticketing.lifecycle.Status`), and the database stores their
values as text. That is deliberate: a native PostgreSQL enum needs an
`ALTER TYPE` migration to change, which is exactly the non-conformance ADR-0008
records against `SettingDomain` and ERP's `document_template_type`. The closed
vocabulary is enforced where it can be enforced *and tested* — in the service
layer, on the way in.

`status_reason` is a plain string for the opposite reason: it is genuinely open,
product-declared, and validated against the registry rather than a constraint.

## Tenancy, on the tenant plane

Both tenant tables carry a real `tenant_id NOT NULL`, and `ticket_comments`
references its parent through the COMPOSITE `(tenant_id, ticket_id)` rather than
a bare `ticket_id` — a single-column reference would let one tenant's comment
point at another tenant's ticket the moment an id leaked. Same defence the
kernel's `party_role_grants` uses, and the reason `tickets` declares the
otherwise-redundant `uq_tickets_tenant_id_id`.

The platform plane needs none of that: with no tenant column there is no
cross-tenant reference to make unrepresentable, so its comment FK is the plain
single-column one.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import table_words
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import ignored, moves, says
from dotmac_kernel.recycle_bin import BinMarked
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column, relationship

#: The module's immutable namespace, from the ledger allocation. BOTH planes
#: live here: they are one module's data, held to two isolation contracts.
SCHEMA = module_schema("tkt")

_JSON_VARIANT = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


class _TicketColumns:
    """The plane-independent columns, declared once.

    A mixin rather than a shared base class: the two planes must not share a
    mapped ancestor, or a polymorphic query could span them and the separation
    would be a naming convention instead of a structure. This carries only
    column definitions, which are re-evaluated per class by SQLAlchemy's
    declarative mixin machinery.
    """

    #: Human reference, e.g. `TKT-1043`. Allocated by the service. Scope of the
    #: uniqueness differs per plane — see each class's `__table_args__`.
    number: Mapped[str] = mapped_column(String(50), nullable=False)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: What the customer wrote when they opened it, in the portal. Theirs to
    #: see; ``description`` is staff's and never shown to them.
    customer_text: Mapped[str | None] = mapped_column(Text, nullable=True)

    #: One of the nine standard statuses. Closed vocabulary — see the module
    #: docstring for why it is text rather than a native enum.
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    #: Why it is in that status. Open, product-declared, validated against
    #: `dotmac_ticketing.vocabulary` on the way in. NULL is the common case.
    status_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    priority: Mapped[str] = mapped_column(String(16), nullable=False)
    #: How the request arrived. NULL when a product does not track it.
    channel: Mapped[str | None] = mapped_column(String(16), nullable=True)

    #: Actor ids, deliberately NOT foreign keys. On the tenant plane identity
    #: lives in the kernel's `parties`; on the platform plane it is a
    #: `platform_admins` row. A module that FK'd to either would force every
    #: consumer to adopt that identity model before it could adopt tickets.
    #: The service validates; the schema stays adoptable.
    requested_by_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    assigned_to_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    assigned_team_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)

    due_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: Set when the status first enters class RESOLVED, cleared on reopen.
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: Set when the status enters a terminal class.
    closed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    #: Free-form operator tags. Searchable, no behaviour, no declaration — the
    #: layer below `status_reason` (see the dossier's layering table).
    tags: Mapped[list | None] = mapped_column(_JSON_VARIANT, nullable=True)

    #: Who opened it (an actor id, not an FK, like the other actor columns). NULL
    #: for every row written before `tk_0002` and for a system actor.
    opened_by_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: Optimistic-concurrency counter. Starts at 1; every service write that
    #: changes the row compares it and adds one in a single UPDATE, so two
    #: writers on one version cannot both succeed. Server default only: an
    #: importer's INSERT that names no `version` gets the database's.
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sa.text("1")
    )
    #: The requester is not always a customer: `requester_kind` says what
    #: `requested_by_id` is (customer, employee, staff), or that only an e-mail
    #: address is known. All of these are optional and have no default.
    requester_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    requester_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    #: How the ticket was opened (the kind of opener), apart from the channel.
    opener_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    contact_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    contact_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    contact_phone: Mapped[str | None] = mapped_column(String(60), nullable=True)
    contact_address: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: The original opening date of a ticket taken in from elsewhere.
    opened_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: What was done, in words, when the ticket was resolved.
    resolution_text: Mapped[str | None] = mapped_column(Text, nullable=True)


class _CommentColumns:
    """The plane-independent comment columns. Same mixin rationale as above."""

    body: Mapped[str] = mapped_column(Text, nullable=False)
    #: Internal notes are invisible to the requester. A row written without the
    #: value is internal (server default TRUE, set in `tk_0002`; no Python default),
    #: so an unsaid comment is never shown to a customer. Every command sets it.
    is_internal: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa.true()
    )
    #: Actor id of the author, or NULL for a system-generated entry. Not an FK,
    #: for the same adoptability reason as the ticket's actor columns.
    author_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: `staff`, `customer`, `system`, `rule` or `import`, or NULL when nobody knows
    #: (an imported comment): never defaulted, so an unknown author is not
    #: reported as staff. Our own commands always set it.
    author_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    #: The rest of who wrote it, so an author known only by address (or a timer,
    #: rule or import run) is not lost: an e-mail address, or a code of the run.
    author_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    author_code: Mapped[str | None] = mapped_column(String(120), nullable=True)


class _ChangeColumns:
    """The plane-independent change-line columns. Append-only by grant."""

    #: The ticket field that changed, e.g. `status` or `assigned_to_id`.
    field: Mapped[str] = mapped_column(String(40), nullable=False)
    #: Old and new value as text; NULL for "was empty" / "now empty".
    old_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    new_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: `change` (the value changed) or `correction` (a past value was wrong).
    kind: Mapped[str] = mapped_column(
        String(16), nullable=False, default="change", server_default="change"
    )
    #: When the change took effect; `recorded_at` is when it was written.
    effective_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    #: `staff`, `customer`, `system`, `rule` or `import`, and the actor's id (NULL
    #: for everything but a person).
    actor_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: The rest of who acted: an e-mail-only requester's address, or the code of
    #: the timer, rule or import run.
    actor_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    actor_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    #: Which command or import wrote it, e.g. `transition` or `import`.
    origin: Mapped[str] = mapped_column(String(40), nullable=False)
    #: The ticket version this line belongs to. Lines of one command share it, so
    #: the history reads in order by `effective_at` and then this. NULL for lines
    #: an import brings in without one.
    ticket_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: The line's place inside its command (0, 1, 2 ...), so the history reads in
    #: one stable order and never by a random id.
    line_no: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: Optional: the kind and id of a part of the ticket the line is about (a
    #: comment, later a link). Both set or both empty.
    item_kind: Mapped[str | None] = mapped_column(String(40), nullable=True)
    item_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)


# ── Tenant plane ────────────────────────────────────────────────────────────


class TenantTicket(Base, _TicketColumns, TimestampMixin, BinMarked):
    """A tenant's durable request for work, with a guarded lifecycle."""

    __tablename__ = "tickets"
    #: The requester's first message staff have not answered; the opening until
    #: staff first answer. What "days without an answer" counts from.
    unanswered_since: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    __table_args__ = (
        # The human-readable reference. Unique per tenant, not globally: two
        # tenants both having "TKT-1" is correct, and a global sequence would
        # leak fleet volume to anyone who can read their own ticket numbers.
        UniqueConstraint("tenant_id", "number", name="uq_tickets_tenant_number"),
        # Referenced by comments' and link tables' composite FKs.
        UniqueConstraint("tenant_id", "id", name="uq_tickets_tenant_id_id"),
        # The category, same tenant by construction (`tk_0006`). No delete
        # action: a category that is in use is made inactive, not deleted.
        ForeignKeyConstraint(
            ["tenant_id", "category_id"],
            [f"{SCHEMA}.ticket_categories.tenant_id", f"{SCHEMA}.ticket_categories.id"],
            name="fk_tickets_category",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "complaint_class_id"],
            [
                f"{SCHEMA}.ticket_complaint_classes.tenant_id",
                f"{SCHEMA}.ticket_complaint_classes.id",
            ],
            name="fk_tickets_complaint_class",
        ),
        Index("ix_tickets_tenant_category", "tenant_id", "category_id"),
        Index("ix_tickets_tenant_id", "tenant_id"),
        # The workqueue query: open tickets for a tenant, newest first. Status
        # leads because every such query filters on it.
        Index("ix_tickets_tenant_status", "tenant_id", "status"),
        Index("ix_tickets_tenant_assignee", "tenant_id", "assigned_to_id"),
        # Page-numbered lists order by the sort key, then `id`.
        Index("ix_tickets_tenant_created", "tenant_id", "created_at", "id"),
        Index("ix_tickets_tenant_updated", "tenant_id", "updated_at", "id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        # The column object, not a string — the kernel's tables are registered
        # unqualified in `Base.metadata`, so `"public.tenants.id"` resolves to
        # no metadata key while bare `"tenants.id"` would be search_path
        # dependent. The migration spells the qualified form in full.
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"),
        nullable=False,
    )

    #: The ticket this one was folded into. Composite-FK'd for the same tenant
    #: reason as everything else, and self-referential, so a merge chain is
    #: walkable rather than a dangling id.
    merged_into_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: The category (the deepest level chosen; the parent is read from it). Same
    #: tenant by the composite reference declared in `tk_0006`.
    category_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: Where the priority and the team came from: ``chosen`` (a person set it, or
    #: it is not known: the default for imports), ``category`` (the category gave
    #: it) or, for the priority only, ``default`` or ``requester``. Only a
    #: priority or team that was not chosen follows a category change (`tk_0014`);
    #: a requester's choice gives way to a category that has a priority.
    priority_source: Mapped[str] = mapped_column(
        String(10), nullable=False, server_default="chosen"
    )
    team_source: Mapped[str] = mapped_column(
        String(10), nullable=False, server_default="chosen"
    )
    #: Who chose the assignee: ``person`` (also imports and rows from before this
    #: column) or ``rule``. A rule never replaces a person's choice.
    assignee_source: Mapped[str] = mapped_column(
        String(10), nullable=False, server_default="person"
    )
    #: A silent ticket (opened with ``quiet``): the wiring sends nothing for it,
    #: at open or later. Stored, so every later change and event says so too.
    quiet: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa.false()
    )
    #: How many times the ticket was finished (resolved or closed from a working
    #: or waiting status). The ticket's own round: it needs no clock, and it is
    #: raised in the same save as the status change (`tk_0011`).
    close_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sa.text("0")
    )
    #: Whether the description is hidden from the requester. A ticket that does
    #: not say is hidden (server default TRUE, `tk_0009`).
    description_internal: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa.true()
    )
    #: The customer the ticket is for (`tk_0018`): the requester where that is a
    #: customer, empty otherwise. Customer and reseller sight goes by it.
    customer_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: What it is about, each a record of a module that may be off.
    service_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    device_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    invoice_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    visit_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: What a regulator's return asks of a complaint (`tk_0025`).
    return_level: Mapped[str | None] = mapped_column(String(80), nullable=True)
    return_language: Mapped[str | None] = mapped_column(String(80), nullable=True)
    return_device: Mapped[str | None] = mapped_column(String(80), nullable=True)
    regulator_reference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    regulator_code: Mapped[str | None] = mapped_column(String(60), nullable=True)
    return_remark: Mapped[str | None] = mapped_column(Text, nullable=True)
    complaint_class_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: A ticket removed takes its comments with it, seen: they are recorded.
    comments: Mapped[list[TenantTicketComment]] = relationship(cascade="all, delete")


class TenantTicketComment(Base, _CommentColumns, TimestampMixin):
    """What was said about a tenant ticket, and whether the requester sees it."""

    __tablename__ = "ticket_comments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "ticket_id"],
            [f"{SCHEMA}.tickets.tenant_id", f"{SCHEMA}.tickets.id"],
            name="fk_ticket_comments_ticket",
            ondelete="CASCADE",
        ),
        Index("ix_ticket_comments_tenant_ticket", "tenant_id", "ticket_id"),
        # Referenced by mentions' composite FK (`tk_0009`).
        UniqueConstraint("tenant_id", "id", name="uq_ticket_comments_tenant_id_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"),
        nullable=False,
    )
    ticket_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    #: An edit or a removal keeps the old text in `ticket_changes` (item kind
    #: `comment`); the row only says that and when (`tk_0009`).
    edited_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    edited_by_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    deleted_by_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)


class TenantTicketChange(Base, _ChangeColumns):
    """One line of a tenant ticket's history. Written, never edited.

    Append-only is a privilege, not a convention: `app_user` and `platform_api`
    hold SELECT and INSERT only, and the composite foreign key to the ticket has
    no delete action, so removing a ticket that has history is refused rather
    than silently taking the history with it.
    """

    __tablename__ = "ticket_changes"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "ticket_id"],
            [f"{SCHEMA}.tickets.tenant_id", f"{SCHEMA}.tickets.id"],
            name="fk_ticket_changes_ticket",
        ),
        Index(
            "ix_ticket_changes_tenant_ticket",
            "tenant_id",
            "ticket_id",
            "effective_at",
            "ticket_version",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"),
        nullable=False,
    )
    ticket_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)


# The history on the ticket's page, and the reports worked out from it.
table_words.say(
    TenantTicketChange,
    read=("ticketing.read",),
    written_by=(
        "dotmac_ticketing.service:_write_lines",
        "dotmac_ticketing.conversation:_history_line",
        "dotmac_ticketing.imports:_finish_line",
        "dotmac_ticketing.imports:_change",
        "dotmac_kernel.recycle_bin:remove_record",
    ),
    sees=table_words.STAFF,
)


# ── Tenant plane: categories, reasons, settings, people, links, relations ──
#
# Every table below carries `tenant_id NOT NULL`, a unique (`tenant_id`, `id`) for
# composite references, forced row security, and `created_at`/`updated_at`. Plain
# columns are empty-able or have a server default, because ERP v2's importer
# writes the old tables directly. The platform plane has no twin of these (a
# named gap).


def _tenant_fk() -> Mapped[UUID]:
    return mapped_column(
        Uuid(),
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"),
        nullable=False,
    )


class TicketComplaintClass(Base, TimestampMixin):
    """One class a complaint is filed under, from the company's own list. A
    class with its sub-classes is one row each, naming the class above."""

    __tablename__ = "ticket_complaint_classes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "code", name="uq_ticket_complaint_classes_code"),
        UniqueConstraint(
            "tenant_id", "id", name="uq_ticket_complaint_classes_tenant_id_id"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_fk()
    code: Mapped[str] = mapped_column(String(40), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    group_code: Mapped[str] = mapped_column(
        String(40), nullable=False, default="", server_default=""
    )
    group_name: Mapped[str] = mapped_column(
        String(200), nullable=False, default="", server_default=""
    )
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=sa.true()
    )


class TicketCategory(Base, TimestampMixin):
    """One category in the tenant's single list, up to two levels deep."""

    __tablename__ = "ticket_categories"
    __table_args__ = (
        UniqueConstraint("tenant_id", "code", name="uq_ticket_categories_code"),
        UniqueConstraint("tenant_id", "id", name="uq_ticket_categories_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "parent_id"],
            [f"{SCHEMA}.ticket_categories.tenant_id", f"{SCHEMA}.ticket_categories.id"],
            name="fk_ticket_categories_parent",
        ),
        Index("ix_ticket_categories_tenant_parent", "tenant_id", "parent_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_fk()
    parent_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    code: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    colour: Mapped[str | None] = mapped_column(String(16), nullable=True)
    icon: Mapped[str | None] = mapped_column(String(60), nullable=True)
    position: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sa.text("0")
    )
    default_priority: Mapped[str | None] = mapped_column(String(16), nullable=True)
    default_team_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: Tickets of this sort, and of its sub-sorts, need a complaint class
    #: before staff finish them.
    counts_as_complaint: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa.false()
    )
    #: which waiting statuses stop the deadline clock of its tickets
    stops_waiting: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=sa.true()
    )
    stops_on_hold: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa.false()
    )
    stops_pending: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa.false()
    )
    active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa.true()
    )
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sa.text("1")
    )


class TicketCategoryLink(Base, TimestampMixin):
    """A link kind a ticket of the category must carry. Kinds with the same
    `any_of` group are alternatives: one of them is enough."""

    __tablename__ = "ticket_category_links"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "category_id", "link_kind", name="uq_ticket_category_links"
        ),
        UniqueConstraint("tenant_id", "id", name="uq_ticket_category_links_id"),
        ForeignKeyConstraint(
            ["tenant_id", "category_id"],
            [f"{SCHEMA}.ticket_categories.tenant_id", f"{SCHEMA}.ticket_categories.id"],
            name="fk_ticket_category_links_category",
            ondelete="CASCADE",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_fk()
    category_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    link_kind: Mapped[str] = mapped_column(String(40), nullable=False)
    any_of: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, server_default=sa.text("1")
    )


# No page lists them; a refused move names the kind that is missing.
table_words.say(
    TicketCategoryLink,
    written_by=("dotmac_ticketing.categories:set_needed_links",),
    shown=False,
)


class TicketReason(Base, TimestampMixin):
    """A reason that may accompany a status move, as tenant data."""

    __tablename__ = "ticket_reasons"
    __table_args__ = (
        UniqueConstraint("tenant_id", "code", name="uq_ticket_reasons_code"),
        UniqueConstraint("tenant_id", "id", name="uq_ticket_reasons_tenant_id_id"),
        CheckConstraint(
            "jsonb_typeof(statuses) = 'array' AND jsonb_array_length(statuses) > 0",
            name="ck_ticket_reasons_statuses",
        ).ddl_if(dialect="postgresql"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_fk()
    code: Mapped[str] = mapped_column(String(64), nullable=False)
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    statuses: Mapped[list[str]] = mapped_column(_JSON_VARIANT, nullable=False)
    position: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sa.text("0")
    )
    active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa.true()
    )
    is_core: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa.false()
    )
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sa.text("1")
    )


class TicketSettingsRow(Base, TimestampMixin):
    """The tenant's ticket settings: one row, typed columns, module defaults."""

    __tablename__ = "ticket_settings"
    __table_args__ = (
        UniqueConstraint("tenant_id", name="uq_ticket_settings_tenant"),
        UniqueConstraint("tenant_id", "id", name="uq_ticket_settings_tenant_id_id"),
        CheckConstraint(
            "category_required IN ('never', 'requesters', 'always')",
            name="ck_ticket_settings_category_required",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_fk()
    confirmation_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa.false()
    )
    confirmation_hours: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sa.text("24")
    )
    auto_confirm: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa.true()
    )
    confirmation_link_hours: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sa.text("24")
    )
    waiting_reason_required: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa.true()
    )
    stops_waiting: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa.true()
    )
    stops_on_hold: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa.false()
    )
    stops_pending: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa.false()
    )
    cancel_reason_required: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa.true()
    )
    category_required: Mapped[str] = mapped_column(
        String(12), nullable=False, server_default="never"
    )
    description_internal_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa.true()
    )
    duplicate_warn: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sa.text("55")
    )
    duplicate_likely: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sa.text("80")
    )
    duplicate_candidates: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sa.text("20")
    )
    duplicate_shown: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sa.text("5")
    )
    duplicate_block: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=sa.false()
    )
    #: Typed by `DuplicateWeights`; an empty object means the module defaults.
    duplicate_weights: Mapped[dict[str, object]] = mapped_column(
        _JSON_VARIANT, nullable=False, server_default=sa.text("'{}'")
    )
    bulk_limit: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sa.text("100")
    )
    #: Tenant words on top of the module's words for statuses, priorities and
    #: categories: `{"status": {"open": "..."}, ...}`.
    labels: Mapped[dict[str, object]] = mapped_column(
        _JSON_VARIANT, nullable=False, server_default=sa.text("'{}'")
    )
    #: Status codes switched off for the tenant (`tk_0014`); a JSON list.
    disabled_statuses: Mapped[list[str]] = mapped_column(
        _JSON_VARIANT, nullable=False, server_default=sa.text("'[]'")
    )
    #: Channel given to a ticket opened without one (`tk_0014`); none by default.
    default_channel: Mapped[str | None] = mapped_column(String(16), nullable=True)
    version: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=sa.text("1")
    )
    return_levels: Mapped[str] = mapped_column(
        String(500), nullable=False, default="", server_default=""
    )
    return_reference_levels: Mapped[str] = mapped_column(
        String(500), nullable=False, default="", server_default=""
    )
    return_languages: Mapped[str] = mapped_column(
        String(500), nullable=False, default="", server_default=""
    )
    return_devices: Mapped[str] = mapped_column(
        String(500), nullable=False, default="", server_default=""
    )
    portal_reports: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=sa.true()
    )


def _ticket_ref(name: str, column: str = "ticket_id") -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{SCHEMA}.tickets.tenant_id", f"{SCHEMA}.tickets.id"],
        name=name,
        ondelete="CASCADE",
    )


class TicketPerson(Base, TimestampMixin):
    """A person on a ticket in a declared role (one main, any number of helpers)."""

    __tablename__ = "ticket_people"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_ticket_people_tenant_id_id"),
        _ticket_ref("fk_ticket_people_ticket"),
        CheckConstraint(
            "source IN ('person', 'rule', 'import')", name="ck_ticket_people_source"
        ),
        Index(
            "uq_ticket_people_live",
            "tenant_id",
            "ticket_id",
            "person_id",
            "role",
            unique=True,
            postgresql_where=sa.text("left_at IS NULL"),
        ),
        Index("ix_ticket_people_person", "tenant_id", "person_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_fk()
    ticket_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    person_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    role: Mapped[str] = mapped_column(String(40), nullable=False)
    source: Mapped[str] = mapped_column(String(10), nullable=False)
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )
    left_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


# No ticket page lists them; the history says who was added.
table_words.say(
    TicketPerson,
    written_by=(
        "dotmac_ticketing.service:_create_ticket",
        "dotmac_ticketing.people:_change",
        "dotmac_ticketing.people:set_roles",
        "dotmac_ticketing.relations:merge",
        "dotmac_kernel.recycle_bin:remove_record",
    ),
    shown=False,
)


class TicketLinkRow(Base, TimestampMixin):
    """What a ticket is about, for the link kinds the module holds itself."""

    __tablename__ = "ticket_links"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_ticket_links_tenant_id_id"),
        _ticket_ref("fk_ticket_links_ticket"),
        CheckConstraint(
            "(ref_id IS NULL) <> (ref_text IS NULL)", name="ck_ticket_links_one_ref"
        ),
        Index(
            "uq_ticket_links_ref_id",
            "tenant_id",
            "ticket_id",
            "kind",
            "ref_id",
            unique=True,
            postgresql_where=sa.text("ref_id IS NOT NULL"),
        ),
        Index(
            "uq_ticket_links_ref_text",
            "tenant_id",
            "ticket_id",
            "kind",
            "ref_text",
            unique=True,
            postgresql_where=sa.text("ref_text IS NOT NULL"),
        ),
        Index("ix_ticket_links_kind_ref", "tenant_id", "kind", "ref_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_fk()
    ticket_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    ref_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    ref_text: Mapped[str | None] = mapped_column(String(180), nullable=True)
    label: Mapped[str | None] = mapped_column(String(200), nullable=True)


# No ticket page lists them: the inbox filters conversations by a ticket from
# them, and the bin counts them with what goes with a ticket.
table_words.say(
    TicketLinkRow,
    read=("inbox.read", "records.bin.read"),
    written_by=(
        "dotmac_ticketing.service:_create_ticket",
        "dotmac_ticketing.links:add_link",
        "dotmac_ticketing.links:remove_link",
        "dotmac_ticketing.relations:merge",
        "dotmac_kernel.recycle_bin:remove_record",
    ),
    sees=table_words.STAFF,
)


class TicketRelation(Base, TimestampMixin):
    """Two tickets that belong together (related, duplicate, merged into)."""

    __tablename__ = "ticket_relations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_ticket_relations_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "ticket_id", "other_id", "kind", name="uq_ticket_relations"
        ),
        _ticket_ref("fk_ticket_relations_ticket"),
        _ticket_ref("fk_ticket_relations_other", "other_id"),
        CheckConstraint("ticket_id <> other_id", name="ck_ticket_relations_not_self"),
        Index(
            "uq_ticket_relations_one_merge",
            "tenant_id",
            "ticket_id",
            unique=True,
            postgresql_where=sa.text("kind = 'merged_into'"),
        ),
        Index("ix_ticket_relations_other", "tenant_id", "other_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_fk()
    ticket_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    other_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    actor_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


# The page's linked tickets.
table_words.say(
    TicketRelation,
    read=("ticketing.read",),
    written_by=(
        "dotmac_ticketing.relations:relate",
        "dotmac_ticketing.relations:unrelate",
        "dotmac_ticketing.relations:merge",
        "dotmac_kernel.recycle_bin:remove_record",
    ),
    sees=table_words.STAFF,
)


class TicketMention(Base, TimestampMixin):
    """A person or a team named in a comment."""

    __tablename__ = "ticket_mentions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_ticket_mentions_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "comment_id"],
            [f"{SCHEMA}.ticket_comments.tenant_id", f"{SCHEMA}.ticket_comments.id"],
            name="fk_ticket_mentions_comment",
            ondelete="CASCADE",
        ),
        _ticket_ref("fk_ticket_mentions_ticket"),
        CheckConstraint(
            "(person_id IS NULL) <> (team_id IS NULL)",
            name="ck_ticket_mentions_one_target",
        ),
        Index(
            "uq_ticket_mentions_person",
            "tenant_id",
            "comment_id",
            "person_id",
            unique=True,
            postgresql_where=sa.text("person_id IS NOT NULL AND removed_at IS NULL"),
        ),
        Index(
            "uq_ticket_mentions_team",
            "tenant_id",
            "comment_id",
            "team_id",
            unique=True,
            postgresql_where=sa.text("team_id IS NOT NULL AND removed_at IS NULL"),
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_fk()
    comment_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    ticket_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    person_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    team_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )
    removed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


# Read for the notices and to keep them in an edit; no page lists them.
table_words.say(
    TicketMention,
    written_by=(
        "dotmac_ticketing.conversation:_sync_mentions",
        "dotmac_ticketing.conversation:delete_comment",
        "dotmac_ticketing.relations:merge",
        "dotmac_kernel.recycle_bin:remove_record",
    ),
    shown=False,
)


@audited(
    record=False,
    private=("token_digest",),
    harmless=("token_expires_at", "token_opened_at"),
)
class TicketConfirmation(Base, TimestampMixin):
    """Asking the requester to confirm a fix. One row per round; a settled row
    never changes."""

    __tablename__ = "ticket_confirmations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_ticket_confirmations_id"),
        UniqueConstraint(
            "tenant_id", "ticket_id", "round", name="uq_ticket_confirmations_round"
        ),
        _ticket_ref("fk_ticket_confirmations_ticket"),
        CheckConstraint(
            "state IN ('asked', 'confirmed', 'disputed', 'auto_confirmed', "
            "'withdrawn')",
            name="ck_ticket_confirmations_state",
        ),
        Index(
            "uq_ticket_confirmations_one_asked",
            "tenant_id",
            "ticket_id",
            unique=True,
            postgresql_where=sa.text("state = 'asked'"),
        ),
        Index(
            "uq_ticket_confirmations_digest",
            "tenant_id",
            "token_digest",
            unique=True,
            postgresql_where=sa.text("token_digest IS NOT NULL"),
        ),
        Index("ix_ticket_confirmations_due", "tenant_id", "state", "due_at"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_fk()
    ticket_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    round: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    asked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    asked_by_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    due_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    settled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    settled_by_kind: Mapped[str | None] = mapped_column(String(16), nullable=True)
    settled_by_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    settled_via: Mapped[str | None] = mapped_column(String(16), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: SHA-256 of the one-time token, hex. The token itself is never stored.
    token_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    token_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    token_opened_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


# No staff page shows the rounds; the link page acts on the open one.
table_words.say(
    TicketConfirmation,
    written_by=(
        "dotmac_ticketing.confirmation:ask_confirmation",
        "dotmac_ticketing.confirmation:_settle",
        "dotmac_ticketing.confirmation:_withdraw",
        "dotmac_ticketing.confirmation:open_link",
        "dotmac_kernel.recycle_bin:remove_record",
    ),
    sees=table_words.by_link(
        "the number and kind of the ticket whose fix it is asked to confirm",
        ends="once answered, withdrawn or out of date",
    ),
)


# ── Platform plane ──────────────────────────────────────────────────────────


class PlatformTicket(Base, _TicketColumns, TimestampMixin):
    """A control-plane request for work. No tenant, no RLS (ADR-0023).

    A vendor support desk's ticket about a deployment, a licence delivery or a
    vendor account is a CONTROL-PLANE fact. Giving it a `tenant_id` would assert
    it belongs to one tenant of the product data plane, which is false — and
    minting a sentinel tenant to satisfy the column is the specific dodge
    ADR-0023 rejects.

    Isolation here is the privilege boundary: GRANT to `platform_api` and
    `app_admin`, REVOKE ALL from `app_user`. The kernel's live-catalog gate
    checks that revoke as strictly as it checks an RLS policy on the tenant
    side.
    """

    __tablename__ = "platform_tickets"
    __table_args__ = (
        # Unique control-plane-wide, not per tenant: there is no tenant to scope
        # by, and the vendor genuinely has ONE numbering series.
        UniqueConstraint("number", name="uq_platform_tickets_number"),
        Index("ix_platform_tickets_status", "status"),
        Index("ix_platform_tickets_assignee", "assigned_to_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()

    #: Self-referential merge target. Single-column, because with no tenant
    #: column there is no cross-tenant merge to make unrepresentable.
    merged_into_id: Mapped[UUID | None] = mapped_column(
        Uuid(),
        ForeignKey(f"{SCHEMA}.platform_tickets.id", ondelete="SET NULL"),
        nullable=True,
    )


class PlatformTicketComment(Base, _CommentColumns, TimestampMixin):
    """What was said about a control-plane ticket."""

    __tablename__ = "platform_ticket_comments"
    __table_args__ = (
        Index("ix_platform_ticket_comments_ticket", "ticket_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    ticket_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(f"{SCHEMA}.platform_tickets.id", ondelete="CASCADE"),
        nullable=False,
    )


class PlatformTicketChange(Base, _ChangeColumns):
    """One line of a control-plane ticket's history. Written, never edited.

    Same shape as the tenant line without the tenant column. Platform commands
    that write it do not exist yet; the table is here so the two planes do not
    drift.
    """

    __tablename__ = "platform_ticket_changes"
    __table_args__ = (
        Index(
            "ix_platform_ticket_changes_ticket",
            "ticket_id",
            "effective_at",
            "ticket_version",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    ticket_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(f"{SCHEMA}.platform_tickets.id"),
        nullable=False,
    )


#: The tables held to the tenant contract, in manifest-declaration order.
class TicketFact(Base):
    """One measured moment, written when it happens and never changed. The
    person is who did it then (empty: nobody, or a rule) and the team whose work
    it was then. ``hours``: working hours it was with us; ``waiting_hours``:
    with the customer."""

    __tablename__ = "ticket_facts"
    __table_args__ = (
        Index("ix_ticket_facts_when", "tenant_id", "fact", "at"),
        Index("ix_ticket_facts_of", "tenant_id", "ticket_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    ticket_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    fact: Mapped[str] = mapped_column(String(16), nullable=False)
    at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False)
    person_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    team_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    hours: Mapped[Decimal | None] = mapped_column(sa.Numeric(12, 2), nullable=True)
    waiting_hours: Mapped[Decimal | None] = mapped_column(
        sa.Numeric(12, 2), nullable=True
    )


class TicketCategoryHours(Base):
    """A category's hours from a day on. Added only, except ``told_at``."""

    __tablename__ = "ticket_category_hours"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "category_id"],
            [f"{SCHEMA}.ticket_categories.tenant_id", f"{SCHEMA}.ticket_categories.id"],
            name="fk_ticket_category_hours_category",
            ondelete="CASCADE",
        ),
        Index("ix_ticket_category_hours_of", "tenant_id", "category_id", "from_day"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_fk()
    category_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    from_day: Mapped[date] = mapped_column(sa.Date, nullable=False)
    #: ``None``: for every priority; a priority's own row goes before it
    priority: Mapped[str | None] = mapped_column(String(24))
    #: ``None``: no deadline of this kind
    response_hours: Mapped[int | None] = mapped_column(Integer)
    resolution_hours: Mapped[int | None] = mapped_column(Integer)
    set_by: Mapped[UUID | None] = mapped_column(Uuid())
    set_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: when the deadline clocks were told of it
    told_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


TENANT_TABLES: tuple[str, ...] = (
    "tickets",
    "ticket_comments",
    "ticket_changes",
    "ticket_categories",
    "ticket_category_hours",
    "ticket_complaint_classes",
    "ticket_category_links",
    "ticket_reasons",
    "ticket_settings",
    "ticket_people",
    "ticket_links",
    "ticket_relations",
    "ticket_mentions",
    "ticket_facts",
    "ticket_confirmations",
)
#: The tables held to the platform contract (ADR-0023).
PLATFORM_TABLES: tuple[str, ...] = (
    "platform_tickets",
    "platform_ticket_comments",
    "platform_ticket_changes",
)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        TicketCategory,
        "default_team_id",
        reference(
            "Usual team",
            why="The team a new ticket of this category is given to.",
        ),
    ),
    (
        TicketCategoryHours,
        "set_by",
        reference(
            "Set by",
            why="Who set the hours; empty where none was said.",
        ),
    ),
    (
        TenantTicketChange,
        "actor_id",
        reference(
            "Done by",
            why=(
                "Who made the change; empty when a timer, a rule or an import did, "
                "or as an import brought it."
            ),
        ),
    ),
    (
        TenantTicketChange,
        "item_id",
        reference(
            "Entry changed",
            why="The comment or other entry of the ticket the change is about.",
        ),
    ),
    (
        TenantTicketComment,
        "edited_by_id",
        reference(
            "Edited by",
            why="Who edited the comment last.",
        ),
    ),
    (
        TenantTicketComment,
        "deleted_by_id",
        reference(
            "Deleted by",
            why="Who deleted the comment.",
        ),
    ),
    (
        TicketConfirmation,
        "asked_by_id",
        reference(
            "Asked by",
            why="Who asked for the confirmation; empty when no person did.",
        ),
    ),
    (
        TicketConfirmation,
        "settled_by_id",
        reference(
            "Settled by",
            why="Who settled it; empty when the timer or the ticket's own change did.",
        ),
    ),
    (
        TicketFact,
        "ticket_id",
        reference(
            "Ticket",
            why="The ticket measured.",
        ),
    ),
    (
        TicketFact,
        "person_id",
        reference(
            "Person",
            why=(
                "Whom the fact counts for: who answered or solved it, who had it "
                "when it was handed on, for a conversation also who was rated; "
                "empty for nobody or a rule. A person's own measures count these."
            ),
        ),
    ),
    (
        TicketFact,
        "team_id",
        reference(
            "Team",
            why="The team whose work it was then; figures are counted by it.",
        ),
    ),
    (
        TicketLinkRow,
        "ref_id",
        reference(
            "Linked record",
            why="The linked record, of the kind the link names.",
        ),
    ),
    (
        TicketMention,
        "person_id",
        reference(
            "Person mentioned",
            why="The person named in the comment, who is told.",
        ),
    ),
    (
        TicketMention,
        "team_id",
        reference(
            "Team mentioned",
            why="The team named in the comment.",
        ),
    ),
    (
        TicketRelation,
        "actor_id",
        reference(
            "Made by",
            why="Who related the two tickets; empty when no person did.",
        ),
    ),
    (
        TenantTicket,
        "merged_into_id",
        reference(
            "Folded into",
            why="The ticket this one was folded into.",
        ),
    ),
    (
        TenantTicket,
        "assigned_team_id",
        reference(
            "Team",
            why="The team that has the ticket.",
        ),
    ),
    (
        TenantTicket,
        "opened_by_id",
        reference(
            "Opened by",
            why=(
                "Who opened the ticket, empty for the system; the answer is mailed "
                "to them where they may see it."
            ),
        ),
    ),
    (
        TenantTicket,
        "bin_entry_id",
        reference(
            "Recycle bin entry",
            why="The delete in the recycle bin this ticket waits under.",
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

__all__ = [
    "PLATFORM_TABLES",
    "SCHEMA",
    "TENANT_TABLES",
    "PlatformTicket",
    "PlatformTicketChange",
    "PlatformTicketComment",
    "TicketCategoryHours",
    "TenantTicket",
    "TenantTicketChange",
    "TenantTicketComment",
    "TicketCategory",
    "TicketCategoryLink",
    "TicketComplaintClass",
    "TicketConfirmation",
    "TicketLinkRow",
    "TicketFact",
    "TicketMention",
    "TicketPerson",
    "TicketReason",
    "TicketRelation",
    "TicketSettingsRow",
]


# what a merge and a retiring do with each column that may name a person
says(TicketFact.person_id, ignored("history, kept in the name it was made in"))
says(TicketMention.person_id, ignored("history, kept in the name it was made in"))
says(TicketPerson.person_id, moves("place on a ticket", "false", keeps_one=True))
says(
    TenantTicket.assigned_to_id,
    moves(
        "open ticket given to them", "closed_at IS NULL", in_merge="closed_at IS NULL"
    ),
)
says(
    TenantTicket.requested_by_id,
    moves("open ticket they asked for", "closed_at IS NULL"),
)
