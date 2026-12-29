"""Customer-account persistence contract."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, cast
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import places as _places  # noqa: F401  (declares "place")
from dotmac_kernel import table_words
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Record,
    action,
    choice,
    day,
    described,
    existing,
    flag,
    kept,
    kind,
    link,
    link_outside,
    moment,
    none,
    reference,
    restricted,
    shown_to,
    steps,
    takes_access,
)
from dotmac_kernel.doctype import (
    text as text_field,
)
from dotmac_kernel.history_rights import history_word
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import by_hook, moves, says
from dotmac_kernel.web_surfaces import CUSTOMER, RESELLER
from dotmac_party import models as _party  # noqa: F401  (declares "party")
from sqlalchemy import (
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from dotmac_customers.contracts import (
    AccountStatus,
    CustomerCategory,
    PartyReferenceRole,
    PortalNeed,
    PortalRoleStatus,
)

SCHEMA = module_schema("customers")


@described()
@audited(
    record=False,
    harmless=("account_number",),
    because="Each step writes its own line, with who and why.",
)
class CustomerAccount(Base, TimestampMixin):
    __tablename__ = "customer_accounts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_customer_accounts_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "account_number", name="uq_customer_accounts_tenant_number"
        ),
        Index("ix_customer_accounts_tenant_status", "tenant_id", "status"),
        Index("ix_customer_accounts_party_id", "tenant_id", "party_id"),
        ForeignKeyConstraint(
            ["tenant_id", "party_id"],
            ["parties.tenant_id", "parties.id"],
            ondelete="RESTRICT",
            name="fk_customer_accounts_party_id",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(
            Tenant.__table__.c.id,
            ondelete="CASCADE",
            name="fk_customer_accounts_tenant",
        ),
        nullable=False,
    )
    account_number: Mapped[str] = mapped_column(String(40), nullable=False)
    #: The source they came by, as it was named then; the first one stands.
    came_by: Mapped[str | None] = mapped_column(String(80))
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[AccountStatus] = mapped_column(
        sa.Enum(
            AccountStatus,
            name="ck_customer_accounts_status",
            length=16,
            native_enum=False,
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
            create_constraint=True,
        ),
        nullable=False,
        default=AccountStatus.NEW,
        server_default=AccountStatus.NEW.value,
    )
    #: The person or company. The upgrade fills it for older accounts.
    party_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: Required on a new customer; empty only where an older account said none.
    category: Mapped[CustomerCategory | None] = mapped_column(
        sa.Enum(
            CustomerCategory,
            name="ck_customer_accounts_category",
            length=16,
            native_enum=False,
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
            create_constraint=True,
        ),
        nullable=True,
    )
    #: Set by the upgrade where nothing said whether this is a person.
    kind_to_check: Mapped[bool] = mapped_column(
        sa.Boolean(), nullable=False, default=False, server_default=sa.false()
    )
    customer_since: Mapped[date | None] = mapped_column(
        sa.Date(), nullable=True, server_default=sa.func.current_date()
    )
    #: The day the account was closed; empty while it is not.
    closed_on: Mapped[date | None] = mapped_column(sa.Date(), nullable=True)
    #: Closed because it never had anything; cleared by a reopen.
    closed_unused: Mapped[bool] = mapped_column(
        sa.Boolean(), nullable=False, default=False, server_default=sa.false()
    )
    account_messages: Mapped[bool] = mapped_column(
        sa.Boolean(), nullable=False, default=True, server_default=sa.true()
    )
    general_messages: Mapped[bool] = mapped_column(
        sa.Boolean(), nullable=False, default=True, server_default=sa.true()
    )
    sms_whatsapp: Mapped[bool] = mapped_column(
        sa.Boolean(), nullable=False, default=True, server_default=sa.true()
    )
    push_messages: Mapped[bool] = mapped_column(
        sa.Boolean(), nullable=False, default=True, server_default=sa.true()
    )


@described()
class CustomerProfile(Base, TimestampMixin):
    __tablename__ = "customer_profiles"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_customer_profiles_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "account_id", name="uq_customer_profiles_tenant_account"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            [f"{SCHEMA}.customer_accounts.tenant_id", f"{SCHEMA}.customer_accounts.id"],
            ondelete="CASCADE",
            name="fk_customer_profiles_tenant_account",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(
            Tenant.__table__.c.id,
            ondelete="CASCADE",
            name="fk_customer_profiles_tenant",
        ),
        nullable=False,
    )
    account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    segment: Mapped[str | None] = mapped_column(String(40), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)


@described()
class CustomerPartyReference(Base, TimestampMixin):
    __tablename__ = "customer_party_references"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_customer_party_references_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "account_id",
            "party_system",
            "party_reference",
            "role",
            name="uq_customer_party_references_identity",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            [f"{SCHEMA}.customer_accounts.tenant_id", f"{SCHEMA}.customer_accounts.id"],
            ondelete="CASCADE",
            name="fk_customer_party_references_tenant_account",
        ),
        Index(
            "ix_customer_party_references_tenant_party",
            "tenant_id",
            "party_system",
            "party_reference",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey(
            Tenant.__table__.c.id,
            ondelete="CASCADE",
            name="fk_customer_party_references_tenant",
        ),
        nullable=False,
    )
    account_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    party_system: Mapped[str] = mapped_column(String(80), nullable=False)
    party_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    role: Mapped[PartyReferenceRole] = mapped_column(
        sa.Enum(
            PartyReferenceRole,
            name="ck_customer_party_references_role",
            length=24,
            native_enum=False,
            values_callable=lambda enum_cls: [member.value for member in enum_cls],
            create_constraint=True,
        ),
        nullable=False,
    )


CHANGE = "customers.manage"
_NEW, _ON, _OFF = "new", "active", "suspended"
_BLOCKED, _DISABLED, _CLOSED = "blocked", "disabled", "closed"


def _step(
    code: str,
    label: str,
    froms: tuple[str, ...],
    to: str,
    reason: bool,
    **more: Any,
):
    return action(
        code, label, right=CHANGE, from_states=froms, to=to, reason=reason, **more
    )


CUSTOMER_STEPS = (
    _step(
        "activate",
        "Activate",
        (_NEW,),
        _ON,
        False,
        undone_by="can't be undone, because a customer once active is "
        "suspended or closed instead",
    ),
    takes_access(
        _step(
            "suspend",
            "Suspend",
            (_NEW, _ON),
            _OFF,
            True,
            undone_by="restore",
        )
    ),
    takes_access(
        _step(
            "block",
            "Block",
            (_NEW, _ON),
            _BLOCKED,
            True,
            undone_by="unblock",
        )
    ),
    takes_access(
        _step(
            "disable",
            "Disable",
            (_NEW, _ON, _OFF, _BLOCKED),
            _DISABLED,
            True,
            undone_by="unblock",
        )
    ),
    _step(
        "restore",
        "Restore",
        (_OFF,),
        _ON,
        True,
        undone_by="suspend",
    ),
    _step(
        "unblock",
        "Activate",
        (_BLOCKED, _DISABLED),
        _ON,
        True,
        undone_by="block",
    ),
    takes_access(
        _step(
            "close",
            "Close",
            (_NEW, _ON, _OFF, _BLOCKED, _DISABLED),
            _CLOSED,
            True,
            undone_by="reopen",
        )
    ),
    _step(
        "reopen",
        "Reopen",
        (_CLOSED,),
        _ON,
        True,
        undone_by="close",
    ),
)

#: A job's step (``close_unused``): the right nobody holds, and its code.
CLOSE_UNUSED_RIGHT = "customers.account.close_unused"
CLOSE_UNUSED = "close_unused"
_CLOSE_UNUSED_STEP = action(
    CLOSE_UNUSED,
    "Close an account that never had anything",
    right=CLOSE_UNUSED_RIGHT,
    from_states=(_NEW, _ON, _OFF, _BLOCKED, _DISABLED),
    to=_CLOSED,
    reason=True,
    job_only=True,
    follows=("never_used",),
    undone_by="reopen",
)


def _move(code: str, label: str, froms: tuple[str, ...], to: str):
    """A move the module's own functions make (``service.move_account``): a step
    for the job only, so it is nobody's button."""
    return action(
        code,
        label,
        right=CHANGE,
        from_states=froms,
        to=to,
        job_only=True,
        follows=("account_step",),
        undone_by="can't be undone, because the account is moved on instead",
    )


