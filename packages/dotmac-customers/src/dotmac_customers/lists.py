"""What the Customers list is: declared once, drawn by the shared list routes.

The list, its columns, tabs, actions and figures are declarations; the reader is
the one place that turns the module's own services into rows, so the screen, the
tab counts, the figures, the export and "select all matching" cannot disagree.
Business rules stay in ``commands`` and ``service``; nothing here decides them.

A row is a mapping: ``id``, a value per column key, ``status_code`` and the
values the version covers. The ONE version of a customer is
``commands.fingerprint`` of name, status, segment and notes: the list, the bulk
preview, the page and the edit form all show it, and ``run_action`` compares it
under the account's row lock before any command runs.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import portal_auth
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import (
    ActionField,
    ActionKind,
    ActionRefused,
    ActionSpec,
    FigureSpec,
    FilterSpec,
    ListContext,
    ListSpec,
    RecordChanged,
    TabSpec,
    VersionSpec,
)
from dotmac_kernel.models import Party, PortalAccess
from dotmac_kernel.suggestions import Suggestion
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import CUSTOMER
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec
from dotmac_party import (
    WAYS_READ,
    NewPerson,
    PartyInvariantError,
    PossibleDouble,
    Reach,
    normalised,
    opening_rights,
    ways_seen,
)
from dotmac_ui.entities import EntityRef
from sqlalchemy import select

from dotmac_customers import (
    addresses,
    commands,
    contacts,
    found_by,
    invite,
    points,
    portal_people,
    service,
    standing,
)
from dotmac_customers.contracts import (
    AccountStatus,
    Conflict,
    ContactPort,
    CustomerCategory,
    CustomerRow,
    NotFound,
    OpenCompanyAccount,
    OpenPersonAccount,
)
from dotmac_customers.legal import RECORD_ACCEPTANCE
from dotmac_customers.models import (
    CUSTOMER_STEPS,
    CustomerAccount,
    CustomerProfile,
)
from dotmac_customers.ports import current_ports
from dotmac_customers.presentation import (
    CATEGORY_LABELS,
    CUSTOMER_KIND,
    SEGMENT_LABELS,
    STATUS_LABELS,
    segment_label,
    status_view,
)
from dotmac_customers.queries import people_reached

__all__ = [
    "CATALOGUE",
    "EXPORT",
    "FIGURES",
    "LIST_CODE",
    "LIST_SPEC",
    "MANAGE",
    "READ",
    "CustomerReader",
]

LIST_CODE = "customers.list"
#: What the edit form accepts (the same limits the legacy form checked).
MAX_DISPLAY_NAME = 200
MAX_SEGMENT = 40
MAX_NOTES = 4000
READ = "customers.read"
MANAGE = "customers.manage"
EXPORT = "customers.export"


def _scope(ctx: ListContext) -> TenantScope:
    return TenantScope(ctx.tenant_id)


def _id(raw: object) -> UUID | None:
    try:
        return UUID(str(raw))
    except ValueError:
        return None


def _ways(ctx: ListContext) -> ContactPort | None:
    """The contact reader, for whoever may read a contact way."""
    return current_ports().contacts if ctx.can(WAYS_READ) else None


class CustomerReader:
    """One reader for the page, the count, the ids, the export rows and records."""

    def _row(
        self,
        ctx: ListContext,
        row: CustomerRow,
        phones: Mapping[str, str],
        notes: str | None,
        address: tuple[str, str, str, str] | None,
    ) -> dict[str, Any]:
        view = status_view(row.status)
        link = current_ports().entities.resolve(
            EntityRef(CUSTOMER_KIND, str(row.id), row.display_name), ctx.can
        )
        use, area, street, house = address or ("", "", "", "")
        if use:
            found = points.by_code(points.ADDRESS_USES_POINT).get(use)
            label: Any = getattr(found, "label", use)
            use = str(getattr(label, "default", label))
        return {
            "id": str(row.id),
            "peek": f"{CUSTOMER_KIND}:{row.id}",
            "name": {"label": row.display_name, "href": link.href or ""},
            "account_number": row.account_number,
            "status": {"label": view.label, "tone": view.tone},
            "segment": segment_label(row.segment) or "",
            "phone": phones.get(row.party_id or "", ""),
            "created_at": row.created_at,
            "customer_since": row.customer_since,
            "closed_on": row.closed_on,
            # the words a customers file takes back in
            "address_use": use,
            "address_area": area,
            "address_street": street,
            "address_house_number": house,
            "status_code": row.status.value,
            # what the one version covers (``commands.fingerprint``); never drawn
            "display_name": row.display_name,
            "segment_code": row.segment,
            "notes": notes,
        }

    def _phones(
        self, ctx: ListContext, rows: Sequence[CustomerRow]
    ) -> Mapping[str, str]:
        from dotmac_customers import screens

        ports = current_ports()
        if ports.contacts is None or not ctx.can(WAYS_READ):
            return {}
        found = screens._phones(
            ctx.db, _scope(ctx), ports, [r.party_id for r in rows if r.party_id]
        )
        if not found:
            return {}
        return {k: (v.value if v.is_present else "") for k, v in found.items()}

    def _build(
        self, ctx: ListContext, rows: Sequence[CustomerRow]
    ) -> list[dict[str, Any]]:
        phones = self._phones(ctx, rows)
        notes = service.profile_notes(
            ctx.db, scope=_scope(ctx), ids=[r.id for r in rows]
        )
        held = addresses.main_addresses(ctx.db, ctx.tenant_id, [r.id for r in rows])
        return [
            self._row(ctx, r, phones, notes.get(str(r.id)), held.get(r.id))
            for r in rows
        ]

    @property
    def permissions(self) -> frozenset[str]:
        """The rights of the keys a search also looks in (``found_by``), of a
        phone number or e-mail address, those the party asks when a customer is
        added or changed (likely doubles of another kind, D-1456), and what the
        invitation asks of who presses it."""
        # a campaign of service messages is given its people under its own right
        service = rights_where_installed("campaigns.campaign.service")()
        return (
            found_by.rights()
            | {
                WAYS_READ,
                invite.INVITE_RIGHT,
                invite.MANAGE_USERS,
                SIGN_IN,
                *service,
            }
            | opening_rights()
        )

    def _also(self, ctx: ListContext, query: Any) -> tuple[UUID, ...]:
        if not query.search:
            return ()
        return tuple(found_by.found(ctx.db, ctx.tenant_id, query.search, ctx.can))

    def page(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        rows = service.list_customers(
            ctx.db,
            scope=_scope(ctx),
            query=query,
            contacts=_ways(ctx),
            also=self._also(ctx, query),
        )
        return self._build(ctx, rows)

    def count(self, ctx: ListContext, query: Any) -> int:
        return service.count_customers(
            ctx.db,
            scope=_scope(ctx),
            query=query,
            contacts=_ways(ctx),
            also=self._also(ctx, query),
        )

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]:
        wanted = [u for u in (_id(i) for i in ids) if u is not None]
        found = service.customers_by_id(ctx.db, scope=_scope(ctx), ids=wanted)
        built = self._build(ctx, list(found.values()))
        return {r["id"]: r for r in built}

    def ids(self, ctx: ListContext, query: Any, *, limit: int) -> Sequence[str]:
        return service.list_customer_ids(
            ctx.db,
            scope=_scope(ctx),
            query=query,
            limit=limit,
            contacts=_ways(ctx),
            also=self._also(ctx, query),
        )

    def rows(
        self, ctx: ListContext, query: Any, *, limit: int
    ) -> Sequence[dict[str, Any]]:
        rows = service.list_customer_rows(
            ctx.db,
            scope=_scope(ctx),
            query=query,
            limit=limit,
            contacts=_ways(ctx),
            also=self._also(ctx, query),
        )
        return self._build(ctx, rows)


#: Every refusal a person can meet, by the owner's ``refusal`` code.
REFUSED = {
    code: T(f"customers.refused.{code}", text)
    for code, text in (
        ("not_found", "This customer no longer exists"),
        ("transition", "This status change is not allowed"),
        ("closed_rename", "A closed account cannot be renamed"),
        ("since", "Customer since is a date, today or earlier"),
        ("closed_reopen", "A closed account can only be reopened"),
        ("reason", "Give the reason"),
        ("condition", "This is not possible while other records depend on it"),
        ("name", "Give the name"),
        ("double", "This may already exist; tick Not a double to add it anyway"),
        ("contact", "That phone or e-mail is not valid"),
        (
            "exists",
            "This customer already exists: find them by their phone or e-mail",
        ),
        ("contact_needs", "A contact has a name and a phone or e-mail"),
        ("address_needs", "An address has a use, an area and a street"),
        ("area_unknown", "No area or local government on our lists has this name"),
        (
            "area_twice",
            "More than one place on our lists has this name: leave the address "
            "out and add it on the customer's page",
        ),
        ("ask", "This cannot be added here: ask a colleague"),
        ("invite_right", "You may not invite to the portal"),
        ("invite_company", "A company is invited on its contact"),
        ("invite_email", "To invite them, give their e-mail"),
    )
}


def _refused(exc: Exception) -> ActionRefused:
    return ActionRefused(REFUSED.get(getattr(exc, "refusal", "")) or str(exc))


def _run(step: str):
    """The governed command for one step of the definition."""

    def command(
        ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
    ) -> None:
        # the version was compared by the runner under the lock
        account_id = _id(record_id)
        if account_id is None:
            raise ActionRefused(REFUSED["not_found"])
        try:
            commands.act_on_customer(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                actor_party_id=ctx.actor.id,
                account_id=account_id,
                step=step,
                reason=str(values.get("why", "")),
            )
        except NotFound as exc:
            raise ActionRefused(REFUSED["not_found"]) from exc
        except Conflict as exc:
            raise _refused(exc) from exc

    return command


def _closing(ctx: ListContext, record: Mapping[str, Any]) -> Mapping[str, int]:
    """Counted again under the lock: something new standing shows the preview
    again."""
    account_id = _id(str(record.get("id", "")))
    found = (
        standing.standing(ctx.db, ctx.tenant_id, account_id)
        if account_id is not None
        else []
    )
    return {"accounts": 1, "standing": sum(len(x.items) for x in found)}


_TONES = {
    "activate": "positive",
    "restore": "positive",
    "unblock": "positive",
    "reopen": "positive",
    "close": "negative",
    "disable": "negative",
}


def _action(step: Any) -> ActionSpec:
    closing = step.code == "close"

    def applies(record: Mapping[str, Any]) -> bool:
        return record["status_code"] in step.from_states

    return ActionSpec(
        step.code,
        T(f"customers.action.{step.code}", step.label),
        MANAGE,
        _run(step.code),
        tone=_TONES.get(step.code, "warning"),
        confirm=T(
            f"customers.action.{step.code}.effect", f"{step.label} this account?"
        ),
        fields=(
            (
                ActionField(
                    "why",
                    T("customers.field.why", "Reason"),
                    "textarea",
                    required=True,
                    max_length=MAX_NOTES,
                ),
            )
            if step.reason
            else ()
        ),
        bulk=not step.reason,
        applies_to=applies,
        how=ActionKind.HARD if closing else ActionKind.CHANGE,
        counted=T(
            "customers.action.closed.counted",
            "Closes {accounts} account and ends its portal access. Still standing: "
            "{standing}, listed under Before closing on the customer's page.",
        )
        if closing
        else None,
        counts=_closing if closing else None,
        refusals=tuple(REFUSED.values()),
        unavailable=T(
            f"customers.action.{step.code}.unavailable",
            "This status change is not available now",
        ),
    )


def _segment_options(ctx: ListContext) -> list[tuple[str, str]]:
    """The segments the form offers: the declared ones, then any other value
    already stored for this tenant's customers (so saving never refuses a
    customer for the segment it already has)."""
    from sqlalchemy import select

    offered = dict(SEGMENT_LABELS)
    stored = ctx.db.scalars(
        select(CustomerProfile.segment)
        .where(
            CustomerProfile.tenant_id == ctx.tenant_id,
            CustomerProfile.segment.is_not(None),
        )
        .distinct()
        .limit(50)
    )
    for code in stored:
        if code and code not in offered:
            offered[code] = segment_label(code) or code
    return list(offered.items())


def _edit(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    """Rename and set segment and notes as one unit. ``expected`` is the one
    customer version the person saw; the runner compared it under the row lock
    and ``edit_customer`` compares it again, so two people editing at once cannot
    both win."""
    account_id = _id(record_id)
    if account_id is None:
        raise ActionRefused(REFUSED["not_found"])
    try:
        commands.edit_customer(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            actor_party_id=ctx.actor.id,
            account_id=account_id,
            display_name=values["display_name"],
            segment=values.get("segment") or None,
            notes=values.get("notes") or None,
            expected_version=str(expected),
            can=ctx.can,
        )
    except NotFound as exc:
        raise ActionRefused(REFUSED["not_found"]) from exc
    except Conflict as exc:
        if str(exc).startswith("stale"):
            raise RecordChanged(str(exc)) from exc
        raise _refused(exc) from exc


def _edit_initial(ctx: ListContext, record: Mapping[str, Any]) -> dict[str, str]:
    return {
        "display_name": str(record["display_name"]),
        "segment": str(record["segment_code"] or ""),
        "notes": str(record["notes"] or ""),
    }


EDIT = ActionSpec(
    "edit",
    T("customers.action.edit", "Edit"),
    MANAGE,
    _edit,
    fields=(
        ActionField(
            "display_name",
            T("customers.field.display_name", "Name"),
            "text",
            required=True,
            max_length=MAX_DISPLAY_NAME,
        ),
        ActionField(
            "segment",
            T("customers.field.segment", "Segment"),
            "select",
            options=_segment_options,
        ),
        ActionField(
            "notes",
            T("customers.field.notes", "Notes"),
            "textarea",
            max_length=MAX_NOTES,
        ),
    ),
    initial=_edit_initial,
    how=ActionKind.CHANGE,
    refusals=tuple(REFUSED.values()),
)


_CONTACT: Final = (
    "contact_first_name",
    "contact_last_name",
    "contact_phone",
    "contact_email",
    "contact_role",
)
_ADDRESS: Final = (
    "address_use",
    "address_area",
    "address_street",
    "address_house_number",
)


def _address_uses(ctx: ListContext) -> list[tuple[str, str]]:
    return sorted(
        (code, use.label)  # type: ignore[attr-defined]
        for code, use in points.by_code(points.ADDRESS_USES_POINT).items()
    )


def _since(ctx: ListContext, account: Any, said: str) -> None:
    """The real first day of somebody who was a customer before they were
    entered here, as an import brings it. Never a day still to come."""
    try:
        first = date.fromisoformat(said)
    except ValueError:
        raise ActionRefused(REFUSED["since"]) from None
    if first > company_day(ctx.db, ctx.tenant_id, datetime.now(UTC)):
        raise ActionRefused(REFUSED["since"])
    account.customer_since = first
    ctx.db.flush()


def _same(ctx: ListContext, name: str, phone: str, email: str) -> UUID | None:
    """The customer already held under this name with this phone or e-mail."""
    reached = [
        normalised(channel, value)
        for channel, value in (("phone", phone), ("email", email))
        if value
    ]
    if not reached or not name:
        return None
    ways = ways_seen(ctx.tenant_id, ended=True).subquery()
    return ctx.db.scalar(
        sa.select(CustomerAccount.id)
        .join(
            Party,
            (Party.id == CustomerAccount.party_id)
            & (Party.tenant_id == CustomerAccount.tenant_id),
        )
        .join(
            ways,
            (ways.c.party_id == Party.id) & (ways.c.tenant_id == Party.tenant_id),
        )
        .where(
            CustomerAccount.tenant_id == ctx.tenant_id,
            sa.func.lower(Party.display_name) == " ".join(name.split()).lower(),
            ways.c.value.in_(reached),
        )
        .order_by(CustomerAccount.account_number)
        .limit(1)
    )


def _with_account(
    ctx: ListContext, account_id: UUID, given: Callable[[str], str], sure: bool
) -> None:
    """The contact and the address typed with the new customer."""
    if any(given(name) for name in _CONTACT):
        reach = tuple(
            Reach(channel, given(f"contact_{field}"))
            for channel, field in (("phone", "phone"), ("email", "email"))
            if given(f"contact_{field}")
        )
        if not (given("contact_first_name") and reach):
            raise ActionRefused(REFUSED["contact_needs"])
        contacts.add_contact(
            ctx.db,
            scope=_scope(ctx),
            can=ctx.can,
            actor=ctx.actor.id,
            account_id=account_id,
            person=NewPerson(
                given("contact_first_name"),
                given("contact_last_name"),
                reach=reach,
                confirmed_new=sure,
            ),
            role_or_function=given("contact_role") or None,
        )
    if any(given(name) for name in _ADDRESS):
        try:
            area = UUID(given("address_area"))
        except ValueError:
            raise ActionRefused(REFUSED["address_needs"]) from None
        if not (given("address_use") and given("address_street")):
            raise ActionRefused(REFUSED["address_needs"])
        addresses.add_address(
            ctx.db,
            scope=_scope(ctx),
            actor=ctx.actor.id,
            account_id=account_id,
            use_code=given("address_use"),
            values=addresses.AddressValues(
                area,
                given("address_street"),
                house_number=given("address_house_number") or None,
            ),
        )


def _ticked(said: str) -> list[str]:
    try:
        found = json.loads(said or "[]")
    except ValueError:
        return []
    return found if isinstance(found, list) else []


def _invite_box(ctx: ListContext) -> list[Suggestion]:
    """The one tick, only for who may send the invitation."""
    if not ctx.can(invite.INVITE_RIGHT):
        return []
    return [Suggestion("yes", "Invite to the portal")]


def _create(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> str:
    """ "New customer": the one road to make the person or company and the
    account. The framework draws the form from this declaration."""

    def given(name: str) -> str:
        return (values.get(name) or "").strip()

    invited = "yes" in _ticked(given("invite"))
    if invited:
        if not ctx.can(invite.INVITE_RIGHT):
            raise ActionRefused(REFUSED["invite_right"])
        if given("kind") == "company":
            raise ActionRefused(REFUSED["invite_company"])
        if not given("email"):
            raise ActionRefused(REFUSED["invite_email"])
    category = given("category")
    common: dict[str, Any] = {
        "confirmed_new": given("confirmed_new") not in ("", "0", "false"),
        "category": CustomerCategory(category) if category else None,
        "phone": given("phone"),
        "email": given("email"),
        "notes": given("notes") or None,
    }
    command: OpenPersonAccount | OpenCompanyAccount
    if given("kind") == "company":
        if not given("name"):
            raise ActionRefused(REFUSED["name"])
        command = OpenCompanyAccount(given("name"), **common)
    else:
        if not (given("first_name") and given("last_name")):
            raise ActionRefused(REFUSED["name"])
        command = OpenPersonAccount(given("first_name"), given("last_name"), **common)
    sure = common["confirmed_new"]
    name = (
        command.name
        if isinstance(command, OpenCompanyAccount)
        else f"{command.first_name} {command.last_name}"
    )
    try:
        held = _same(ctx, name, given("phone"), given("email"))
        if held is not None and not sure:
            # who is held is told only to somebody who may read customers
            if not ctx.can(READ):
                raise ActionRefused(REFUSED["ask"])
            if invited or any(given(n) for n in (*_CONTACT, *_ADDRESS, "notes")):
                # what was typed would be dropped: say so, keep nothing
                raise ActionRefused(REFUSED["exists"])
            return str(held)
        with conflict_savepoint(ctx.db):
            made = commands.open_customer(
                ctx.db,
                scope=_scope(ctx),
                actor_party_id=ctx.actor.id,
                command=command,
                can=ctx.can,
            )
            if given("first_day"):
                _since(ctx, made.account, given("first_day"))
            _with_account(ctx, made.account.id, given, sure)
            if invited:
                invite.invite_own(ctx, made.account.id, "")
    except PossibleDouble:
        raise ActionRefused(REFUSED["double"]) from None
    except PartyInvariantError:
        raise ActionRefused(REFUSED["contact"]) from None
    except Conflict as exc:
        raise _refused(exc) from exc
    return str(made.account.id)


CREATE = ActionSpec(
    "create",
    T("customers.action.create", "New customer"),
    MANAGE,
    _create,
    on="list",
    fields=(
        ActionField(
            "kind",
            T("customers.field.kind", "Person or company"),
            "select",
            required=True,
            options=(
                ("person", T("customers.kind.person", "Person")),
                ("company", T("customers.kind.company", "Company")),
            ),
        ),
        ActionField(
            "category",
            T("customers.field.category", "Category"),
            "select",
            required=True,
            options=tuple(
                (c.value, T(f"customers.category.{c.value}", CATEGORY_LABELS[c.value]))
                for c in CustomerCategory
            ),
        ),
        *(
            ActionField(name, T(f"customers.field.{name}", label), "text")
            for name, label in (
                ("first_name", "First name"),
                ("last_name", "Last name"),
                ("name", "Company name"),
                ("phone", "Phone"),
                ("email", "E-mail"),
            )
        ),
        ActionField(
            "first_day",
            T("customers.field.first_day", "Customer since (if before today)"),
            "date",
        ),
        ActionField(
            "notes",
            T("customers.field.notes", "Notes"),
            "textarea",
            max_length=MAX_NOTES,
        ),
        *(
            ActionField(name, T(f"customers.field.{name}", label), "text")
            for name, label in (
                ("contact_first_name", "Contact first name"),
                ("contact_last_name", "Contact last name"),
                ("contact_phone", "Contact phone"),
                ("contact_email", "Contact e-mail"),
                ("contact_role", "Contact's role"),
            )
        ),
        ActionField(
            "address_use",
            T("customers.field.address_use", "Address is for"),
            "select",
            options=_address_uses,
            # a cell holds the use's name or code
            from_file=True,
        ),
        ActionField(
            "address_area",
            T("customers.field.address_area", "Area"),
            "record",
            record="place",
        ),
        ActionField(
            "address_street",
            T("customers.field.address_street", "Street"),
            "text",
        ),
        ActionField(
            "address_house_number",
            T("customers.field.address_house_number", "House number"),
            "text",
        ),
        ActionField(
            "confirmed_new",
            T("customers.field.confirmed_new", "Not a double"),
            "checkbox",
        ),
        ActionField(
            "invite",
            T("customers.field.invite", "Invite to the portal"),
            "textarea",
            from_file=False,
        ),
    ),
    ticks=(("invite", _invite_box),),
    how=ActionKind.CHANGE,
    refusals=(*REFUSED.values(), *invite.REFUSALS),
)

#: Who may end a customer's sign-in or its sessions. Giving one and sending the
#: link stay on the portals page, which knows the address to sign in at.
SIGN_IN = "customers.account.signin"


def _sign_ins(ctx: ListContext, account: CustomerAccount) -> list[tuple[Any, str]]:
    """Every sign-in on the customer's portal of the customer and, for a
    company, of its people, with their names. A person who is switched off is
    found too, so their old password doesn't come back with them."""
    reached = people_reached(ctx.tenant_id).subquery()
    parties = set(
        ctx.db.scalars(
            select(reached.c.person_id).where(reached.c.account_id == account.id)
        )
    )
    found = ctx.db.execute(
        select(PortalAccess, Party.display_name)
        .join(
            Party,
            (Party.tenant_id == PortalAccess.tenant_id)
            & (Party.id == PortalAccess.party_id),
        )
        .where(
            PortalAccess.tenant_id == ctx.tenant_id,
            PortalAccess.audience == CUSTOMER,
            PortalAccess.party_id.in_(parties),
            PortalAccess.is_active.is_(True),
        )
        .order_by(Party.display_name)
    )
    return [(row[0], row[1]) for row in found]


