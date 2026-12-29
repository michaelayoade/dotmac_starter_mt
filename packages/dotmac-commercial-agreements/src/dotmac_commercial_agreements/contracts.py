"""Customer contracts for staff: the record, its services and versions, notice."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime
from functools import partial
from typing import Any, Final, cast
from uuid import UUID, uuid4

from dotmac_kernel import record_actions
from dotmac_kernel.commands import Key
from dotmac_kernel.dataset_query import among, computed
from dotmac_kernel.display import company_day, load_display
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Use,
    action,
    choice,
    day,
    existing,
    flag,
    kept,
    kind,
    lets_go,
    link,
    moment,
    none,
    reference,
    shown_to,
    steps,
    text,
    whole,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionField, ActionRefused, FilterSpec, ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.record_actions import Step
from dotmac_kernel.record_kind import action as record_action
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_kernel.web_surfaces import CUSTOMER
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.wording import WORDING_DOMAIN, words_key
from sqlalchemy import and_, func, select
from sqlalchemy import text as text_sql
from sqlalchemy.orm import object_session

from dotmac_commercial_agreements import contract_link
from dotmac_commercial_agreements.contract_models import (
    ContractService,
    ContractStatus,
    ContractVersion,
    ContractWording,
    CustomerContract,
    NoticeBy,
    WordingStatus,
)
from dotmac_commercial_agreements.contract_rules import (
    OPEN,
    last_day,
    may_renew,
    next_end,
    renewal_due,
    signed,
    signed_end,
)
from dotmac_commercial_agreements.ports import CUSTOMER_PARTY

__all__ = ["CONTRACT_RESOURCES", "CUSTOMER_PARTY", "SERVICE", "wire_steps"]

READ: Final = "commercial_agreements.contract.read"
CHANGE: Final = "commercial_agreements.contract.change"
#: The customer's own two steps carry this: staff hold it through no role, so
#: their buttons are the customer's alone.
SELF: Final = "commercial_agreements.contract.self"

#: What subscriptions say of one: ``(db, tenant id, subscription id)`` gives
#: ``(customer id, ended)``, or None. Filled by a composition; without it no
#: subscription can be named.
SERVICE: Final[list[Callable[[Any, UUID, UUID], tuple[UUID | None, bool] | None]]] = []
#: ``(ctx, service ids, day, *, reason, key) -> {id: why not}``, handed over by
#: the application that has the services. Empty: the question is not there.
END_SERVICES: list[Callable[..., Mapping[UUID, str]]] = []
#: ``(ctx, *, reason, key)``: drops the ends set with that key.
END_TAKEN_BACK: list[Callable[..., Mapping[UUID, str]]] = []
#: ``(db, tenant_id, service ids) -> how many have a day set to end``.
ENDS_PLANNED: list[Callable[[Any, UUID, list[UUID]], int]] = []

_WORD: Final = "commercial_agreements.contract_text."
#: The fixed lines of a contract text; a company renames them like other words.
TEXT_WORDS: Final = tuple(
    T(f"{_WORD}{key}", value)
    for key, value in (
        ("heading", "Contract {number}: {title}"),
        ("start", "Start: {value}"),
        ("end", "End: {value}"),
        ("renews", "Renews every, months: {value}"),
        ("notice", "Notice, days: {value}"),
        ("services", "Services:"),
    )
)


def _line(db: Any, tenant_id: UUID, key: str, **said: object) -> str:
    held = resolve_value(
        db,
        WORDING_DOMAIN,
        words_key("commercial_agreements"),
        tenant_id=tenant_id,
        default={},
    )
    word = next(w for w in TEXT_WORDS if w.message_id == f"{_WORD}{key}")
    line = str(dict(held or {}).get(word.message_id) or word.default)
    for name, value in said.items():
        line = line.replace("{" + name + "}", str(value))
    return line


_NOT_NOW: Final = T("commercial_agreements.contract.refused_now", "Not possible now")
_DATES: Final = T(
    "commercial_agreements.contract.dates",
    "The end can't be before the start, and only a term with an end renews",
)
_CUSTOMER: Final = T(
    "commercial_agreements.contract.customer", "Say whose contract it is"
)
_NO_NOTICE: Final = T(
    "commercial_agreements.contract_service.no_notice",
    "No notice runs on its contract",
)
_NOT_OURS_TO_END: Final = T(
    "commercial_agreements.contract_service.no_service",
    "No service is kept for this line",
)
_NOT_THEIRS: Final = T(
    "commercial_agreements.contract.not_theirs",
    "That subscription is not this customer's",
)
_RENEWAL_OFF: Final = T(
    "commercial_agreements.contract.renewal_off",
    "Contracts don't renew by themselves here: switch that on, with the days the "
    "customer is told, or leave the months at 0",
)
_WRONG_DAY: Final = T(
    "commercial_agreements.contract.notice_day",
    "The notice can't be from a day to come or before the start",
)

_SEEN: Final = Use.LIST | Use.CREATE

#: What a wording may leave to be filled, as ``{customer_name}``.
_FIELDS: Final = (
    "customer_name",
    "contract_number",
    "contract_title",
    "start_date",
    "end_date",
    "renews_months",
    "notice_days",
    "services",
)
_FIELD: Final = re.compile(r"\{([a-z_]+)\}")
_NO_FIELD: Final = T(
    "commercial_agreements.contract_wording.field",
    "The wording asks for something that can't be filled. It may use "
    + ", ".join("{" + name + "}" for name in _FIELDS),
)
_NO_WORDING: Final = T(
    "commercial_agreements.contract_wording.none", "That wording is not published"
)


def _unknown_field(_locked: object, record: Any) -> str | None:
    if any(name not in _FIELDS for name in _FIELD.findall(record.body)):
        return str(_NO_FIELD.default)
    return None


def _publishes(_locked: object, record: Any, _act: Any, _now: datetime) -> tuple:
    db = _db(record)
    same = (
        ContractWording.tenant_id == record.tenant_id,
        ContractWording.name == record.name,
    )
    # two drafts of one name published together take turns, so neither fails
    if db.get_bind().dialect.name == "postgresql":
        db.execute(
            text_sql("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"contract_wording:{record.tenant_id}:{record.name}"},
        )
    record.version = (
        db.scalar(select(func.max(ContractWording.version)).where(*same)) or 0
    ) + 1
    return ()


existing(
    ContractWording,
    kind(
        "contract_wording",
        "Contract wording",
        read="commercial_agreements.contract_wording.read",
        change="commercial_agreements.contract_wording.change",
        lifecycle=steps(
            "status",
            start=WordingStatus.DRAFT.value,
            actions=(
                action(
                    "publish",
                    "Publish",
                    right="commercial_agreements.contract_wording.change",
                    from_states=("draft",),
                    to="published",
                    warns="Publish this wording? It cannot be changed afterwards.",
                    undone_by="withdraw",
                ),
                lets_go(
                    action(
                        "withdraw",
                        "Withdraw",
                        right="commercial_agreements.contract_wording.change",
                        from_states=("published",),
                        to="withdrawn",
                        warns="Offer it to no further contract?",
                        undone_by="nothing: publish a new version",
                    )
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends=kept("A wording is withdrawn; contracts made with it keep it."),
    ),
    forms=True,
    name=text("Name", 120, uses=_SEEN | Use.CHANGE | Use.SEARCH | Use.FILTER),
    version=whole("Version", minimum=1, uses=Use.LIST),
    body=text("Text", uses=Use.PAGE | Use.CREATE | Use.CHANGE),
    status=choice("Status", WordingStatus, uses=Use.LIST | Use.FILTER),
)

existing(
    CustomerContract,
    kind(
        "customer_contract",
        "Customer contract",
        read=READ,
        change=CHANGE,
        lifecycle=steps(
            "status",
            start=ContractStatus.OPEN.value,
            actions=(
                lets_go(
                    action(
                        "give_notice",
                        "Record notice",
                        right=CHANGE,
                        from_states=("open",),
                        to="notice",
                        ask={
                            "given_by": choice("Given by", NoticeBy),
                            "received_on": day("Received on"),
                            "what_came": text("The letter or mail (reference)", 300),
                        },
                        warns="The services under it run on after the last day.",
                        undone_by="keep",
                    )
                ),
                lets_go(
                    action(
                        "customer_notice",
                        "Give notice",
                        right=SELF,
                        from_states=("open",),
                        to="notice",
                        ask={"said": text("Why (if you like)", 300)},
                        optional=("said",),
                        warns=(
                            "Give notice from today? The last day is the one shown. "
                            "Your services run on after it."
                        ),
                        undone_by="customer_keep",
                    )
                ),
                action(
                    "customer_keep",
                    "Take my notice back",
                    right=SELF,
                    from_states=("notice",),
                    to="open",
                    warns="The contract runs on. Take your notice back?",
                    undone_by="customer_notice",
                ),
                action(
                    "renew",
                    "Renew for another term",
                    right=CHANGE,
                    from_states=("open",),
                    warns="Renew it? The customer is bound for another term.",
                    undone_by=(
                        "can't be undone, because a renewal is a new term the "
                        "customer was given"
                    ),
                ),
                action(
                    "keep",
                    "Take the notice back",
                    right=CHANGE,
                    from_states=("notice",),
                    to="open",
                    warns="The contract runs on. Take the notice back?",
                    undone_by="give_notice",
                ),
                lets_go(
                    action(
                        "cancel",
                        "Cancel the draft",
                        right=CHANGE,
                        from_states=("open",),
                        to="cancelled",
                        warns="It can no longer be signed. Cancel it?",
                        undone_by="can't be undone, because a contract that has ended stays "
                        "ended; a new one is agreed",
                    )
                ),
                lets_go(
                    action(
                        "end",
                        "End it",
                        right=CHANGE,
                        from_states=("open", "notice"),
                        to="ended",
                        warns="Mark this contract as ended?",
                        undone_by="can't be undone, because a contract that has ended stays "
                        "ended; a new one is agreed",
                    )
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="number",
        # the letter of a notice, a signed paper: staff add them in any state
        files=("open", "notice", "ended", "cancelled"),
        shown=(
            shown_to(
                CUSTOMER,
                fields=(
                    "number",
                    "title",
                    "starts_on",
                    "ends_on",
                    "notice_days",
                    "status",
                    "last_day",
                    "if_today",
                ),
                account="customer_id",
                actions=("customer_notice", "customer_keep"),
                own_only="only the account's own sign-in sees and ends a contract",
                named="My contracts",
                starts_on=("customer_notice", "customer_keep"),
                area="documents",
            ),
        ),
        never_from_file=(
            "An open contract writes to the customer by itself before it renews."
        ),
        ends=kept("A contract is cancelled or ended; it stays."),
    ),
    forms=True,
    customer_id=reference(
        "Customer",
        why="the customer's account",
        of="customers.customer",
        uses=_SEEN | Use.FILTER,
    ),
    title=text("Title", 200, uses=_SEEN | Use.SEARCH),
    starts_on=day("Starts", uses=_SEEN),
    ends_on=day("Ends", uses=_SEEN | Use.FILTER | Use.SORT),
    renews_months=whole("Renews every, months", minimum=0, uses=_SEEN),
    notice_days=whole("Notice, days", minimum=0, uses=_SEEN),
    status=choice("Status", ContractStatus, uses=Use.LIST | Use.FILTER),
    notice_on=day("Notice received", uses=Use.PAGE),
    notice_by=choice("Notice by", NoticeBy, uses=Use.PAGE),
    notice_ref=text("Notice came by", 300, uses=Use.PAGE),
    last_day=day("Last day", uses=Use.LIST | Use.FILTER | Use.SORT),
    wording_id=link("contract_wording", "Wording", uses=_SEEN),
)

existing(
    ContractService,
    kind(
        "contract_service",
        "Contract service",
        read="commercial_agreements.contract_service.read",
        change="commercial_agreements.contract_service.change",
        lifecycle=none("on the contract until taken off"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="description",
        ends="removed_on",
    ),
    forms=True,
    contract_id=link("customer_contract", "Contract", uses=_SEEN | Use.FILTER),
    subscription_id=reference(
        "Subscription",
        why="the service under the contract",
        of="subscriptions.subscription",
        uses=_SEEN,
    ),
    description=text("Service", 300, uses=_SEEN),
    removed_on=day("Taken off", uses=Use.LIST),
)

existing(
    ContractVersion,
    kind(
        "contract_version",
        "Contract version",
        read="commercial_agreements.contract_version.read",
        change="commercial_agreements.contract_version.change",
        lifecycle=none("waits for its signature, then never changes"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="version",
        no_import="made by the contract's own action",
        ends=kept("The text as it was to be signed."),
    ),
    contract_id=link("customer_contract", "Contract", uses=Use.LIST | Use.FILTER),
    version=whole("Version", minimum=1, uses=Use.LIST),
    body=text("Text", uses=Use.PAGE),
    signed_at=moment("Signed on", uses=Use.LIST),
    signed_name=text("Signed by", 200, uses=Use.LIST),
    wording_id=link("contract_wording", "From wording", uses=Use.PAGE),
    changed_wording=flag("Changed for this contract", False, uses=Use.LIST),
)


def _contract(
    ctx: ListContext, record_id: UUID, *, lock: bool = True
) -> CustomerContract:
    query = select(CustomerContract).where(
        CustomerContract.tenant_id == ctx.tenant_id,
        CustomerContract.id == record_id,
    )
    row = ctx.db.scalar(query.with_for_update() if lock else query)
    if row is None:
        raise ActionRefused(_NOT_NOW)
    return row


def _term(ctx: ListContext, starts_on: date, ends_on: date | None, renews: int) -> None:
    if (ends_on is not None and ends_on < starts_on) or (renews and ends_on is None):
        raise ActionRefused(_DATES)
    if renews and not may_renew(ctx.db, ctx.tenant_id):
        raise ActionRefused(_RENEWAL_OFF)


def _day(value: Any) -> date | None:
    if not value:
        return None
    return date.fromisoformat(value) if isinstance(value, str) else value


def _make(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    held = dict(values)
    if not held.get("customer_id"):
        raise ActionRefused(_CUSTOMER)
    held["renews_months"] = int(held.get("renews_months") or 0)
    held["notice_days"] = int(held.get("notice_days") or 0)
    _term(ctx, held["starts_on"], held.get("ends_on"), held["renews_months"])
    if held.get("wording_id"):
        _published(ctx, UUID(str(held["wording_id"])))
    ctx.db.add(
        CustomerContract(
            id=record_id,
            tenant_id=ctx.tenant_id,
            status=ContractStatus.OPEN.value,
            **held,
        )
    )
    ctx.db.flush()
    return record_id


def _services(ctx: ListContext, row: CustomerContract) -> list[str]:
    return list(
        ctx.db.scalars(
            select(ContractService.description)
            .where(
                ContractService.tenant_id == ctx.tenant_id,
                ContractService.contract_id == row.id,
                ContractService.removed_on.is_(None),
            )
            .order_by(ContractService.created_at, ContractService.id)
        )
    )


def _published(
    ctx: ListContext, wording_id: UUID, *, held: bool = False
) -> ContractWording:
    """A wording to make text from: published, or, for a contract that already
    has it (``held``), withdrawn too. Withdrawing stops new contracts only."""
    wanted = {WordingStatus.PUBLISHED.value}
    if held:
        wanted.add(WordingStatus.WITHDRAWN.value)
    found = ctx.db.get(ContractWording, wording_id)
    if found is None or found.tenant_id != ctx.tenant_id or found.status not in wanted:
        raise ActionRefused(_NO_WORDING)
    return found


def _filled(
    ctx: ListContext,
    row: CustomerContract,
    terms: Mapping[str, Any],
    words: str,
) -> str:
    """The wording with this contract's own facts. What can't be filled is
    refused: nobody is asked to sign a gap."""
    named = dict.fromkeys(_FIELD.findall(words))
    if any(name not in _FIELDS for name in named):
        raise ActionRefused(_NO_FIELD)
    customer = ""
    if "customer_name" in named:
        party = (
            CUSTOMER_PARTY[0](ctx.db, ctx.tenant_id, row.customer_id)
            if CUSTOMER_PARTY and row.customer_id
            else None
        )
        person = None if party is None else ctx.db.get(Party, party)
        if person is None:
            raise ActionRefused(_CUSTOMER)
        customer = str(person.display_name)
    shown = load_display(ctx.db, ctx.tenant_id).date_format
    facts = {
        "customer_name": customer,
        "contract_number": row.number,
        "contract_title": row.title,
        "start_date": row.starts_on.strftime(shown),
        "end_date": terms["ends_on"].strftime(shown) if terms["ends_on"] else "-",
        "renews_months": str(terms["renews_months"]),
        "notice_days": str(terms["notice_days"]),
        "services": "\n".join(f"- {one}" for one in _services(ctx, row)),
    }
    return _FIELD.sub(lambda found: facts[found.group(1)], words)


def _plain(words: Any) -> str:
    return str(words or "").replace("\r\n", "\n").strip()


def _last_version(ctx: ListContext, row: CustomerContract) -> ContractVersion | None:
    return ctx.db.scalar(
        select(ContractVersion)
        .where(
            ContractVersion.tenant_id == ctx.tenant_id,
            ContractVersion.contract_id == row.id,
        )
        .order_by(ContractVersion.version.desc())
        .limit(1)
    )


def _offered(ctx: ListContext, row: CustomerContract) -> str:
    """What the question starts from: the chosen wording, or the last text where
    it was written or changed by hand. A wording keeps its names (``{end_date}``
    and the others): they are filled when it is pressed, so no old date or list
    of services is signed beside a new one."""
    last = _last_version(ctx, row)
    held = "" if last is None else last.wording
    if row.wording_id is None or (
        last is not None and last.wording_id == row.wording_id and last.changed_wording
    ):
        return held
    wording = ctx.db.get(ContractWording, row.wording_id)
    if wording is None or wording.tenant_id != ctx.tenant_id:
        return held
    return _plain(wording.body)


def _text(ctx: ListContext, row: CustomerContract, terms: Mapping[str, Any]) -> str:
    services = _services(ctx, row)
    line = partial(_line, ctx.db, ctx.tenant_id)
    shown = load_display(ctx.db, ctx.tenant_id).date_format
    ends = terms["ends_on"].strftime(shown) if terms["ends_on"] else "-"
    return "\n".join(
        (
            line("heading", number=row.number, title=row.title),
            line("start", value=row.starts_on.strftime(shown)),
            line("end", value=ends),
            line("renews", value=terms["renews_months"]),
            line("notice", value=terms["notice_days"]),
            line("services"),
            *(f"- {one}" for one in services),
            "",
            str(terms["wording"]),
        )
    )


def _new_version(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = _contract(ctx, record_id)
    if row.status not in OPEN:
        raise ActionRefused(_NOT_NOW)
    terms = {
        "wording": _plain(values.get("wording")),
        "ends_on": _day(values.get("new_end")),
        "renews_months": int(values.get("new_renews") or 0),
        "notice_days": int(values.get("new_notice") or 0),
    }
    if not terms["wording"] or min(terms["renews_months"], terms["notice_days"]) < 0:
        raise ActionRefused(_NOT_NOW)
    _term(ctx, row.starts_on, terms["ends_on"], terms["renews_months"])
    if row.wording_id is not None:
        body = _published(ctx, row.wording_id, held=True).body
        made = _plain(_filled(ctx, row, terms, body))
        terms["wording"] = _plain(_filled(ctx, row, terms, terms["wording"]))
        terms["wording_id"] = row.wording_id
        terms["changed_wording"] = terms["wording"] != made
    newest = ctx.db.scalar(
        select(func.max(ContractVersion.version)).where(
            ContractVersion.tenant_id == ctx.tenant_id,
            ContractVersion.contract_id == row.id,
        )
    )
    ctx.db.add(
        ContractVersion(
            id=uuid4(),
            tenant_id=ctx.tenant_id,
            contract_id=row.id,
            version=(newest or 0) + 1,
            body=_text(ctx, row, terms),
            **terms,
        )
    )
    ctx.db.flush()


def _version_now(ctx: ListContext, record_id: UUID) -> dict[str, Any]:
    # asked for every contract a list shows: nothing is locked to be looked at
    row = _contract(ctx, record_id, lock=False)
    return {
        "wording": _offered(ctx, row),
        "new_end": row.ends_on.isoformat() if row.ends_on else "",
        "new_renews": row.renews_months,
        "new_notice": row.notice_days,
    }


def _db(record: Any) -> Any:
    db = object_session(record)
    assert db is not None
    return db


def _ended_service(db: Any, row: Any) -> bool:
    lines = db.scalars(
        select(ContractService.subscription_id).where(
            ContractService.tenant_id == row.tenant_id,
            ContractService.contract_id == row.id,
            ContractService.removed_on.is_(None),
            ContractService.subscription_id.is_not(None),
        )
    )
    for wanted in lines:
        said = SERVICE[0](db, row.tenant_id, wanted) if SERVICE else None
        # one that can't be asked about counts as ended
        if said is None or said[1]:
            return True
    return False


def _not_signed(_locked: object, record: Any) -> str | None:
    if not signed(_db(record), record.tenant_id, record.id):
        return "Nobody has signed it: cancel it instead."
    return None


def _was_signed(_locked: object, record: Any) -> str | None:
    if signed(_db(record), record.tenant_id, record.id):
        return "A signed contract is ended by notice."
    return None


def _gives_notice(_locked: object, record: Any, act: Any, now: datetime) -> tuple:
    db = _db(record)
    received = _day(act.values.get("received_on"))
    today = company_day(db, record.tenant_id, now)
    if received is None or received > today or received < record.starts_on:
        raise ConflictError(_WRONG_DAY.default, code="blocked")
    record.notice_on = received
    record.notice_by = NoticeBy(str(act.values.get("given_by"))).value
    record.notice_ref = str(act.values.get("what_came") or "")[:300]
    record.last_day = last_day(
        received,
        record.notice_days,
        record.ends_on,
        record.renews_months if renewal_due(db, record) else 0,
        signed_end(db, record),
    )
    record.reminded_for = None
    return ()


def _set_to_end(db: Any, row: Any) -> int:
    """Services under it with a day set to end: the notice stays while any is."""
    lines = list(
        db.scalars(
            select(ContractService.subscription_id).where(
                ContractService.tenant_id == row.tenant_id,
                ContractService.contract_id == row.id,
                ContractService.removed_on.is_(None),
                ContractService.subscription_id.is_not(None),
            )
        )
    )
    return ENDS_PLANNED[0](db, row.tenant_id, lines) if ENDS_PLANNED and lines else 0


def _not_takeable(_locked: object, record: Any) -> str | None:
    db = _db(record)
    today = company_day(db, record.tenant_id, datetime.now(UTC))
    if record.last_day is None or record.last_day < today:
        return "Its last day has passed."
    if _ended_service(db, record):
        return "A service under it has ended."
    if planned := _set_to_end(db, record):
        return f"{planned} services are set to end: drop that first."
    return None


def _customer_gives(_locked: object, record: Any, act: Any, now: datetime) -> tuple:
    """Received today, by the account's own sign-in."""
    db = _db(record)
    today = company_day(db, record.tenant_id, now)
    if today < record.starts_on:
        raise ConflictError(_WRONG_DAY.default, code="blocked")
    record.notice_on = today
    record.notice_by = NoticeBy.CUSTOMER.value
    said = str(act.values.get("said") or "").strip()
    record.notice_ref = (said or "Given in the portal")[:300]
    record.last_day = last_day(
        today,
        record.notice_days,
        record.ends_on,
        record.renews_months if renewal_due(db, record) else 0,
        signed_end(db, record),
    )
    record.reminded_for = None
    return ()