#: One for each status an account may be moved to, from where ``CUSTOMER_STEPS``
#: allow it. A returning customer also goes from closed to new.
_CUSTOMER_MOVES = (
    _move("set_active", "Set active", (_NEW, _OFF, _BLOCKED, _DISABLED), _ON),
    takes_access(_move("set_suspended", "Set suspended", (_NEW, _ON), _OFF)),
    takes_access(_move("set_blocked", "Set blocked", (_NEW, _ON), _BLOCKED)),
    takes_access(
        _move("set_disabled", "Set disabled", (_NEW, _ON, _OFF, _BLOCKED), _DISABLED)
    ),
    takes_access(
        _move(
            "set_closed",
            "Set closed",
            (_NEW, _ON, _OFF, _BLOCKED, _DISABLED),
            _CLOSED,
        )
    ),
    _move("set_reopened", "Set reopened", (_CLOSED,), _ON),
    _move("set_returned", "Set returned", (_CLOSED,), _NEW),
)

existing(
    CustomerAccount,
    kind(
        "customer",
        "Customer",
        read="customers.read",
        change=CHANGE,
        lifecycle=steps(
            "status",
            start=_NEW,
            actions=(*CUSTOMER_STEPS, _CLOSE_UNUSED_STEP, *_CUSTOMER_MOVES),
            # a holder's account may be opened already active
            may_start=(_ON,),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="account_number",
        shown=(
            # their own details; never category, notes or why anything was done
            shown_to(
                CUSTOMER,
                fields=(
                    "display_name",
                    "account_number",
                    "status",
                    "customer_since",
                    "reach_phone",
                    "reach_email",
                    "reach_place",
                ),
                account="id",
                needs="requests",
                area="me",
            ),
            shown_to(
                RESELLER,
                fields=(
                    "display_name",
                    "account_number",
                    "status",
                    "reach_phone",
                    "reach_email",
                    "reach_place",
                ),
                account="id",
                named="My customers",
            ),
        ),
        ends=kept("A customer is closed, never removed."),
        made_by=("customers.list.create", "dotmac_customers.service:create_account"),
    ),
    account_number=text_field("Customer number", 40, fixed=True),
    # said so that a record naming the same person can be theirs (``named_by``)
    party_id=link_outside(
        "kernel",
        "party",
        "Person or company",
        prerequisite="party_person_catalog.v1",
        uses=Use.FILE,
    ),
    display_name=text_field("Name", 200),
    status=choice("Status", AccountStatus, default=AccountStatus.NEW),
    category=choice("Category", CustomerCategory),
    customer_since=day("Customer since"),
    closed_on=day("Customer until"),
    account_messages=flag("Account messages", True),
    general_messages=flag("General messages", True),
    sms_whatsapp=flag("SMS and WhatsApp", True),
    push_messages=flag("Push", True),
)


def _party_link(label: str):
    return link_outside(
        "kernel", "party", label, prerequisite="party_person_catalog.v1"
    )


# Shown on the customer list and page; written by the two functions only.
table_words.say(
    CustomerProfile,
    read=("customers.read",),
    written_by=("dotmac_customers.service:set_profile",),
    sees=table_words.STAFF,
)
# The search and the list's holder come from it.
table_words.say(
    CustomerPartyReference,
    read=("customers.read",),
    written_by=("dotmac_customers.service:link_party_reference",),
    sees=table_words.STAFF,
)


class CustomerContact(Record):
    """Someone we call or write to for a customer. Phone and e-mail are the
    person's own contact ways in Party."""

    __tablename__ = "customer_contacts"
    __kind__ = kind(
        "customer_contact",
        "Contact",
        read="customers.read",
        change=CHANGE,
        lifecycle=none("active or ended"),
        sees=THROUGH_PARENT,
        parent="account_id",
        other_end="party_id",
        title="role_or_function",
        ends="active",
        made_by=("customers.list.create", "customers.contact.create"),
    )
    __table_args__ = ({"schema": SCHEMA},)

    account_id: Mapped[UUID] = link("customer", "Customer")
    party_id: Mapped[UUID] = _party_link("Person")
    role_or_function: Mapped[str | None] = text_field("Relationship or function", 120)
    emergency: Mapped[bool] = flag("For emergencies", False)
    may_act: Mapped[bool] = flag("May act for the customer", False)
    notes: Mapped[str | None] = restricted(text_field("Notes"), CHANGE)
    active: Mapped[bool] = flag("Active", True)


class ContactMark(Record):
    """A contact gets one kind of message only with a confirmed mark for
    exactly that kind."""

    __tablename__ = "customer_contact_marks"
    __kind__ = kind(
        "contact_mark",
        "Contact mark",
        read="customers.read",
        change=CHANGE,
        lifecycle=none("confirmed or not"),
        sees=THROUGH_PARENT,
        parent="contact_id",
        title="mark",
        ends=kept("Consent for one kind of message."),
        made_by=("customers.contact.mark_on",),
    )
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "contact_id", "mark", name="uq_contact_marks_once"
        ),
        {"schema": SCHEMA},
    )

    contact_id: Mapped[UUID] = link("customer_contact", "Contact")
    mark: Mapped[str] = text_field("Kind of message", 40)
    #: Empty: stopped until confirmed again.
    confirmed_at: Mapped[datetime | None] = moment("Confirmed")
    confirmed_by: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)