def _names(ctx: ListContext, record: Mapping[str, Any]) -> Mapping[str, Any]:
    account_id = _id(record.get("id"))
    account = ctx.db.get(CustomerAccount, account_id) if account_id else None
    if account is None or account.tenant_id != ctx.tenant_id:
        return {"names": "-"}
    names = [name for _, name in _sign_ins(ctx, account)]
    for person_id in portal_people.given_to(ctx, account.id):
        party = ctx.db.get(Party, person_id)
        if party is not None and party.display_name not in names:
            names.append(party.display_name)
    return {"names": ", ".join(names) or "-"}


def _sign_in(withdraw: bool):
    def command(
        ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
    ) -> None:
        account = ctx.db.get(CustomerAccount, _id(record_id))
        if account is None or account.tenant_id != ctx.tenant_id:
            raise ActionRefused(REFUSED["not_found"])
        found = _sign_ins(ctx, account)
        given = portal_people.given_to(ctx, account.id) if withdraw else []
        if not found and not given:
            raise ActionRefused(_NO_SIGN_IN)
        ends = {access.party_id for access, _ in found}
        # what was given at this customer ends with the withdrawing
        for person_id in ({*ends, *given} - {account.party_id}) if withdraw else ():
            portal_people.lock_person(ctx, person_id)
            portal_people.end_on_withdraw(ctx, person_id, account.id)
        for access, _ in found:
            if not withdraw:
                portal_auth.end_sessions(ctx.db, access)
            elif access.party_id == account.party_id or not (
                portal_people.needed_elsewhere(ctx, access.party_id, account.id)
            ):
                portal_auth.withdraw_access(ctx.db, access)
        commands.audit(
            ctx.db,
            TenantScope(ctx.tenant_id),
            ctx.actor.id,
            commands.AUDIT_SIGN_IN,
            account.id,
            {
                "what": "withdrawn" if withdraw else "sessions_ended",
                "parties": [str(access.party_id) for access, _ in found],
            },
        )

    return command