def _not_theirs_to_take_back(locked: object, record: Any) -> str | None:
    if record.notice_by != NoticeBy.CUSTOMER.value:
        return "We gave this notice: ask us."
    if _set_to_end(_db(record), record):
        return "Services are set to end: ask us."
    return _not_takeable(locked, record)


def _withdrawn(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    """Said on a contract whose wording no further contract is offered."""
    found = db.scalars(
        select(CustomerContract.id)
        .join(
            ContractWording,
            and_(
                ContractWording.tenant_id == CustomerContract.tenant_id,
                ContractWording.id == CustomerContract.wording_id,
            ),
        )
        .where(
            CustomerContract.tenant_id == scope.tenant_id,
            CustomerContract.id.in_(ids),
            ContractWording.status == WordingStatus.WITHDRAWN.value,
        )
    )
    return {one: "Withdrawn" for one in found}


def _if_today(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    """The last day notice given today would set, read before pressing."""
    today = company_day(db, scope.tenant_id, datetime.now(UTC))
    rows = db.scalars(
        select(CustomerContract).where(
            CustomerContract.tenant_id == scope.tenant_id,
            CustomerContract.id.in_(ids),
            CustomerContract.status == ContractStatus.OPEN.value,
        )
    )
    said = {}
    for row in rows:
        if signed(db, scope.tenant_id, row.id):
            end = last_day(
                today,
                row.notice_days,
                row.ends_on,
                row.renews_months if renewal_due(db, row) else 0,
                signed_end(db, row),
            )
            said[row.id] = f"{end:%d %B %Y}"
    return said


def _takes_back(_locked: object, record: Any, _act: Any, _now: datetime) -> tuple:
    record.notice_on = record.notice_by = record.notice_ref = None
    record.last_day = record.reminded_for = None
    return ()


def _not_due(_locked: object, record: Any) -> str | None:
    db = _db(record)
    today = company_day(db, record.tenant_id, datetime.now(UTC))
    notice = record.status == ContractStatus.NOTICE.value
    over = record.last_day if notice else record.ends_on
    if over is None or over >= today or not signed(db, record.tenant_id, record.id):
        return "Its end has not come."
    if not notice and renewal_due(db, record):
        return "It renews."
    return None


def _ends(_locked: object, record: Any, _act: Any, _now: datetime) -> tuple:
    record.last_day = record.last_day or record.ends_on
    return ()


def renewal_key(row: Any) -> str:
    # the day to answer by is part of it: other terms are told again
    return f"{RENEWS}:{row.id}:{row.ends_on}:{row.notice_days}"


#: The message that tells a customer their term renews.
RENEWS: Final = "commercial_agreements.contract_renews"


def _not_renewable(_locked: object, record: Any) -> str | None:
    db = _db(record)
    today = company_day(db, record.tenant_id, datetime.now(UTC))
    if record.ends_on is None or record.ends_on >= today:
        return "Its end has not come."
    if not signed(db, record.tenant_id, record.id) or not renewal_due(db, record):
        return "It does not renew."
    return None


def _renews(_locked: object, record: Any, _act: Any, _now: datetime) -> tuple:
    # one term at a time: the next needs its own telling
    record.ends_on = next_end(
        signed_end(_db(record), record) or record.ends_on,
        record.ends_on,
        record.renews_months,
    )
    return ()


def wire_steps(module: ModuleManifest) -> None:
    """The kernel moves the status; these say what else each step writes."""
    record_actions.actions_of(
        ContractWording,
        module=module,
        steps={
            "publish": Step(rule=_publishes, blocked=_unknown_field),
            "withdraw": Step(),
        },
    )
    record_actions.actions_of(
        CustomerContract,
        module=module,
        steps={
            "give_notice": Step(rule=_gives_notice, blocked=_not_signed),
            "keep": Step(rule=_takes_back, blocked=_not_takeable),
            "customer_notice": Step(rule=_customer_gives, blocked=_not_signed),
            "customer_keep": Step(rule=_takes_back, blocked=_not_theirs_to_take_back),
            "cancel": Step(blocked=_was_signed),
            "end": Step(rule=_ends, blocked=_not_due),
            "renew": Step(rule=_renews, blocked=_not_renewable),
        },
    )


def _add_service(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    held = dict(values)
    row = _contract(ctx, UUID(str(held.get("contract_id"))))
    if row.status not in OPEN:
        raise ActionRefused(_NOT_NOW)
    wanted = held.get("subscription_id")
    if wanted:
        said = SERVICE[0](ctx.db, ctx.tenant_id, UUID(str(wanted))) if SERVICE else None
        if said is None or said[0] != row.customer_id:
            raise ActionRefused(_NOT_THEIRS)
    ctx.db.add(ContractService(id=record_id, tenant_id=ctx.tenant_id, **held))
    ctx.db.flush()
    return record_id


def _take_off(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    line = ctx.db.get(ContractService, record_id)
    if line is None or line.tenant_id != ctx.tenant_id or line.removed_on:
        raise ActionRefused(_NOT_NOW)
    if _contract(ctx, line.contract_id).status not in OPEN:
        raise ActionRefused(_NOT_NOW)
    line.removed_on = company_day(ctx.db, ctx.tenant_id, ctx.now)
    ctx.db.flush()


def _of_customer(scope: Any, customer: str) -> Any:
    return select(CustomerContract.id).where(
        CustomerContract.tenant_id == scope.tenant_id,
        CustomerContract.customer_id == UUID(customer),
    )


def _on_contract() -> FilterSpec:
    return FilterSpec(
        "contract_id",
        T("commercial_agreements.filter.contract", "Contract"),
        common=False,
        record="customer_contract",
    )


def _ends_of(contract: Any) -> str:
    """One notice's set ends: what is taken back is exactly these."""
    return f"contract-end:{contract.id}:{contract.notice_on}"


def _keep_services(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """Drop the end days this notice set, never one a customer asked for."""
    contract = _contract(ctx, record_id)
    if contract.status != ContractStatus.NOTICE.value or not END_TAKEN_BACK:
        raise ActionRefused(_NO_NOTICE)
    left = END_TAKEN_BACK[0](
        ctx,
        reason=f"Notice on contract {contract.number} not acted on",
        key=Key("form", _ends_of(contract)),
    )
    for why in left.values():
        raise ActionRefused(
            T("commercial_agreements.contract.not_kept", f"Not kept: {why}")
        )


CONTRACT: Final = resource(
    cast(Any, CustomerContract),
    computed=(
        computed("if_today", "Last day if notice is given today", _if_today),
        computed("wording_withdrawn", "Its wording", _withdrawn),
    ),
    create=_make,
    changes=False,
    refusals=(_NOT_NOW, _DATES, _CUSTOMER, _RENEWAL_OFF),
    saved_filters=(among("customer", _of_customer),),
    filter_words=(
        FilterSpec(
            "customer",
            T("commercial_agreements.filter.customer", "Customer"),
            common=False,
            record="customer",
        ),
    ),
    actions=(
        record_action(
            "new_version",
            T("commercial_agreements.contract.new_version", "New version to sign"),
            CHANGE,
            _new_version,
            ask=(
                ActionField(
                    "wording",
                    T("commercial_agreements.contract.wording", "Wording"),
                    kind="textarea",
                    required=True,
                    max_length=20000,
                ),
                ActionField(
                    "new_end",
                    T("commercial_agreements.contract.ends", "Ends"),
                    kind="date",
                ),
                ActionField(
                    "new_renews",
                    T("commercial_agreements.contract.renews", "Renews every, months"),
                    kind="number",
                    min_value=0,
                ),
                ActionField(
                    "new_notice",
                    T("commercial_agreements.contract.notice", "Notice, days"),
                    kind="number",
                    required=True,
                    min_value=0,
                ),
            ),
            now=_version_now,
            refusals=(
                _NOT_NOW,
                _DATES,
                _RENEWAL_OFF,
                _NO_WORDING,
                _NO_FIELD,
                _CUSTOMER,
            ),
        ),
        record_action(
            "keep_services",
            T(
                "commercial_agreements.contract.keep_services",
                "Keep its services running",
            ),
            CHANGE,
            _keep_services,
            when=lambda _ctx: bool(END_TAKEN_BACK),
            confirm=T(
                "commercial_agreements.contract.keep_services.effect",
                "The end days set for this notice are dropped",
            ),
            refusals=(_NO_NOTICE,),
        ),
    ),
)


def _end_with_contract(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """Set one service under a contract in notice to end on its last day, by
    the asker's own right over the service. What can't be set says why."""
    line = ctx.db.get(ContractService, record_id)
    if line is None or line.tenant_id != ctx.tenant_id or line.removed_on:
        raise ActionRefused(_NOT_NOW)
    contract = _contract(ctx, line.contract_id)
    if contract.status != ContractStatus.NOTICE.value or contract.last_day is None:
        raise ActionRefused(_NO_NOTICE)
    if line.subscription_id is None or not END_SERVICES:
        raise ActionRefused(_NOT_OURS_TO_END)
    refused = END_SERVICES[0](
        ctx,
        [line.subscription_id],
        contract.last_day,
        reason=f"Notice on contract {contract.number}",
        key=Key("form", f"{_ends_of(contract)}:{ctx.now.isoformat()}"),
    )
    for why in refused.values():
        # the words are the service owner's; this list shows them per service
        raise ActionRefused(
            T("commercial_agreements.contract_service.not_set", f"Not set: {why}")
        )


SERVICES: Final = resource(
    cast(Any, ContractService),
    create=_add_service,
    changes=False,
    refusals=(_NOT_NOW, _NOT_THEIRS),
    filter_words=(_on_contract(),),
    actions=(
        # tick the services: there only where their owner is installed
        record_action(
            "end_with_contract",
            T(
                "commercial_agreements.contract_service.end",
                "End these services on the contract's last day",
            ),
            "commercial_agreements.contract_service.change",
            _end_with_contract,
            bulk=True,
            when=lambda _ctx: bool(END_SERVICES),
            confirm=T(
                "commercial_agreements.contract_service.end.effect",
                "Each one is set to end on that day",
            ),
            refusals=(_NOT_NOW, _NO_NOTICE, _NOT_OURS_TO_END),
        ),
        record_action(
            "take_off",
            T("commercial_agreements.contract.take_off", "Take off the contract"),
            "commercial_agreements.contract_service.change",
            _take_off,
            confirm=T(
                "commercial_agreements.contract.take_off.effect",
                "The service itself goes on",
            ),
            refusals=(_NOT_NOW,),
        ),
    ),
)

VERSION: Final = resource(
    cast(Any, ContractVersion),
    changes=False,
    filter_words=(_on_contract(),),
    actions=(
        record_action(
            "signing_link",
            T("commercial_agreements.contract_version.link", "Make a signing link"),
            CHANGE,
            contract_link.make,
            confirm=T(
                "commercial_agreements.contract_version.link.effect",
                "A link the customer signs this version with; it is shown once",
            ),
            refusals=(
                contract_link.NO_ADDRESS,
                contract_link.NOT_MADE,
                contract_link.SWITCHED_OFF,
            ),
            shows_once=True,
        ),
    ),
)

WORDINGS: Final = resource(cast(Any, ContractWording))

CONTRACT_RESOURCES: Final = (CONTRACT, SERVICES, VERSION, WORDINGS)