class CustomerAddress(Record):
    """An address of one customer, for good. The area is picked from Place;
    town, local government and state follow from it."""

    __tablename__ = "customer_addresses"
    __kind__ = kind(
        "address",
        "Address",
        read="customers.read",
        change=CHANGE,
        lifecycle=none("in use or closed"),
        sees=THROUGH_PARENT,
        parent="account_id",
        title="street",
        shown=(
            shown_to(
                CUSTOMER,
                fields=("house_number", "street", "postcode"),
                account="account_id",
                # picked in the change request form: the same need
                needs="requests",
                area="me",
            ),
        ),
        ends=kept("An address of one customer, for good."),
        made_by=(
            "customers.list.create",
            "customers.address.create",
            "service_changes.addresses",
            "dotmac_customers.addresses:add_address",
        ),
    )
    __table_args__ = (
        Index(
            "uq_customer_addresses_main",
            "tenant_id",
            "account_id",
            "use_code",
            unique=True,
            postgresql_where=sa.text("main AND in_use"),
            sqlite_where=sa.text("main AND in_use"),
        ),
        sa.CheckConstraint(
            "(latitude IS NULL) = (longitude IS NULL) AND "
            "(latitude IS NULL OR latitude BETWEEN -90 AND 90) AND "
            "(longitude IS NULL OR longitude BETWEEN -180 AND 180)",
            name="ck_customer_addresses_pin",
        ),
        {"schema": SCHEMA},
    )

    account_id: Mapped[UUID] = link("customer", "Customer")
    use_code: Mapped[str] = text_field("Used for", 24)
    main: Mapped[bool] = flag("Main one", False)
    label: Mapped[str | None] = text_field("Label", 80)
    area_id: Mapped[UUID] = link_outside(
        "kernel", "place", "Area", prerequisite="places.v1"
    )
    area_checked_at: Mapped[datetime | None] = moment("Area checked")
    area_checked_by: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    house_number: Mapped[str | None] = text_field("House number", 40)
    street: Mapped[str] = text_field("Street", 200)
    directions: Mapped[str | None] = text_field("Directions", 400)
    postcode: Mapped[str | None] = text_field("Postcode", 20)
    latitude: Mapped[Decimal | None] = mapped_column(sa.Numeric(9, 6))
    longitude: Mapped[Decimal | None] = mapped_column(sa.Numeric(9, 6))
    old_address: Mapped[str | None] = text_field("Old address")
    in_use: Mapped[bool] = flag("In use", True)


