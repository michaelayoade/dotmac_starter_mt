"""Reseller requests as a definition: the staff list, record page and API.

A request is sent by the reseller from the portal, never typed by
staff; staff set its status and write the note the reseller sees.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any, Final, cast
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.display import settings_display
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Use,
    action,
    choice,
    day,
    existing,
    kept,
    kind,
    lets_go,
    link,
    link_outside,
    moment,
    none,
    quantity,
    shown_to,
    steps,
    text,
)
from dotmac_kernel.doctype_resource import OwnDetail, resource
from dotmac_kernel.lists import ActionField, ActionRefused, FilterSpec, ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.needs import together
from dotmac_kernel.record_kind import action as record_action
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import RESELLER
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_party import opening_rights
from sqlalchemy import func, select
from sqlalchemy.orm import aliased

from dotmac_reseller_management import service
from dotmac_reseller_management.contracts import (
    BindCustomerAccount,
    ChangeStatus,
    CreateResellerAccount,
    PublishAuthority,
    SetParent,
)
from dotmac_reseller_management.handling import MAKE_CUSTOMER
from dotmac_reseller_management.letting_in import LET_IN, TAKE_BACK, stop_sign_in
from dotmac_reseller_management.models import (
    CoverageAnswer,
    LeadSight,
    RequestKind,
    RequestStatus,
    ResellerAccount,
    ResellerAuthorityRevision,
    ResellerCustomerAccountBinding,
    ResellerLeadSight,
    ResellerMemberBinding,
    ResellerRequest,
)

__all__ = ["ACCOUNT", "CUSTOMER_LINK", "MEMBER", "REQUEST"]

_RUNNING: Final = ("new", "reviewing", "scheduled")


def _step(code: str, label: str, start: tuple[str, ...], to: str, **more: Any) -> Any:
    right = f"reseller_management.request.{code}"
    return action(code, label, right=right, from_states=start, to=to, **more)


existing(
    ResellerAccount,
    kind(
        "reseller",
        "Reseller",
        read="reseller_management.account.read",
        change="reseller_management.account.change",
        sees=EVERYONE_WITH_THE_RIGHT,
        lifecycle=none("stopped and started by its own actions"),
        shown=(shown_to(RESELLER, fields=("name", "code", "status"), account="id"),),
        ends=kept("Customers and requests point to it; it is stopped."),
        never_from_file=(
            "A few resellers, made on the page where the organisation is picked."
        ),
    ),
    forms=True,
    name=text("Name", 200, uses=Use.LIST | Use.SEARCH | Use.CREATE | Use.CHANGE),
    code=text("Code", 80, uses=Use.LIST | Use.SEARCH | Use.CREATE),
    status=text("Status", 24, uses=Use.LIST | Use.FILTER),
)

existing(
    ResellerLeadSight,
    kind(
        "reseller_lead_sight",
        "Leads a reseller sees",
        title="sees",
        read="reseller_management.account.read",
        change="reseller_management.account.change",
        sees=EVERYONE_WITH_THE_RIGHT,
        lifecycle=none("follows the list in force"),
        ends=kept("Follows the list in force."),
        made_by=(
            "reseller_management.account.may_do_all",
            "reseller_management.account.let_in",
            "reseller_management.account.authority",
        ),
    ),
    account_id=link("reseller", "Reseller", uses=Use.LIST),
    sees=choice("Sees them", LeadSight, uses=Use.LIST),
)

existing(
    ResellerMemberBinding,
    kind(
        "reseller_member",
        "Reseller member",
        read="reseller_management.member.read",
        change="reseller_management.member.change",
        sees=EVERYONE_WITH_THE_RIGHT,
        title="member_ref",
        lifecycle=none("has access until ended"),
        ends="ended_at",
    ),
    forms=True,
    account_id=link("reseller", "Reseller", uses=Use.LIST | Use.FILTER),
    member_ref=text("Reference", 255, uses=Use.PAGE),
    bound_at=moment("Since", uses=Use.LIST),
    ended_at=moment("Ended", uses=Use.LIST),
)

existing(
    ResellerCustomerAccountBinding,
    kind(
        "reseller_customer",
        "Reseller customer",
        read="reseller_management.customer.read",
        change="reseller_management.customer.change",
        sees=EVERYONE_WITH_THE_RIGHT,
        title="customer_account_ref",
        lifecycle=none("bound until ended"),
        ends="ended_at",
        never_from_file="It lets a reseller see the customer.",
    ),
    customer_account_ref=text("Reference", 255, uses=Use.PAGE),
    forms=True,
    account_id=link("reseller", "Reseller", uses=Use.LIST | Use.CREATE | Use.FILTER),
    customer_id=link_outside(
        "customers",
        "customer",
        "Customer",
        prerequisite="customer_catalog.v1",
        uses=Use.LIST | Use.CREATE | Use.FILTER,
    ),
    bound_at=moment("Since", uses=Use.LIST),
    ended_at=moment("Ended", uses=Use.LIST),
)

existing(
    ResellerRequest,
    kind(
        "reseller_request",
        "Reseller request",
        read="reseller_management.request.read",
        change="reseller_management.request.change",
        sees=EVERYONE_WITH_THE_RIGHT,
        title="number",
        shown=(
            shown_to(
                RESELLER,
                fields=(
                    "number",
                    "status",
                    "contact_name",
                    "contact_phone",
                    "contact_email",
                    "address",
                    "customer_number",
                    "coverage",
                    "reseller_note",
                    # what we tell them; our own note is never shown
                    "reseller_answer",
                    "asks_for",
                    "ended_on",
                    "ended_why",
                ),
                account="account_id",
                creates=(
                    "asks_for",
                    "contact_name",
                    "contact_phone",
                    "contact_email",
                    "address",
                    "reseller_note",
                    "customer_number",
                ),
            ),
        ),
        lifecycle=steps(
            "status",
            start="new",
            running=_RUNNING,
            # both notes are written while a request is being handled
            open={"staff_note": ("*",), "reseller_answer": ("*",)},
            actions=(
                _step(
                    "reopen",
                    "New",
                    ("reviewing",),
                    "new",
                    undone_by="review",
                ),
                _step(
                    "review",
                    "Reviewing",
                    ("new", "scheduled"),
                    "reviewing",
                    undone_by="reopen",
                ),
                _step(
                    "schedule",
                    "Scheduled",
                    ("new", "reviewing"),
                    "scheduled",
                    undone_by="review",
                ),
                _step(
                    "complete",
                    "Completed",
                    _RUNNING,
                    "completed",
                    undone_by=(
                        "can't be undone, because the work is done: a new request is "
                        "sent"
                    ),
                ),
                lets_go(
                    _step(
                        "reject",
                        "Rejected",
                        _RUNNING,
                        "rejected",
                        undone_by="can't be undone, because a new request is sent",
                    )
                ),
                # nobody presses it: ending the customer's link does (D-1931)
                action(
                    "customer_moved",
                    "Ended",
                    right="reseller_management.request.change",
                    from_states=_RUNNING,
                    to="ended",
                    job_only=True,
                    follows=("link_ended",),
                    undone_by="can't be undone, because the customer has left them",
                    inside=("dotmac_reseller_management.service:end_customer_binding",),
                ),
            ),
        ),
        ends=kept("What was asked and answered."),
        must=(together("latitude", "longitude"),),
    ),
    forms=True,
    account_id=link("reseller", "Reseller", uses=Use.LIST | Use.FILTER),
    status=choice("Status", RequestStatus, uses=Use.LIST | Use.FILTER),
    contact_name=text("Contact name", 200, uses=Use.LIST | Use.SEARCH),
    contact_phone=text("Contact phone", 60, uses=Use.LIST | Use.SEARCH),
    contact_email=text("Contact e-mail", 320, uses=Use.PAGE),
    customer_account_ref=text("Customer", 255, uses=Use.PAGE),
    customer_number=text("Customer number", 40, uses=Use.LIST | Use.SEARCH),
    latitude=quantity("Latitude", uses=Use.PAGE | Use.CHANGE),
    longitude=quantity("Longitude", uses=Use.PAGE | Use.CHANGE),
    address=text("Address", 500, uses=Use.LIST),
    coverage=choice("Coverage", CoverageAnswer, uses=Use.LIST | Use.FILTER),
    reseller_note=text("Reseller's note", uses=Use.PAGE),
    asks_for=choice("Asks for", RequestKind, uses=Use.LIST | Use.FILTER),
    reseller_answer=text("Answer to the reseller", uses=Use.CHANGE),
    ended_on=day("Ended on", uses=Use.LIST),
    ended_why=text("Why it ended", 200, uses=Use.LIST),
    staff_note=text("Staff note, not shown to the reseller", uses=Use.CHANGE),
)


def _persons(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """The names of the people bound, for the rows shown."""
    refs = {
        row.id: row.member_ref
        for row in db.execute(
            select(ResellerMemberBinding.id, ResellerMemberBinding.member_ref).where(
                ResellerMemberBinding.tenant_id == scope.tenant_id,
                ResellerMemberBinding.id.in_(ids),
            )
        )
    }
    names = {
        str(key): name
        for key, name in db.execute(
            select(Party.id, Party.display_name).where(
                Party.tenant_id == scope.tenant_id,
                Party.id.in_([UUID(r) for r in refs.values() if _is_uuid(r)]),
            )
        )
    }
    return {key: names.get(ref, ref) for key, ref in refs.items()}


def _is_uuid(value: str) -> bool:
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def _by(column: str, record: str, label: str) -> FilterSpec:
    """A link a record page lists by: the filter names the kind it points at."""
    words = T(f"reseller_management.filter.{column}", label)
    return FilterSpec(column, words, common=False, record=record)


_REFUSED: Final = T(
    "reseller_management.refused", "This is not possible for this reseller now"
)
_EXISTS: Final = T(
    "reseller_management.exists", "This code or organisation is already a reseller"
)
_TAKEN: Final = T(
    "reseller_management.taken", "This is already bound to another reseller"
)
_WHY: Final = ActionField(
    "why", T("reseller_management.why", "Why"), kind="textarea", required=True
)
#: What refusing the module's own command may raise.
_NO: Final = (service.ContractError, service.Conflict, service.NotFound, ValueError)


def _evidence(ctx: ListContext, why: str = "") -> str:
    """Who did it, and why where asked: kept on the binding or in the event."""
    return f"staff:{ctx.actor_id} {why}".strip()[:255]


def _make_account(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    try:
        service.create_account(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=CreateResellerAccount(
                str(values.get("code") or ""),
                str(values.get("name") or ""),
                str(values.get("organisation") or ""),
            ),
            recorded_at=ctx.now,
            account_id=record_id,
        )
    except _NO:
        raise ActionRefused(_EXISTS) from None
    return record_id


def _rename(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = ctx.db.get(ResellerAccount, record_id)
    name = str(values.get("name") or "").strip()
    if row is None or row.tenant_id != ctx.tenant_id or not name:
        raise ActionRefused(_REFUSED)
    row.name = name
    row.updated_at = ctx.now
    ctx.db.flush()


def _status(target: str) -> Any:
    def run(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        try:
            service.transition_account(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                command=ChangeStatus(
                    record_id,
                    target,
                    _evidence(ctx, str(values.get("why") or "")),
                ),
                recorded_at=ctx.now,
            )
        except (*_NO, service.InvalidTransition):
            raise ActionRefused(_REFUSED) from None

    return run


def _account_action(code: str, label: str, target: str, confirm: str) -> Any:
    return record_action(
        code,
        T(f"reseller_management.account.{code}", label),
        "reseller_management.account.change",
        _status(target),
        ask=(_WHY,),
        confirm=T(f"reseller_management.account.{code}.effect", confirm),
        refusals=(_REFUSED,),
    )


def _set_parent(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    parent = str(values.get("under") or "").strip()
    try:
        service.set_parent(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=SetParent(
                record_id, UUID(parent) if parent else None, _evidence(ctx)
            ),
            recorded_at=ctx.now,
        )
    except _NO:
        raise ActionRefused(_REFUSED) from None


_UNKNOWN_CODE: Final = T(
    "reseller_management.account.unknown_code", "Nothing asks one of these codes"
)


def _authority(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """What the reseller may do, as a list of codes. A new list replaces the
    last; every list is kept."""
    codes = tuple(str(values.get("may_do") or "").lower().replace(",", " ").split())
    if set(codes) - set(service.MAY_DO):
        raise ActionRefused(_UNKNOWN_CODE)
    try:
        service.publish_authority(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=PublishAuthority(
                record_id, codes, f"{_evidence(ctx)} {ctx.now.isoformat()}"[:255]
            ),
            recorded_at=ctx.now,
        )
    except _NO:
        raise ActionRefused(_REFUSED) from None


def _everything(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    try:
        service.give_everything(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            account_id=record_id,
            evidence_ref=f"{_evidence(ctx)} {ctx.now.isoformat()}"[:255],
            recorded_at=ctx.now,
        )
    except _NO:
        raise ActionRefused(_REFUSED) from None


def _held(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    rows = db.execute(
        select(ResellerAccount.id, ResellerAuthorityRevision.authority_codes)
        .join(
            ResellerAuthorityRevision,
            (ResellerAuthorityRevision.tenant_id == ResellerAccount.tenant_id)
            & (
                ResellerAuthorityRevision.id
                == ResellerAccount.current_authority_revision_id
            ),
        )
        .where(
            ResellerAccount.tenant_id == scope.tenant_id, ResellerAccount.id.in_(ids)
        )
    )
    return {row_id: ", ".join(codes) for row_id, codes in rows}


def _parents(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    parent = aliased(ResellerAccount)
    rows = db.execute(
        select(ResellerAccount.id, parent.name)
        .join(
            parent,
            (parent.tenant_id == ResellerAccount.tenant_id)
            & (parent.id == ResellerAccount.parent_account_id),
        )
        .where(
            ResellerAccount.tenant_id == scope.tenant_id, ResellerAccount.id.in_(ids)
        )
    )
    return dict(rows.all())


#: Orders and money of the reseller's own customers, handed over by the
#: application that has them: ``(db, tenant_id, accounts, periods)``.
MONTH_FIGURES: list[Callable[..., list[tuple[str, str]]]] = []


def _month_figures(ctx: ListContext, accounts: Any) -> OwnDetail:
    """This month and the one before, in the company's time, over the
    reseller's own accounts and nothing else: customers held now, those who
    came in each month and are still theirs, and the requests they sent."""
    zone = settings_display(ctx.db, ctx.tenant_id).timezone
    today = ctx.now.astimezone(zone).date()
    this = datetime(today.year, today.month, 1, tzinfo=zone)
    last = (this - timedelta(days=1)).replace(day=1)
    bound = ResellerCustomerAccountBinding
    held = (
        bound.tenant_id == ctx.tenant_id,
        bound.account_id.in_(accounts),
        bound.customer_id.in_(accounts),
        bound.ended_at.is_(None),
    )
    asked = (
        ResellerRequest.tenant_id == ctx.tenant_id,
        ResellerRequest.account_id.in_(accounts),
    )

    def count(model: Any, *where: Any) -> str:
        return str(ctx.db.scalar(select(func.count()).select_from(model).where(*where)))

    periods = (("this month", this, None), ("last month", last, this))
    elsewhere = [
        figure
        for read in MONTH_FIGURES
        for figure in read(ctx.db, ctx.tenant_id, accounts, periods)
    ]
    return OwnDetail(
        figures=(
            ("Customers now", count(bound, *held)),
            ("Came this month", count(bound, *held, bound.bound_at >= this)),
            (
                "Came last month",
                count(bound, *held, bound.bound_at >= last, bound.bound_at < this),
            ),
            (
                "Requests this month",
                count(ResellerRequest, *asked, ResellerRequest.created_at >= this),
            ),
            (
                "Requests last month",
                count(
                    ResellerRequest,
                    *asked,
                    ResellerRequest.created_at >= last,
                    ResellerRequest.created_at < this,
                ),
            ),
            *elsewhere,
        )
    )


ACCOUNT: Final = resource(
    cast(Any, ResellerAccount),
    # the box "Organisation" reads persons
    asks_rights=rights_where_installed("party.party.read", "party.see_all"),
    outside_figures={RESELLER: _month_figures},
    create=_make_account,
    change=_rename,
    refusals=(_EXISTS, _REFUSED),
    computed=(
        computed("parent_name", "Under", _parents),
        computed("may_do_now", "May do", _held),
    ),
    ask=(
        ActionField(
            "organisation",
            T("reseller_management.organisation", "Organisation"),
            kind="record",
            record="party",
            required=True,
        ),
    ),
    actions=(
        LET_IN,
        TAKE_BACK,
        _account_action(
            "suspend",
            "Suspend",
            "suspended",
            "Its people reach nothing until it is activated again.",
        ),
        _account_action(
            "activate", "Activate", "active", "Its people reach their customers again."
        ),
        _account_action(
            "retire", "Retire", "retired", "This is final: it cannot be reopened."
        ),
        record_action(
            "set_parent",
            T("reseller_management.account.set_parent", "Place under a reseller"),
            "reseller_management.account.change",
            _set_parent,
            ask=(
                ActionField(
                    "under",
                    T("reseller_management.account.under", "Parent reseller"),
                    kind="record",
                    record="reseller",
                ),
            ),
            confirm=T(
                "reseller_management.account.set_parent.effect",
                "Empty puts it under none",
            ),
            refusals=(_REFUSED,),
        ),
        record_action(
            "may_do_all",
            T(
                "reseller_management.account.may_do_all",
                "Everything a reseller may do today",
            ),
            "reseller_management.account.change",
            _everything,
            confirm=T(
                "reseller_management.account.may_do_all.effect",
                "They see their customers and may ask for new ones and for changes. "
                "This replaces what they may do now",
            ),
            refusals=(_REFUSED,),
        ),
        record_action(
            "authority",
            T("reseller_management.account.authority", "Say what they may do"),
            "reseller_management.account.change",
            _authority,
            ask=(
                ActionField(
                    "may_do",
                    T("reseller_management.account.may_do", "Codes, comma between"),
                    "textarea",
                ),
            ),
            confirm=T(
                "reseller_management.account.authority.effect",
                "This replaces what they may do now. Codes: reseller.customers.see, "
                "reseller.request.new, reseller.request.change",
            ),
            refusals=(_REFUSED, _UNKNOWN_CODE),
        ),
    ),
)


def _make_link(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    try:
        row = service.bind_customer_account(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=BindCustomerAccount(
                values["account_id"],
                str(values.get("customer_id") or ""),
                _evidence(ctx),
            ),
            recorded_at=ctx.now,
        )
    except _NO:
        raise ActionRefused(_TAKEN) from None
    return row.id


def _ending(
    model: Any,
    ref: str,
    end: Callable[..., None],
    then: Callable[[ListContext, str], None] | None = None,
) -> Any:
    def run(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        row = ctx.db.get(model, record_id)
        if row is None or row.tenant_id != ctx.tenant_id or row.ended_at is not None:
            raise ActionRefused(_REFUSED)
        end(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            evidence_ref=_evidence(ctx, str(values.get("why") or "")),
            ended_at=ctx.now,
            **{ref: getattr(row, ref)},
        )
        if then is not None:
            then(ctx, getattr(row, ref))

    return run


def _end_action(right: str, confirm: str, run: Any) -> Any:
    return record_action(
        "end",
        T("reseller_management.end", "End"),
        right,
        run,
        ask=(_WHY,),
        confirm=T(f"{right}.end.effect", confirm),
        refusals=(_REFUSED,),
    )


MEMBER: Final = resource(
    # made only by "Let this person in", with the sign-in
    cast(Any, ResellerMemberBinding),
    changes=False,
    refusals=(_REFUSED,),
    computed=(computed("person_name", "Person", _persons),),
    actions=(
        _end_action(
            "reseller_management.member.change",
            "This person reaches nothing of this reseller from now on.",
            _ending(
                ResellerMemberBinding,
                "member_ref",
                service.end_member_binding,
                stop_sign_in,
            ),
        ),
    ),
    filter_words=(_by("account_id", "reseller", "Reseller"),),
)
CUSTOMER_LINK: Final = resource(
    cast(Any, ResellerCustomerAccountBinding),
    create=_make_link,
    changes=False,
    refusals=(_TAKEN, _REFUSED),
    actions=(
        _end_action(
            "reseller_management.customer.change",
            "The customer is no longer this reseller's.",
            _ending(
                ResellerCustomerAccountBinding,
                "customer_account_ref",
                service.end_customer_binding,
            ),
        ),
    ),
    filter_words=(
        _by("account_id", "reseller", "Reseller"),
        _by("customer_id", "customer", "Customer"),
    ),
)
_NOT_SENT: Final = T(
    "reseller_management.not_sent",
    "Give your customer's number, or a contact name and phone number",
)


_NO_POINT: Final = T(
    "reseller_management.no_point", "Give a latitude and a longitude on the map"
)
_ENDED: Final = T(
    "reseller_management.request.ended",
    "This request ended: the customer is no longer theirs",
)


#: ``told(ctx, request, what)``: the organisation's messages, where composed.
#: ``what`` is ``"sent"`` or ``"answered"``; a step is heard from the kernel.
TOLD: list[Callable[[ListContext, ResellerRequest, str], None]] = []


def _told(ctx: ListContext, request: ResellerRequest, what: str) -> None:
    for tell in TOLD:
        tell(ctx, request, what)


def _send(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """From the reseller's portal: the module's own command, as the person. A
    customer is named by number and looked up under the reseller's binding."""
    scope = TenantScope(ctx.tenant_id)
    number = str(values.get("customer_number") or "").strip()
    try:
        ref, name = (
            service.own_customer_by_number(
                ctx.db, scope=scope, account_id=values["account_id"], number=number
            )
            if number
            else (None, None)
        )
        made = service.send_request(
            ctx.db,
            scope=scope,
            member_ref=ctx.actor_id,
            command=service.NewRequest(
                contact_name=values.get("contact_name") or name,
                customer_account_ref=ref,
                customer_number=number or None,
                contact_phone=values.get("contact_phone"),
                contact_email=values.get("contact_email"),
                address=values.get("address"),
                note=values.get("reseller_note"),
                asks_for=str(values.get("asks_for") or RequestKind.NEW),
            ),
            record_id=record_id,
        )
    except (service.ContractError, service.NotFound):
        raise ActionRefused(_NOT_SENT) from None
    _told(ctx, made, "sent")
    return made.id


def _change(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = ctx.db.get(ResellerRequest, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(_NO_POINT)
    # nothing is said to the reseller, or done, once it ended with the customer
    if row.status == RequestStatus.ENDED and set(values) - {"staff_note"}:
        raise ActionRefused(_ENDED)
    answered = values.get("reseller_answer")
    answered = bool(answered) and answered != row.reseller_answer
    for name in ("staff_note", "reseller_answer"):
        if name in values:
            setattr(row, name, values[name])
    if answered:
        _told(ctx, row, "answered")
    try:
        service.place_request(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            request_id=record_id,
            latitude=values.get("latitude", row.latitude),
            longitude=values.get("longitude", row.longitude),
        )
    except (service.ContractError, service.NotFound):
        raise ActionRefused(_NO_POINT) from None
    ctx.db.flush()


REQUEST: Final = resource(
    cast(Any, ResellerRequest),
    sent_by=_send,
    change=_change,
    actions=(MAKE_CUSTOMER,),
    # likely doubles are looked for among every kind of party (D-1456)
    asks_rights=opening_rights,
    refusals=(_NOT_SENT, _NO_POINT, _ENDED),
    filter_words=(_by("account_id", "reseller", "Reseller"),),
)