_NO_SIGN_IN = T("customers.refused.no_sign_in", "Nobody signs in for this customer")

END_SESSIONS = ActionSpec(
    "end_sessions",
    T("customers.action.end_sessions", "Sign out everywhere"),
    SIGN_IN,
    _sign_in(False),
    confirm=T(
        "customers.action.end_sessions.effect",
        "Sign everyone who signs in for this customer out everywhere?",
    ),
    counted=T("customers.action.end_sessions.counted", "Signs out: {names}"),
    counts=_names,
    how=ActionKind.CHANGE,
    refusals=(_NO_SIGN_IN, REFUSED["not_found"]),
)
WITHDRAW_SIGN_IN = ActionSpec(
    "withdraw_sign_in",
    T("customers.action.withdraw_sign_in", "Withdraw sign-in"),
    SIGN_IN,
    _sign_in(True),
    tone="negative",
    confirm=T(
        "customers.action.withdraw_sign_in.effect",
        "Withdraw this customer's sign-ins? What its people were given here ends.",
    ),
    counted=T(
        "customers.action.withdraw_sign_in.counted",
        "Ends what these were given here: {names}. A sign-in they need elsewhere "
        "stays.",
    ),
    counts=_names,
    how=ActionKind.CHANGE,
    refusals=(_NO_SIGN_IN, REFUSED["not_found"]),
)


