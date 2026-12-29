"""Contacts and addresses of customers: lists and forms drawn from declarations.

Each form calls this module's own command, so there is one road and its rules
hold. ``CUSTOMER_DATA`` is what a contact or address is seen through.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict
from decimal import Decimal, InvalidOperation
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.dataset_query import (
    QueryJoin,
    asc,
    computed,
    equals,
    field,
    query_dataset,
    search,
)
from dotmac_kernel.datasets import ColumnType, ShownTo, Use
from dotmac_kernel.doctype import kind_of
from dotmac_kernel.lists import ActionField, ActionRefused, ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.places import Level, Place
from dotmac_kernel.record_kind import action, form, record_kind
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import CUSTOMER
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_party import (
    NewPerson,
    PartyChangeRefused,
    PartyInvariantError,
    PartyNotFound,
    PossibleDouble,
    Reach,
    Through,
    change_kind,
    change_way,
    opening_rights,
    rename_person,
    ways_seen,
)
from fastapi import APIRouter

from dotmac_customers import addresses, contacts, invite, place_changes, points
from dotmac_customers.contracts import Conflict, NotFound
from dotmac_customers.models import CustomerAccount, CustomerAddress, CustomerContact
from dotmac_customers.openers import CONTACT_OPENER, CUSTOMER_OPENER

READ: Final = "customers.read"
MANAGE: Final = "customers.manage"
_ACCOUNTS: Final = "customers.customer"

CUSTOMER_DATA: Final = query_dataset(
    code=_ACCOUNTS,
    label="Customers",
    permission=READ,
    model=CustomerAccount,
    organisation=CustomerAccount.tenant_id,
    key="id",
    every_reader_sees_all=True,
    fields=(
        field("id", CustomerAccount.id, "Id"),
        field(
            "account_number",
            CustomerAccount.account_number,
            "Customer number",
            label_id="customer_accounts.account_number",
            private=False,
            uses=Use.LIST | Use.SEARCH,
        ),
        field(
            "display_name",
            CustomerAccount.display_name,
            "Name",
            label_id="customer_accounts.display_name",
            uses=Use.LIST | Use.SEARCH,
        ),
        field(
            "party_type",
            Party.party_type,
            "Person or company",
            label_id="customers.pages.party_type",
            type=ColumnType.CHOICE,
            choices=(
                ("person", T("customers.kind.person", "Person")),
                ("organization", T("customers.kind.company", "Company")),
            ),
            uses=Use.LIST | Use.FILTER,
        ),
        field(
            "kind_to_check",
            CustomerAccount.kind_to_check,
            "To check",
            label_id="customers.pages.kind_to_check",
            type=ColumnType.BOOLEAN,
            choices=(
                ("true", T("customers.yes", "Yes")),
                ("false", T("customers.no", "No")),
            ),
            uses=Use.LIST | Use.FILTER,
        ),
    ),
    joins=(
        QueryJoin(
            Party,
            sa.and_(
                Party.tenant_id == CustomerAccount.tenant_id,
                Party.id == CustomerAccount.party_id,
            ),
        ),
    ),
    filters=(
        search("q", "display_name", "account_number"),
        equals("party_type"),
        equals("kind_to_check"),
    ),
    order=(asc("display_name"), asc("id")),
    title=("display_name",),
)

_YES_NO: Final = (
    ("true", T("customers.yes", "Yes")),
    ("false", T("customers.no", "No")),
)


def _flag(name: str, expression: Any, label: str) -> Any:
    return field(
        name,
        expression,
        label,
        label_id=f"customers.pages.{name}",
        type=ColumnType.BOOLEAN,
        choices=_YES_NO,
        uses=Use.LIST | Use.FILTER,
    )


#: Given to a customer too, of their own rows only.
_MINE: Final = frozenset({CUSTOMER})


def _text(
    name: str,
    expression: Any,
    label: str,
    uses: Use = Use.LIST,
    to: frozenset[str] = frozenset(),
) -> Any:
    return field(
        name,
        expression,
        label,
        label_id=f"customers.pages.{name}",
        uses=uses,
        to=to,
    )


def _place_text(name: str, expression: Any, label: str, uses: Use) -> Any:
    return field(name, expression, label, label_id=f"places.{name}", uses=uses)


def _account(expression: Any) -> Any:
    return field(
        "account_id",
        expression,
        "Customer",
        label_id="customers.pages.account_id",
        record=_ACCOUNTS,
        uses=Use.LIST | Use.FILTER,
    )


#: Local governments and areas to pick an address's area from.
PLACE_DATA: Final = query_dataset(
    code="customers.place",
    label="Areas",
    permission=READ,
    model=Place,
    organisation=Place.tenant_id,
    key="id",
    every_reader_sees_all=True,
    fields=(
        field("id", Place.id, "Id"),
        _place_text("name", Place.name, "Name", Use.LIST | Use.SEARCH),
        _place_text("city", Place.city, "City", Use.LIST | Use.SEARCH),
    ),
    filters=(search("q", "name", "city"),),
    order=(asc("name"), asc("id")),
    title=("name", "city"),
    offered=sa.and_(
        Place.active.is_(True),
        Place.level.in_((Level.LOCAL_GOVERNMENT, Level.AREA)),
    ),
)

_CONTACT_DATA: Final = query_dataset(
    code="customers.contact",
    label="Contacts",
    permission=READ,
    model=CustomerContact,
    organisation=CustomerContact.tenant_id,
    key="id",
    every_reader_sees_all=True,
    joins=(
        QueryJoin(
            Party,
            sa.and_(
                Party.tenant_id == CustomerContact.tenant_id,
                Party.id == CustomerContact.party_id,
            ),
        ),
    ),
    fields=(
        field("id", CustomerContact.id, "Id"),
        _account(CustomerContact.account_id),
        field(
            "party_id",
            CustomerContact.party_id,
            "Contact record",
            label_id="customers.pages.party_id",
            record="party.party",
            panel="Contact for",
            uses=Use.PICK | Use.FILTER,
        ),
        _text("person", Party.display_name, "Person", Use.LIST | Use.SEARCH),
        _text("role_or_function", CustomerContact.role_or_function, "Relationship"),
        _flag("emergency", CustomerContact.emergency, "For emergencies"),
        _flag("may_act", CustomerContact.may_act, "May act for the customer"),
        _flag("active", CustomerContact.active, "Active"),
        # as on the record itself: only who may change customers sees notes
        field(
            "notes",
            CustomerContact.notes,
            "Notes",
            label_id="customers.pages.notes",
            uses=Use.PICK,
            permission="customers.manage",
        ),
    ),
    computed=(
        computed(
            "portal_invite",
            "Portal invitation",
            invite.waiting,
            label_id="customers.pages.portal_invite",
            uses=Use.LIST,
        ),
    ),
    filters=(
        search("q", "person"),
        equals("account_id"),
        equals("party_id"),
        equals("emergency"),
        equals("may_act"),
        equals("active"),
    ),
    order=(asc("account_id"), asc("id")),
    title=("person",),
)


def _pins(db: Any, scope: Any, ids: Any) -> Any:
    return db.execute(
        sa.select(
            CustomerAddress.id, CustomerAddress.latitude, CustomerAddress.longitude
        ).where(
            CustomerAddress.tenant_id == scope.tenant_id,
            CustomerAddress.id.in_(ids),
            CustomerAddress.latitude.is_not(None),
        )
    ).all()


def _pin(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    return {row_id: f"{lat}, {lon}" for row_id, lat, lon in _pins(db, scope, ids)}


def _coverage(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """What whoever knows the network says of each pin; nothing where no module
    answers."""
    try:
        answerers = active_contributions(points.COVERAGE_POINT)
    except ContributionError:
        return {}
    out: dict[Any, str] = {}
    for row_id, lat, lon in _pins(db, scope, ids) if answerers else ():
        out[row_id] = str(
            answerers[0].target.answer(db, scope, lat, lon)  # type: ignore[attr-defined]
        )
    return out


def _waiting(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """So that who saved a change that waits doesn't take the old address for
    the save having failed."""
    model = place_changes.CustomerPlaceChange
    found = db.scalars(
        sa.select(model.address_id).where(
            model.tenant_id == scope.tenant_id,
            model.address_id.in_(ids),
            model.status == place_changes.PlaceState.PROPOSED,
        )
    )
    return dict.fromkeys(found, "A change waits to be accepted")


_ADDRESS_DATA: Final = query_dataset(
    code="customers.address",
    label="Addresses",
    permission=READ,
    model=CustomerAddress,
    organisation=CustomerAddress.tenant_id,
    key="id",
    every_reader_sees_all=True,
    joins=(
        QueryJoin(
            Place,
            sa.and_(
                Place.tenant_id == CustomerAddress.tenant_id,
                Place.id == CustomerAddress.area_id,
            ),
        ),
    ),
    # A customer sees their own addresses in use, to choose one.
    shown_to=(
        ShownTo(
            CUSTOMER,
            kind_of(CustomerAddress.__table__).audience_right(CUSTOMER),  # type: ignore[union-attr, arg-type]
            CustomerAddress.account_id,
            only=(CustomerAddress.in_use.is_(True),),
        ),
    ),
    fields=(
        field("id", CustomerAddress.id, "Id"),
        _account(CustomerAddress.account_id),
        _text("use_code", CustomerAddress.use_code, "Used for", Use.LIST | Use.FILTER),
        _flag("main", CustomerAddress.main, "Main one"),
        _text("label", CustomerAddress.label, "Label"),
        # what a customer reads: exactly these three, as the definition says
        _text("house_number", CustomerAddress.house_number, "House number", to=_MINE),
        _text(
            "street",
            CustomerAddress.street,
            "Street",
            Use.LIST | Use.SEARCH,
            to=_MINE,
        ),
        _text("area", Place.name, "Area"),
        _text("postcode", CustomerAddress.postcode, "Postcode", to=_MINE),
        _text("directions", CustomerAddress.directions, "Directions", Use.PICK),
        _flag("in_use", CustomerAddress.in_use, "In use"),
    ),
    computed=(
        computed(
            "map_point",
            "On the map",
            _pin,
            label_id="customers.pages.map_point",
            uses=Use.LIST,
        ),
        computed(
            "coverage",
            "Coverage",
            _coverage,
            label_id="customers.pages.coverage",
            uses=Use.LIST,
        ),
        computed(
            "change_waiting",
            "Change of place",
            _waiting,
            label_id="customers.pages.change_waiting",
            uses=Use.LIST,
        ),
    ),
    filters=(
        search("q", "street"),
        equals("account_id"),
        equals("use_code"),
        equals("main"),
        equals("in_use"),
    ),
    order=(asc("account_id"), asc("id")),
    title=("house_number", "street", "area"),
)

_GONE = T("customers.pages.gone", "This record was not found")
_REFUSED = T("customers.pages.refused", "This is not possible")
_DOUBLE = T(
    "customers.pages.double",
    "This may already exist; pick the person or tick Not a double",
)
_RIGHTS = T("customers.pages.rights", "Your rights do not cover every record of these")
_INVALID = T("customers.pages.invalid", "That value is not valid")
_WORDS_REFUSED: Final = (_GONE, _REFUSED, _DOUBLE, _RIGHTS, _INVALID)


def _refusing(run: Any) -> Any:
    """A command's refusals as the declared words of a form."""
    try:
        return run()
    except (NotFound, PartyNotFound):
        raise ActionRefused(_GONE) from None
    except PossibleDouble:
        raise ActionRefused(_DOUBLE) from None
    except PartyChangeRefused:
        raise ActionRefused(_RIGHTS) from None
    except (PartyInvariantError, ValueError):
        raise ActionRefused(_INVALID) from None
    except Conflict:
        raise ActionRefused(_REFUSED) from None