class PortalRole(Record):
    """That a person of a company may see one thing of one of its accounts in
    the portal. Given and ended by staff, never deleted."""

    __tablename__ = "customer_portal_roles"
    __kind__ = kind(
        "portal_role",
        "Portal access",
        read="customers.portal_role.read",
        change="customers.portal_role.give",
        lifecycle=steps(
            "status",
            start="active",
            actions=(
                takes_access(
                    action(
                        "end",
                        "End",
                        right="customers.portal_role.give",
                        from_states=("active",),
                        to="ended",
                        reason=True,
                        undone_by="can't be undone, because access that ended is given again "
                        "as new",
                        # what else ends it: `contacts.end_roles`
                        follows=(
                            "contact_ended",
                            "persons_merged",
                            "account_closed",
                            "sign_in_withdrawn",
                        ),
                    )
                ),
                takes_access(
                    action(
                        "stop_sign_in",
                        "Stop this sign-in",
                        right="customers.account.signin",
                        from_states=("active", "ended"),
                        to="",
                        reason=True,
                        undone_by=(
                            "can't be undone, because a sign-in that was stopped "
                            "is given again, not restored"
                        ),
                    )
                ),
            ),
        ),
        sees=THROUGH_PARENT,
        parent="account_id",
        title="role",
        never_from_file="It lets a person into an account in the portal.",
        ends=kept("Portal access is ended; who had it stays."),
    )
    __table_args__ = (
        Index(
            "uq_customer_portal_roles_once",
            "tenant_id",
            "account_id",
            "person_party_id",
            "role",
            unique=True,
            postgresql_where=sa.text("status = 'active'"),
            sqlite_where=sa.text("status = 'active'"),
        ),
        Index("ix_customer_portal_roles_person", "tenant_id", "person_party_id"),
        {"schema": SCHEMA},
    )

    account_id: Mapped[UUID] = link(
        "customer", "Customer", uses=Use.LIST | Use.CREATE | Use.FILTER
    )
    person_party_id: Mapped[UUID] = link_outside(
        "kernel",
        "party",
        "Person",
        prerequisite="party_person_catalog.v1",
        uses=Use.LIST | Use.CREATE | Use.FILTER,
    )
    role: Mapped[str] = choice("May see", PortalNeed, uses=Use.LIST | Use.CREATE)
    status: Mapped[str] = choice(
        "Status",
        PortalRoleStatus,
        default=PortalRoleStatus.ACTIVE,
        uses=Use.LIST | Use.FILTER,
    )
    ended_at: Mapped[datetime | None] = moment("Ended", uses=Use.LIST)
    ended_by: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    ended_why: Mapped[str | None] = text_field("Why ended", 500, uses=Use.LIST)