def _invite(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    invite.invite_own(ctx, _id(record_id), str(values.get("email") or "").strip())


def _who(ctx: ListContext, record: Mapping[str, Any]) -> Mapping[str, Any]:
    """What the press would do, said before it."""
    return {"what": invite.said_before(ctx.db, ctx.tenant_id, _id(record.get("id")))}


INVITE = ActionSpec(
    "invite_to_portal",
    T("customers.action.invite", "Invite to the portal"),
    invite.INVITE_RIGHT,
    _invite,
    fields=(
        ActionField(
            "email",
            T("customers.invite.email", "Address, where there are several"),
        ),
    ),
    confirm=T(
        "customers.action.invite.effect",
        "Invite the customer themselves? A sign-in goes only to an address they "
        "confirmed; otherwise a link to confirm it is sent first. A withdrawn "
        "sign-in is opened again. A contact is invited on the contact.",
    ),
    counted=T("customers.action.invite.counted", "{what}"),
    counts=_who,
    how=ActionKind.CHANGE,
    refusals=(REFUSED["not_found"], *invite.REFUSALS),
    shows_once=True,
)


def _take_back(
    ctx: ListContext, record_id: str, values: Mapping[str, str], expected: Any
) -> None:
    invite.take_back_own(ctx, _id(record_id))


TAKE_BACK = ActionSpec(
    "take_back_question",
    T("customers.action.take_back", "Take back the question"),
    SIGN_IN,
    _take_back,
    confirm=T(
        "customers.action.take_back.effect",
        "The link sent to confirm the customer's own address stops working.",
    ),
    how=ActionKind.CHANGE,
    refusals=(REFUSED["not_found"], *invite.REFUSALS),
)


ACTIONS = (
    *(_action(step) for step in CUSTOMER_STEPS),
    EDIT,
    CREATE,
    INVITE,
    TAKE_BACK,
    END_SESSIONS,
    WITHDRAW_SIGN_IN,
    RECORD_ACCEPTANCE,
)

STATUS_OPTIONS = tuple(
    (s.value, T(f"customers.status.{s.value.lower()}", STATUS_LABELS[s.value]))
    for s in AccountStatus
)


def _segments_in_use(ctx: ListContext) -> list[tuple[str, str]]:
    """The segments in use in this tenant, as ``(value, label)``."""
    found = service.list_segments(ctx.db, scope=_scope(ctx))
    return [(segment, segment_label(segment) or segment) for segment in found]


TABS = (
    TabSpec("all", T("customers.tab.all", "All")),
    *(
        TabSpec(
            s.value.lower(),
            T(f"customers.tab.{s.value.lower()}", STATUS_LABELS[s.value]),
            {"status": s.value},
        )
        for s in AccountStatus
    ),
)


def _read_version(ctx: ListContext, record_id: str) -> str | None:
    account_id = _id(record_id)
    if account_id is None:
        return None
    return commands.lock_customer_version(
        ctx.db, scope=_scope(ctx), account_id=account_id
    )


VERSION = VersionSpec(
    of=lambda row: commands.fingerprint(
        row["display_name"], row["status_code"], row["segment_code"], row["notes"]
    ),
    read=_read_version,
)

LIST_SPEC = ListSpec(
    code=LIST_CODE,
    title=T("customers.list.title", "Customers"),
    route="list",
    read=READ,
    columns=LIST_CODE,
    reader=CustomerReader(),
    version=VERSION,
    filters=(
        FilterSpec(
            "status",
            T("customers.filter.status", "Status"),
            options=STATUS_OPTIONS,
        ),
        FilterSpec(
            "segment",
            T("customers.filter.segment", "Segment"),
            options=_segments_in_use,
        ),
        FilterSpec(
            "customer_since",
            T("customers.col.customer_since", "Customer since"),
            kind="date",
        ),
        FilterSpec(
            "closed_on", T("customers.col.closed_on", "Customer until"), kind="date"
        ),
    ),
    tabs=TABS,
    actions=ACTIONS,
    export_permission=EXPORT,
)

CATALOGUE = ColumnCatalogueSpec(
    LIST_CODE,
    (
        ColumnSpec(
            "name",
            T("customers.col.name", "Name"),
            True,
            True,
            kind="record_link",
            sortable=True,
        ),
        ColumnSpec(
            "account_number",
            T("customers.col.account_number", "Account number"),
            True,
            kind="text",
            sortable=True,
            priority=2,
        ),
        ColumnSpec(
            "status",
            T("customers.col.status", "Status"),
            True,
            kind="status",
            priority=2,
        ),
        ColumnSpec(
            "phone", T("customers.col.phone", "Phone"), True, kind="text", priority=2
        ),
        ColumnSpec(
            "segment",
            T("customers.col.segment", "Segment"),
            True,
            kind="text",
            priority=3,
        ),
        ColumnSpec(
            "created_at",
            T("customers.col.created", "Created"),
            True,
            kind="date",
            sortable=True,
            priority=3,
        ),
        ColumnSpec(
            "customer_since",
            T("customers.col.customer_since", "Customer since"),
            False,
            kind="date",
            priority=3,
        ),
        ColumnSpec(
            "closed_on",
            T("customers.col.closed_on", "Customer until"),
            False,
            kind="date",
            priority=3,
        ),
        # the main address, under the headings a customers file takes it by
        *(
            ColumnSpec(
                key, T(f"customers.col.{key}", label), False, kind="text", priority=3
            )
            for key, label in (
                ("address_use", "Address is for"),
                ("address_area", "Area"),
                ("address_street", "Street"),
                ("address_house_number", "House number"),
            )
        ),
    ),
    default_sort="created_at",
    default_direction="desc",
    page_size=25,
    page_sizes=(10, 25, 50, 100),
)

FIGURES = (
    FigureSpec(
        "customers_suspended",
        T("customers.figure.suspended", "Suspended customers"),
        LIST_CODE,
        READ,
        "attention",
        {"status": AccountStatus.SUSPENDED.value},
        position=10,
    ),
    FigureSpec(
        "customers_active",
        T("customers.figure.active", "Active customers"),
        LIST_CODE,
        READ,
        "performance",
        {"status": AccountStatus.ACTIVE.value},
        position=10,
    ),
)