def _common(ctx: ListContext) -> dict[str, Any]:
    return {
        "scope": TenantScope(ctx.tenant_id),
        "actor": UUID(ctx.actor_id),
    }


def _ask(name: str, label: str, kind: str = "text", **more: Any) -> ActionField:
    return ActionField(name, T(f"customers.pages.{name}", label), kind, **more)


def _said(values: Mapping[str, Any], name: str) -> str | None:
    return (str(values.get(name) or "")).strip() or None


# ---------------------------------------------------------------- contacts


def _add_contact(ctx: ListContext, values: Mapping[str, Any]) -> UUID:
    person: UUID | NewPerson
    if values.get("existing"):
        person = UUID(str(values["existing"]))
    else:
        person = NewPerson(
            _said(values, "first_name") or "",
            _said(values, "last_name") or "",
            reach=tuple(
                Reach(channel, value)
                for channel in ("phone", "email")
                if (value := _said(values, channel))
            ),
            confirmed_new=bool(values.get("confirmed_new")),
        )
    made = _refusing(
        lambda: contacts.add_contact(
            ctx.db,
            can=ctx.can,
            account_id=UUID(str(values["customer"])),
            person=person,
            role_or_function=_said(values, "relationship"),
            emergency=bool(values.get("for_emergencies")),
            notes=_said(values, "remarks"),
            **_common(ctx),
        )
    )
    return made.id