TENANT_TABLES: tuple[str, ...] = (
    "customer_accounts",
    "customer_profiles",
    "customer_party_references",
    "customer_contacts",
    "customer_contact_marks",
    "customer_addresses",
    "customer_legal_versions",
    "customer_legal_acceptances",
    "customer_portal_roles",
    "customer_retention_reasons",
    "customer_retention_outcomes",
    "customer_retention_cases",
    "customer_retention_contacts",
    "customer_risks",
    "customer_offline",
    "customer_offline_messages",
    "customer_pays_for",
    "customer_paying_for",
    "customer_place_changes",
    "customer_name_changes",
    "customer_deletion_requests",
)
_TABLE_BY_NAME: dict[str, sa.Table] = {
    model.__tablename__: cast(sa.Table, model.__table__)
    for model in (
        CustomerAccount,
        CustomerProfile,
        CustomerPartyReference,
        CustomerContact,
        ContactMark,
        CustomerAddress,
        PortalRole,
    )
}


def metadata_table(table_name: str) -> sa.Table:
    return _TABLE_BY_NAME[table_name]


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        CustomerAddress,
        "area_checked_by",
        reference(
            "Area checked by",
            why=(
                "Who confirmed the area of the address; empty where nobody has "
                "checked it."
            ),
        ),
    ),
    (
        ContactMark,
        "confirmed_by",
        reference(
            "Confirmed by",
            why=(
                "Who confirmed the contact for this kind of message, staff or the "
                "customer; emptied with it."
            ),
        ),
    ),
    (
        PortalRole,
        "ended_by",
        reference(
            "Ended by",
            why=(
                "Who ended the access, by hand or by what closed or changed the "
                "account."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

__all__ = [
    "SCHEMA",
    "TENANT_TABLES",
    "CUSTOMER_STEPS",
    "ContactMark",
    "CustomerAccount",
    "CustomerAddress",
    "CustomerContact",
    "CustomerPartyReference",
    "CustomerProfile",
    "PortalRole",
    "metadata_table",
]


history_word("customer_account", "customer")


# who these name when two are put together or one is retired (party_held)
says(CustomerAccount.party_id, moves("customer", "status <> 'closed'"))
says(CustomerContact.party_id, moves("customer contact", "active"))
# the account holds while it is not closed; this row never does
says(CustomerPartyReference.party_reference, by_hook("customer", "false"))
says(PortalRole.person_party_id, by_hook("portal right", "status = 'active'"))
