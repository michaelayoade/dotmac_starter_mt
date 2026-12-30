"""Customers over the API and in imports, from the one "New customer" form.

The list's declared action is the only road that makes a customer. A file is
read against the same questions, and the API posts them.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any, Final, cast
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_query import (
    ColumnType,
    asc,
    computed,
    equals,
    field,
    query_dataset,
    search,
)
from dotmac_kernel.datasets import ShownTo, Use
from dotmac_kernel.deps import get_db, require_tenant, require_user_auth
from dotmac_kernel.doctype import kind_of
from dotmac_kernel.doctype_resource import Resource, api_context, send
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.list_action import (
    ActionForbidden,
    ActionNotFound,
    FieldErrors,
)
from dotmac_kernel.lists import (
    FIELD_ERROR_WORDS,
    ActionRefused,
    ListContext,
    SaidRefusal,
)
from dotmac_kernel.places import Place
from dotmac_kernel.record_kind import form, record_kind
from dotmac_kernel.taken_back import TakenBack
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import CUSTOMER, RESELLER
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_party import BY_EMPLOYER, opening_rights, ways_seen
from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_customers import commands, invite, lists, standing
from dotmac_customers.addresses import area_path, areas_named
from dotmac_customers.contracts import AccountStatus, Conflict, NotFound
from dotmac_customers.models import CustomerAccount, CustomerAddress

__all__ = ["ACCOUNT", "IMPORT"]

#: Loading customers from a file.
IMPORT: Final = "customers.import"

_RESELLERS: Final = frozenset({RESELLER})
#: Who is given an account's name of contact: its reseller and its customer.
_OUTSIDE: Final = frozenset({RESELLER, CUSTOMER})


def _reached(channel: str) -> Any:
    """The main active phone or e-mail of each account's person or company."""

    def read(db: Session, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
        ways = ways_seen(scope.tenant_id).subquery()
        rows = db.execute(
            select(CustomerAccount.id, ways.c.shown)
            .join(
                ways,
                (ways.c.tenant_id == CustomerAccount.tenant_id)
                & (ways.c.party_id == CustomerAccount.party_id),
            )
            .where(
                CustomerAccount.tenant_id == scope.tenant_id,
                CustomerAccount.id.in_(ids),
                ways.c.channel == channel,
                # only claimed: nothing goes to it
                ~ways.c.claimed,
            )
            .order_by(ways.c.main.desc(), ways.c.created_at)
        )
        out: dict[Any, str] = {}
        for account_id, shown in rows:
            out.setdefault(account_id, shown)
        return out

    return read


def _work_only(db: Session, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """A bill must still reach them; staff are told it goes to their employer's
    mailbox."""
    ways = ways_seen(scope.tenant_id).subquery()
    rows = db.execute(
        select(CustomerAccount.id, ways.c.confirmed_by)
        .join(
            ways,
            (ways.c.tenant_id == CustomerAccount.tenant_id)
            & (ways.c.party_id == CustomerAccount.party_id),
        )
        .where(
            CustomerAccount.tenant_id == scope.tenant_id,
            CustomerAccount.id.in_(ids),
            ways.c.channel == "email",
            ~ways.c.claimed,
        )
    )
    held: dict[Any, set[bool]] = {}
    for account_id, source in rows:
        held.setdefault(account_id, set()).add(source == BY_EMPLOYER)
    return {
        account_id: "Only a work address is known"
        for account_id, work in held.items()
        if work == {True}
    }


def _location(db: Session, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """Town and state of the main address in use; never the street."""
    rows = db.execute(
        select(CustomerAddress.account_id, CustomerAddress.area_id)
        .where(
            CustomerAddress.tenant_id == scope.tenant_id,
            CustomerAddress.account_id.in_(ids),
            CustomerAddress.in_use.is_(True),
        )
        .order_by(CustomerAddress.main.desc(), CustomerAddress.created_at)
    )
    out: dict[Any, str] = {}
    for account_id, area_id in rows:
        if account_id not in out:
            path = area_path(db, scope=scope, area_id=area_id)
            # area or local government, ..., state, country
            out[account_id] = ", ".join(path[:1] + path[-2:-1])
    return out


def _to_reseller(name: str, label: str, read: Any) -> Any:
    """A column a reseller is given of their own customers."""
    made = computed(name, label, read, label_id=f"customers.account.{name}")
    return replace(
        made, column=replace(made.column, to=_OUTSIDE, private=True, uses=Use.LIST)
    )


def _to_staff(name: str, label: str, read: Any) -> Any:
    made = computed(name, label, read, label_id=f"customers.account.{name}")
    return replace(made, column=replace(made.column, uses=Use.LIST))


_DATA = query_dataset(
    code="customers.account",
    label="Customers",
    permission=lists.READ,
    model=CustomerAccount,
    organisation=CustomerAccount.tenant_id,
    key="id",
    every_reader_sees_all=True,
    fields=(
        field("id", CustomerAccount.id, "Id", to=_OUTSIDE),
        field(
            "display_name",
            CustomerAccount.display_name,
            "Name",
            label_id="customers.account.display_name",
            uses=Use.LIST | Use.SEARCH,
            to=_OUTSIDE,
        ),
        field(
            "account_number",
            CustomerAccount.account_number,
            "Customer number",
            label_id="customers.account.account_number",
            private=False,
            uses=Use.LIST | Use.SEARCH,
            to=_OUTSIDE,
        ),
        field(
            "came_by",
            CustomerAccount.came_by,
            "Came by",
            label_id="customers.account.came_by",
            type=ColumnType.TEXT,
            uses=Use.LIST | Use.FILE,
        ),
        field(
            "status",
            CustomerAccount.status,
            "Status",
            label_id="customers.account.status",
            type=ColumnType.TEXT,
            uses=Use.LIST | Use.FILE,
            to=_OUTSIDE,
        ),
        field(
            "category",
            CustomerAccount.category,
            "Category",
            label_id="customers.account.category",
            type=ColumnType.TEXT,
            uses=Use.LIST | Use.FILE,
        ),
        field(
            "customer_since",
            CustomerAccount.customer_since,
            "Customer since",
            label_id="customers.account.customer_since",
            type=ColumnType.DATE,
            uses=Use.LIST | Use.FILTER | Use.FILE,
            to=frozenset({CUSTOMER}),
        ),
        field(
            "closed_on",
            CustomerAccount.closed_on,
            "Customer until",
            label_id="customers.account.closed_on",
            type=ColumnType.DATE,
            uses=Use.LIST | Use.FILTER | Use.FILE,
        ),
    ),
    computed=(
        _to_reseller("reach_phone", "Phone", _reached("phone")),
        _to_reseller("reach_email", "E-mail", _reached("email")),
        _to_reseller("reach_place", "Location", _location),
        _to_staff("work_only", "E-mail check", _work_only),
    ),
    filters=(
        search("q", "display_name", "account_number"),
        equals("customer_since"),
        equals("closed_on"),
    ),
    order=(asc("display_name"), asc("id")),
    title=("display_name",),
    # A reseller sees their own customers only: who they are and how to reach
    # them, and nothing of money.
    shown_to=(
        ShownTo(
            RESELLER,
            kind_of(CustomerAccount.__table__).audience_right(RESELLER),  # type: ignore[union-attr, arg-type]
            CustomerAccount.id,
        ),
        # their own details
        ShownTo(
            CUSTOMER,
            kind_of(CustomerAccount.__table__).audience_right(CUSTOMER),  # type: ignore[union-attr, arg-type]
            CustomerAccount.id,
            need="requests",
        ),
    ),
)


def _said(value: object) -> str:
    if value is None or value is False:
        return ""
    return "1" if value is True else str(getattr(value, "value", value))


#: A question may not carry a column's name.
_CATEGORY: Final = "customer_category"
#: A file has no box to pick an area in: it says the area's name.
_AREA: Final = "address_area"
_ASK: Final = tuple(
    replace(item, name=_CATEGORY)
    if item.name == "category"
    else replace(item, kind="text", record=None)
    if item.name == _AREA
    else item
    for item in lists.CREATE.fields
    # a tick drawn only on the list's own "New customer"
    if item.name != "invite"
)


def _area_said(ctx: ListContext, said: str) -> str:
    """The id of the area that was said: its id, or the one place of that name
    an address may be entered in. The screen's box is answered only to who may
    read places, and so are a file and the API: without that right nothing is
    looked up, and whether a place is there is not told."""
    if not ctx.can(Place.__kind__.read):
        raise FieldErrors({_AREA: FIELD_ERROR_WORDS["not_found"]})
    try:
        return str(UUID(said))
    except ValueError:
        pass
    found = areas_named(ctx.db, ctx.tenant_id, said)
    if len(found) != 1:
        word = "area_twice" if found else "area_unknown"
        raise FieldErrors({_AREA: lists.REFUSED[word]})
    return str(found[0])


def _make(ctx: ListContext, values: Mapping[str, Any]) -> UUID:
    said = {
        "category" if name == _CATEGORY else name: _said(value)
        for name, value in values.items()
    }
    if area := said.get(_AREA, "").strip():
        said[_AREA] = _area_said(ctx, area)
    return UUID(lists.CREATE.command(ctx, "", said, None))


def _closed(row: Any) -> bool:
    return row.status == AccountStatus.CLOSED


def _in_the_way(ctx: ListContext, record_id: UUID) -> str:
    """Why this customer is not closed by an undo: anything that depends on
    them, also what closing on their page would only warn about."""
    found = standing.depends_on(ctx.db, ctx.tenant_id, record_id)
    return f"Something depends on it: {'; '.join(found)}." if found else ""


def _close(ctx: ListContext, item: Any, record_id: UUID, key: str, reason: str) -> None:
    """A customer an import made is closed, never removed: the number stays
    theirs. The step's own conditions may refuse."""
    if not ctx.can(lists.MANAGE):
        raise ForbiddenError("You may not close customers.")
    if said := _in_the_way(ctx, record_id):
        raise SaidRefusal(said)
    try:
        commands.act_on_customer(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            actor_party_id=UUID(ctx.actor_id),
            account_id=record_id,
            step="close",
            reason=reason,
        )
    except (Conflict, NotFound) as refused:
        # one customer's refusal; the others of the run are still closed
        raise SaidRefusal(str(refused)) from None


_KIND = record_kind(
    _DATA,
    name=T("customers.account.one", "Customer"),
    heading=T("customers.account.many", "Customers"),
    address="/customers/accounts",
    create=form(
        lists.MANAGE,
        _make,
        ask=_ASK,
        refusals=tuple(lists.REFUSED.values()),
    ),
    unindexed_rows=10_000,
    # the form looks for doubles of every kind of party (D-1456)
    asks_rights=opening_rights,
)

ACCOUNT: Final = Resource(
    code=_DATA.code,
    model=cast(Any, CustomerAccount),
    data=_DATA,
    kind=_KIND,
    # what "New customer" asks where somebody is invited with it (J13), and
    # where a file or the API names an area
    asks_rights=rights_where_installed(
        invite.INVITE_RIGHT,
        "customers.account.signin",
        invite.MANAGE_USERS,
        Place.__kind__.read,
    ),
    # no page of its own: the customer's page is the module's declared record
    record=cast(Any, None),
    web=APIRouter(),
    api=APIRouter(),
    words=(),
    taken_back=TakenBack(
        "Closed",
        "Close or correct a customer on their own page.",
        _closed,
        _close,
        stands=_in_the_way,
    ),
    headings={
        name: item.name for item in _ASK for name in (item.name, item.label.default)
    },
)
cast(Any, _DATA.reader).resource = ACCOUNT


@ACCOUNT.api.post("/api/v1/customers/accounts", name="customers_account_create")
def create_customer(
    body: dict[str, Any],
    db: Session = Depends(get_db),
    tenant: Any = Depends(require_tenant),
    party: Any = Depends(require_user_auth),
    idempotency_key: str = Header(),
) -> dict[str, Any]:
    ctx = api_context(db, tenant, party, ACCOUNT)
    given = {name: _said(value) for name, value in body.items()}
    try:
        made = send(ctx, ACCOUNT, "create", None, given, None, key=idempotency_key)
    except FieldErrors as error:
        errors = {
            name: {
                "word": e.word.message_id,
                "text": e.word.default.format(**e.params),
            }
            for name, e in error.errors.items()
        }
        raise HTTPException(422, {"errors": errors}) from None
    except (ActionForbidden, ActionNotFound):
        raise HTTPException(404, "Not available") from None
    except ActionRefused as error:
        word = error.word
        text = error.reason if word is None else word.default
        raise HTTPException(409, {"word": error.reason, "text": text}) from None
    return {"id": made}


#: What may be told to an outside address. The number and status always go; the
#: rest are each asked for. The address is the town and state, never the street.
TOLD_OUTSIDE: Any = {
    "customer": {
        "number": "account_number",
        "status": "status",
        "name": "display_name",
        "address": _location,
        "phone": _reached("phone"),
        "mail": _reached("email"),
    }
}