def _change_contact(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    named = {
        "relationship": "role_or_function",
        "for_emergencies": "emergency",
        "remarks": "notes",
        "can_act": "may_act",
    }
    changed = {
        column: _said(values, name) if isinstance(values[name], str) else values[name]
        for name, column in named.items()
        if name in values
    }
    _refusing(
        lambda: contacts.change_contact(
            ctx.db, contact_id=record_id, values=changed, **_common(ctx)
        )
    )


def _rename(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    contact = ctx.db.get(CustomerContact, record_id)
    if contact is None or contact.tenant_id != ctx.tenant_id:
        raise ActionRefused(_GONE)
    _refusing(
        lambda: rename_person(
            ctx.db,
            can=ctx.can,
            through=Through(CONTACT_OPENER.code, record_id),
            party_id=contact.party_id,
            first_name=_said(values, "first_name") or "",
            last_name=_said(values, "last_name") or "",
            **_common(ctx),
        )
    )


def _ways(
    channel: str, party_id: UUID, ctx: ListContext, value: str, through: Through
) -> None:
    _refusing(
        lambda: change_way(
            ctx.db,
            can=ctx.can,
            through=through,
            party_id=party_id,
            channel=channel,
            value=value,
            **_common(ctx),
        )
    )


def _own_contact(ctx: ListContext, record_id: UUID) -> CustomerContact:
    contact = ctx.db.get(CustomerContact, record_id)
    if contact is None or contact.tenant_id != ctx.tenant_id:
        raise ActionRefused(_GONE)
    return contact


def _own_account(ctx: ListContext, record_id: UUID) -> CustomerAccount:
    account = ctx.db.get(CustomerAccount, record_id)
    if account is None or account.tenant_id != ctx.tenant_id:
        raise ActionRefused(_GONE)
    if account.party_id is None:
        raise ActionRefused(_REFUSED)
    return account


def _change_way(channel: str, holder: Any, opener: str) -> Any:
    def run(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        row = holder(ctx, record_id)
        value = _said(values, "new_value")
        if value is None:
            raise ActionRefused(_INVALID)
        _ways(channel, row.party_id, ctx, value, Through(opener, record_id))

    return run


def _way_covers(channel: str, holder: Any) -> Any:
    """The values the change would choose among: a colleague changing one
    refuses the older form."""

    def covers(ctx: ListContext, record_id: UUID) -> Mapping[str, str]:
        try:
            party_id = holder(ctx, record_id).party_id
        except ActionRefused:
            return {}
        ways = ways_seen(ctx.tenant_id).subquery()
        points = ctx.db.execute(
            sa.select(ways.c.id, ways.c.main, ways.c.value)
            .where(ways.c.party_id == party_id, ways.c.channel == channel)
            .order_by(ways.c.id)
        ).all()
        return {str(point.id): f"{point.main}:{point.value}" for point in points}

    return covers


def _way_actions(holder: Any, opener: str) -> tuple[Any, ...]:
    return tuple(
        action(
            f"change_{channel}",
            T(f"customers.pages.change_{channel}", label),
            MANAGE,
            _change_way(channel, holder, opener),
            ask=(_ask("new_value", "New value", required=True),),
            covers=_way_covers(channel, holder),
            confirm=T(
                f"customers.pages.change_{channel}.confirm",
                "Marks of contacts with the old value stop",
            ),
            refusals=_WORDS_REFUSED,
        )
        for channel, label in (("phone", "Change phone"), ("email", "Change e-mail"))
    )


def _set_kind(company: bool) -> Any:
    def run(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        account = _own_account(ctx, record_id)
        _refusing(
            lambda: change_kind(
                ctx.db,
                can=ctx.can,
                through=Through(CUSTOMER_OPENER.code, record_id),
                party_id=account.party_id,
                company=company,
                **_common(ctx),
            )
        )
        account.kind_to_check = False
        ctx.db.flush()

    return run


def _kind_action(code: str, label: str, company: bool) -> Any:
    return action(
        code,
        T(f"customers.pages.{code}", label),
        MANAGE,
        _set_kind(company),
        confirm=T(f"customers.pages.{code}.confirm", f"{label}?"),
        refusals=_WORDS_REFUSED,
    )


def _active(active: bool) -> Any:
    def run(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        _refusing(
            lambda: contacts.set_active(
                ctx.db, contact_id=record_id, active=active, **_common(ctx)
            )
        )

    return run


def _marks(ctx: ListContext) -> tuple[tuple[str, T], ...]:
    return tuple(
        (code, T(f"customers.mark.{code}", kind.label))  # type: ignore[attr-defined]
        for code, kind in points.by_code(points.MARKS_POINT).items()
    )


def _mark(on: bool) -> Any:
    def run(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        _refusing(
            lambda: contacts.set_mark(
                ctx.db,
                contact_id=record_id,
                mark=str(values["mark"]),
                on=on,
                **_common(ctx),
            )
        )

    return run


def _mark_action(code: str, label: str, on: bool) -> Any:
    return action(
        code,
        T(f"customers.pages.{code}", label),
        MANAGE,
        _mark(on),
        ask=(_ask("mark", "Kind of message", "select", options=_marks, required=True),),
        confirm=T(f"customers.pages.{code}.confirm", f"{label}?"),
        refusals=_WORDS_REFUSED,
    )


_PERSON_NAMES: Final = (
    _ask("first_name", "First name"),
    _ask("last_name", "Last name"),
)

_invite_rights = rights_where_installed(invite.MANAGE_USERS)


def _contact_rights() -> set[str]:
    """What the contact's forms ask: who may be a double, and whether whoever
    invites may also open a closed sign-in."""
    return opening_rights() | set(_invite_rights())


CONTACTS: Final = record_kind(
    _CONTACT_DATA,
    name=T("customers.contact.one", "Contact"),
    heading=T("customers.contact.many", "Contacts"),
    address="/customers/contacts",
    create=form(
        MANAGE,
        _add_contact,
        ask=(
            _ask("customer", "Customer", "record", record=_ACCOUNTS, required=True),
            _ask("existing", "Existing person", "record", record="party.party"),
            *_PERSON_NAMES,
            _ask("phone", "Phone"),
            _ask("email", "E-mail"),
            _ask("relationship", "Relationship or function"),
            _ask("for_emergencies", "For emergencies", "checkbox"),
            _ask("remarks", "Notes", "textarea"),
            _ask("confirmed_new", "Not a double", "checkbox"),
        ),
        refusals=_WORDS_REFUSED,
    ),
    # doubles, and changes of a person who is also something else (D-1456)
    asks_rights=_contact_rights,
    change=form(
        MANAGE,
        _change_contact,
        ask=(
            _ask("relationship", "Relationship or function"),
            _ask("for_emergencies", "For emergencies", "checkbox"),
            _ask("can_act", "May act for the customer", "checkbox"),
            _ask("remarks", "Notes", "textarea"),
        ),
        now=lambda ctx, record_id: _contact_now(ctx, record_id),
        refusals=_WORDS_REFUSED,
    ),
    actions=(
        action(
            "rename",
            T("customers.pages.rename", "Rename person"),
            MANAGE,
            _rename,
            ask=_PERSON_NAMES,
            confirm=T("customers.pages.rename.confirm", "Rename this person?"),
            refusals=_WORDS_REFUSED,
        ),
        action(
            "end",
            T("customers.pages.end", "End"),
            MANAGE,
            _active(False),
            confirm=T("customers.pages.end.confirm", "All marks of this contact stop"),
            refusals=_WORDS_REFUSED,
        ),
        action(
            "bring_back",
            T("customers.pages.bring_back", "Bring back"),
            MANAGE,
            _active(True),
            confirm=T("customers.pages.bring_back.confirm", "Bring this contact back?"),
            refusals=_WORDS_REFUSED,
        ),
        action(
            "invite",
            T("customers.pages.invite", "Invite to the portal"),
            "customers.account.signin",
            invite.invite,
            confirm=T(
                "customers.pages.invite.confirm",
                "Invite this person to sign in? Where they have not confirmed the "
                "address, a link to confirm it goes there first and no sign-in is "
                "made until they do. They are asked for the customer number: give it "
                "by phone if they have no invoice yet. A withdrawn sign-in is opened "
                "again.",
            ),
            refusals=invite.REFUSALS,
            shows_once=True,
        ),
        action(
            "take_back_question",
            T("customers.pages.take_back", "Take back the question"),
            "customers.account.signin",
            invite.take_back_contact,
            confirm=T(
                "customers.pages.take_back.confirm",
                "The link sent to confirm the address stops working.",
            ),
            refusals=invite.REFUSALS,
        ),
        _mark_action("mark_on", "Confirm a mark", True),
        _mark_action("mark_off", "Take a mark away", False),
        *_way_actions(_own_contact, CONTACT_OPENER.code),
    ),
    unindexed_rows=10_000,
)


def _contact_now(ctx: ListContext, record_id: UUID) -> dict[str, str]:
    row = ctx.db.get(CustomerContact, UUID(str(record_id)))
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(_GONE)
    return {
        "relationship": row.role_or_function or "",
        "for_emergencies": "1" if row.emergency else "",
        "can_act": "1" if row.may_act else "",
        "remarks": row.notes or "",
    }


# ---------------------------------------------------------------- addresses


def _uses(ctx: ListContext) -> tuple[tuple[str, T], ...]:
    return tuple(
        (code, T(f"customers.address_use.{code}", use.label))  # type: ignore[attr-defined]
        for code, use in points.by_code(points.ADDRESS_USES_POINT).items()
    )


def _values(values: Mapping[str, Any]) -> addresses.AddressValues:
    return addresses.AddressValues(
        area_id=UUID(str(values["place"])),
        street=_said(values, "road") or "",
        label=_said(values, "called"),
        house_number=_said(values, "number_on_road"),
        directions=_said(values, "how_to_find"),
        postcode=_said(values, "post_code"),
    )


def _add_address(ctx: ListContext, values: Mapping[str, Any]) -> UUID:
    made = _refusing(
        lambda: addresses.add_address(
            ctx.db,
            account_id=UUID(str(values["customer"])),
            use_code=str(values["use"]),
            values=_values(values),
            **_common(ctx),
        )
    )
    return made.id


def _address_now(ctx: ListContext, record_id: UUID) -> dict[str, str]:
    row = ctx.db.get(CustomerAddress, UUID(str(record_id)))
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(_GONE)
    return {
        "place": str(row.area_id),
        "road": row.street,
        "called": row.label or "",
        "number_on_road": row.house_number or "",
        "how_to_find": row.directions or "",
        "post_code": row.postcode or "",
    }


def _change_address(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    # only what was touched arrives; the rest is read back from the record
    now = _address_now(ctx, record_id)
    changed = _values({**now, **values})
    if place_changes.waits(ctx.db, ctx.tenant_id, place_changes.STAFF_SOURCE):
        _refusing(
            lambda: place_changes.propose_by_staff(
                ctx.db,
                ctx.tenant_id,
                UUID(ctx.actor_id),
                record_id,
                **asdict(changed),
            )
        )
        return
    _refusing(
        lambda: addresses.change_address(
            ctx.db, address_id=record_id, values=changed, **_common(ctx)
        )
    )


def _main(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _refusing(lambda: addresses.make_main(ctx.db, address_id=record_id, **_common(ctx)))


def _in_use(in_use: bool) -> Any:
    def run(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        _refusing(
            lambda: addresses.set_in_use(
                ctx.db, address_id=record_id, in_use=in_use, **_common(ctx)
            )
        )

    return run


def _set_pin(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Typed coordinates, or read off a map. Both empty takes the pin away."""

    def figure(name: str) -> Decimal | None:
        said = str(values.get(name) or "").strip()
        return Decimal(said) if said else None

    try:
        latitude, longitude = figure("map_latitude"), figure("map_longitude")
    except InvalidOperation:
        raise ActionRefused(_INVALID) from None
    if place_changes.waits(ctx.db, ctx.tenant_id, place_changes.STAFF_SOURCE):

        def kept() -> None:
            addresses.check_pin(latitude, longitude)
            place_changes.propose_by_staff(
                ctx.db,
                ctx.tenant_id,
                UUID(ctx.actor_id),
                record_id,
                latitude=latitude,
                longitude=longitude,
                unpin=latitude is None,
            )

        _refusing(kept)
        return
    _refusing(
        lambda: addresses.set_pin(
            ctx.db,
            address_id=record_id,
            latitude=latitude,
            longitude=longitude,
            **_common(ctx),
        )
    )


_NOT_CONNECTED: Final = T(
    "customers.find_point.not_connected",
    "Looking addresses up is off, or no map supplier is connected",
)
_TOO_MANY: Final = T(
    "customers.find_point.too_many",
    "You have made your lookups for this hour. Nothing was sent",
)
_WAITS: Final = T(
    "customers.find_point.waits",
    "A pin for this address already waits for a person. Accept or refuse it first",
)
_DAY_USED: Final = T(
    "customers.find_point.day_used",
    "The company's lookups for today are used up (a setting). Nothing was sent",
)


def _finder() -> Any:
    try:
        entries: Any = active_contributions(points.POINT_FINDER)
    except ContributionError:
        return None
    return entries[0].target if entries else None


def _finding(ctx: ListContext) -> bool:
    finder = _finder()
    return finder is not None and finder.ready(ctx.db, ctx.tenant_id)


def _find_point(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Records the question. A job sends it after this save, and the answer
    comes as a proposal a person accepts, whatever the staff setting says."""
    finder = _finder()
    if finder is None or not finder.ready(ctx.db, ctx.tenant_id):
        raise ActionRefused(_NOT_CONNECTED)
    row = ctx.db.get(CustomerAddress, record_id)
    if row is None or row.tenant_id != ctx.tenant_id or not row.in_use:
        raise ActionRefused(_GONE)
    # no second question while one is out or a point waits to be decided
    change = place_changes.CustomerPlaceChange
    state = place_changes.PlaceState
    if ctx.db.scalar(
        sa.select(change.id)
        .where(
            change.tenant_id == ctx.tenant_id,
            change.address_id == row.id,
            sa.or_(
                sa.and_(change.status == state.PROPOSED, change.latitude.is_not(None)),
                sa.and_(
                    change.status == state.ASKED, change.reference == points.LOOKUP
                ),
            ),
        )
        .limit(1)
    ):
        raise ActionRefused(_WAITS)
    actor = UUID(ctx.actor_id)
    try:
        finder.admit(ctx.db, ctx.tenant_id, actor)
    except points.TooManyLookups as reached:
        raise ActionRefused(
            _DAY_USED if str(reached) == "company" else _TOO_MANY
        ) from None
    ctx.db.add(
        change(
            tenant_id=ctx.tenant_id,
            account_id=row.account_id,
            address_id=row.id,
            reference=points.LOOKUP,
            source=place_changes.STAFF_SOURCE,
            status=state.ASKED,
            proposed_by=actor,
        )
    )
    ctx.db.flush()


def _place_fields() -> tuple[ActionField, ...]:
    return (
        _ask("place", "Area", "record", record="customers.place", required=True),
        _ask("road", "Street", required=True),
        _ask("number_on_road", "House number"),
        _ask("called", "Label"),
        _ask("how_to_find", "Directions", "textarea"),
        _ask("post_code", "Postcode"),
    )


ADDRESSES: Final = record_kind(
    _ADDRESS_DATA,
    name=T("customers.address.one", "Address"),
    heading=T("customers.address.many", "Addresses"),
    address="/customers/addresses",
    create=form(
        MANAGE,
        _add_address,
        ask=(
            _ask("customer", "Customer", "record", record=_ACCOUNTS, required=True),
            _ask("use", "Used for", "select", options=_uses, required=True),
            *_place_fields(),
        ),
        refusals=_WORDS_REFUSED,
    ),
    change=form(
        MANAGE,
        _change_address,
        ask=_place_fields(),
        now=_address_now,
        refusals=_WORDS_REFUSED,
    ),
    actions=(
        action(
            "set_position",
            T("customers.pages.set_position", "Set map pin"),
            MANAGE,
            _set_pin,
            ask=(
                _ask("map_latitude", "Latitude"),
                _ask("map_longitude", "Longitude"),
            ),
            confirm=T("customers.pages.set_position.confirm", "Save this position?"),
            refusals=_WORDS_REFUSED,
        ),
        action(
            "find_position",
            T("customers.pages.find_position", "Find on the map"),
            MANAGE,
            _find_point,
            confirm=T(
                "customers.pages.find_position.confirm",
                "Send this address to the map supplier? It goes in a moment; the "
                "answer waits under the customer's changes of place.",
            ),
            when=_finding,
            refusals=(_GONE, _NOT_CONNECTED, _WAITS, _TOO_MANY, _DAY_USED),
        ),
        action(
            "make_main",
            T("customers.pages.make_main", "Make main"),
            MANAGE,
            _main,
            confirm=T(
                "customers.pages.make_main.confirm", "Make this the main address?"
            ),
            refusals=_WORDS_REFUSED,
        ),
        action(
            "close_address",
            T("customers.pages.close_address", "Close"),
            MANAGE,
            _in_use(False),
            confirm=T("customers.pages.close_address.confirm", "Close this address?"),
            refusals=_WORDS_REFUSED,
        ),
        action(
            "reopen_address",
            T("customers.pages.reopen_address", "Bring back"),
            MANAGE,
            _in_use(True),
            confirm=T(
                "customers.pages.reopen_address.confirm", "Bring this address back?"
            ),
            refusals=_WORDS_REFUSED,
        ),
    ),
    unindexed_rows=10_000,
)

#: Who the customers are as persons and companies, with those the upgrade could
#: not tell marked "to check".
PERSONS: Final = record_kind(
    CUSTOMER_DATA,
    name=T("customers.person.one", "Customer"),
    heading=T("customers.person.many", "Person or company"),
    address="/customers/persons",
    state=("display_name", "party_type", "kind_to_check"),
    actions=(
        _kind_action("is_person", "This is a person", False),
        _kind_action("is_company", "This is a company", True),
        *_way_actions(_own_account, CUSTOMER_OPENER.code),
    ),
    unindexed_rows=10_000,
    asks_rights=opening_rights,
)

KINDS: Final = (CONTACTS, ADDRESSES, PERSONS)
DATASETS: Final = (PLACE_DATA, *(kind.data for kind in KINDS))
WORDS: Final = (*_WORDS_REFUSED, *(word for _, word in _YES_NO))

router = APIRouter(tags=["web"])
for _kind in KINDS:
    _kind.list_slot(router)

__all__ = [
    "ADDRESSES",
    "CONTACTS",
    "CUSTOMER_DATA",
    "DATASETS",
    "KINDS",
    "WORDS",
    "router",
]
