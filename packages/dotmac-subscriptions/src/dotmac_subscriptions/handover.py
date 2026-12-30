"""Saying who charges a service: handing it over to charging here, or back.

A press by a person, a row of a file or the integrator's call all come through
`say`, under the service's lock: all of it is written, or nothing. It asks and
moves no money and tells no customer. From elsewhere it writes, for each line, a
period of no length at the first day charged here, which every run reads as
"nothing given; the next is from here". Nothing up to that day is ever asked.

It is off until a person turns it on, and every refusal is a sentence that says
what is missing."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_customers import party_of
from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.display import company_day
from dotmac_kernel.list_action import ActionRefused
from dotmac_kernel.lists import ListContext, Worked
from dotmac_kernel.role_rights import active_with
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_subscriptions.bill_on import billed_until
from dotmac_subscriptions.cadence import (
    CollectionTiming,
    invoice_period,
)
from dotmac_subscriptions.charges import (
    _asked,
    _cadence_from,
    _in_force,
    _line,
    _next_postpaid,
    _setting,
    _since,
    _versions,
    company_midnight,
    counting_start,
    line_state,
)
from dotmac_subscriptions.definitions import SAY_CHARGED_RIGHT
from dotmac_subscriptions.handover_checks import (
    first_day_here,
    under_way,
    use_charged_up_to,
    use_read_here,
)
from dotmac_subscriptions.models import (
    SubscriptionContract,
    SubscriptionContractLine,
    SubscriptionContractVersion,
    SubscriptionHandover,
    SubscriptionHandoverLine,
    SubscriptionLineCharge,
)
from dotmac_subscriptions.money import (
    charged_here,
    charging_from,
    needs_period,
    refusals,
)
from dotmac_subscriptions.rows import said_row
from dotmac_subscriptions.settings import (
    HANDOVER_ALLOWED,
    HANDOVER_OWN_BY_ANOTHER,
    PAUSE_MOVES_PAID_DAYS,
)
from dotmac_subscriptions.statuses import ENDED, NotCharged
from dotmac_subscriptions.stop_open import last_running, open_before_stop

HANDED_OVER_EVENT: Final = "subscriptions.subscription.handed_over"

FROM_ELSEWHERE: Final = "from_elsewhere"
TO_ELSEWHERE: Final = "to_elsewhere"
NOTHING_CHARGED: Final = "nothing_charged"

#: What a person answers.
LAST_DAY: Final = "last_day"
NOTHING: Final = "nothing"
ELSEWHERE: Final = "elsewhere"


def _word(key: str, default: str) -> LocalizedText:
    return LocalizedText(f"subscriptions.handover.{key}", default)


OFF: Final = _word(
    "off",
    "Handing a service over is off: a person turns on 'Hand services over to "
    "charging here' in the settings of subscriptions",
)
NOBODY_CHARGES: Final = _word(
    "nobody", "Nothing is charged in this application: there is nobody to hand over to"
)
NO_SERVICE: Final = _word("none", "No such subscription")
NO_REASON: Final = _word("reason", "Say why, and how you know")
NO_ANSWER: Final = _word("answer", "Say who charged it")
NO_DAY: Final = _word("day", "Say the last day charged elsewhere")
BEFORE_BILLED: Final = _word(
    "billed", "Days already billed here can't have been charged elsewhere"
)
CHARGED_SINCE: Final = _word(
    "since", "It has been charged here since that was said: the day stays"
)
AFTER_END: Final = _word("ended", "The day is not before the day the service ended")
ONE_TIME: Final = _word(
    "one_time", "Say whether the one-time price was charged elsewhere or is asked here"
)
PAUSE_ASKED: Final = _word(
    "pause", "It is paused: say whether this pause is in that day already"
)
ONE_LINE: Final = _word(
    "one_line",
    "Say the day for every line first; one line is changed afterwards",
)
NOT_MARKED: Final = _word("not_marked", "It is not marked as charged elsewhere")
WAS_CHARGED: Final = _word(
    "was_charged",
    "Days were said to be charged elsewhere for it: give the last day charged",
)
ALREADY_ELSEWHERE: Final = _word("already", "It is charged elsewhere already")
ENDED_SERVICE: Final = _word("over", "Only a running service is handed to another")
UNDER_WAY: Final = _word(
    "under_way", "Something is still under way here: the preview names each thing"
)
NO_ACCOUNT: Final = _word(
    "account", "Set its billing account and the account's terms first"
)
OTHER_CONTENT: Final = _word(
    "reference", "This reference was used to say something else"
)
NO_LINE: Final = _word("line", "The service has no such line")
BAD_PERIODS: Final = _word("periods", "The discount periods used are 0 or more")
USE_GAP: Final = _word(
    "use_gap",
    "This month's extra use was not read here from its first day. Say that nobody "
    "charges it, or hand over later.",
)
LAST_OPEN: Final = _word(
    "last_open",
    "This is the last running service charged here, and something still stands "
    "open: the preview names each thing and where it is settled",
)
OWN_SERVICE: Final = _word(
    "own", "Somebody else says who charges a service of your own"
)

REFUSALS: Final = (
    OFF,
    NOBODY_CHARGES,
    NO_SERVICE,
    NO_REASON,
    NO_ANSWER,
    NO_DAY,
    BEFORE_BILLED,
    CHARGED_SINCE,
    AFTER_END,
    ONE_TIME,
    PAUSE_ASKED,
    ONE_LINE,
    NOT_MARKED,
    WAS_CHARGED,
    ALREADY_ELSEWHERE,
    ENDED_SERVICE,
    UNDER_WAY,
    NO_ACCOUNT,
    OTHER_CONTENT,
    NO_LINE,
    BAD_PERIODS,
    USE_GAP,
    OWN_SERVICE,
    LAST_OPEN,
)


@dataclass(frozen=True)
class Day:
    """The last day charged elsewhere, that day included, and the whole discount
    periods used there."""

    last_day: date
    periods: int = 0


@dataclass(frozen=True)
class Said:
    answer: str
    why: str
    #: For every line, unless ``lines`` says one apart.
    day: Day | None = None
    lines: Mapping[UUID, Day] = field(default_factory=dict)
    #: "", "elsewhere" or "here".
    one_time: str = ""
    #: Last day whose extra use was charged elsewhere; empty: the line's day.
    usage_day: date | None = None
    pause_included: bool | None = None
    reference: str = ""
    #: "ask": the days nobody charged are asked. To leave them, say a later day.
    gap: str = ""
    #: "nobody": this month's extra use, not read here from its first day, is
    #: charged by nobody, and that is meant (D-1320).
    use_gap: str = ""
    #: Loaded when the company moved in: the day said is where asking starts,
    #: also before the day charging is switched on. Never from the form.
    carried: bool = False


def _date(value: object) -> date | None:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value or ""))
    except ValueError:
        return None


def said_from(values: Mapping[str, Any]) -> Said:
    """What the form, a file's row or the integrator's call says."""
    last = _date(values.get("last_day"))
    try:
        periods = int(str(values.get("periods_used") or 0))
    except ValueError:
        periods = -1
    day = None if last is None else Day(last, periods)
    lines: dict[UUID, Day] = {}
    if day is not None and str(values.get("line") or "").strip():
        try:
            lines[UUID(str(values["line"]).strip())] = day
        except ValueError:
            lines[UUID(int=0)] = day  # refused as no line of the service
        day = None
    paused = str(values.get("pause_included") or "")
    return Said(
        answer=str(values.get("answer") or ""),
        why=str(values.get("why") or "").strip()[:400],
        day=day,
        lines=lines,
        one_time=str(values.get("one_time") or ""),
        usage_day=_date(values.get("usage_day")),
        pause_included=None if paused not in ("yes", "no") else paused == "yes",
        reference=str(values.get("reference") or "").strip()[:120],
        gap="ask" if str(values.get("gap") or "") == "ask" else "",
        use_gap="nobody" if str(values.get("use_gap") or "") == "nobody" else "",
    )


def digest(contract_id: UUID, said: Said) -> str:
    """What was said, without who and why: the same is done once."""
    content = [
        str(contract_id),
        said.answer,
        None if said.day is None else [said.day.last_day.isoformat(), said.day.periods],
        sorted(
            [str(key), day.last_day.isoformat(), day.periods]
            for key, day in said.lines.items()
        ),
        said.one_time,
        None if said.usage_day is None else said.usage_day.isoformat(),
        said.pause_included,
        said.gap,
    ]
    if said.use_gap:  # only when given: what was said before keeps its digest
        content.append(said.use_gap)
    if said.carried:
        content.append("carried_in")
    return hashlib.sha256(json.dumps(content).encode()).hexdigest()


def direction(said: Said) -> str:
    return {LAST_DAY: FROM_ELSEWHERE, ELSEWHERE: TO_ELSEWHERE}.get(
        said.answer, NOTHING_CHARGED
    )


def _versions_and_lines(
    db: Session, tenant_id: UUID, contract_id: UUID
) -> tuple[list[Any], list[UUID]]:
    versions = _versions(db, tenant_id, contract_id)
    keys = db.scalars(
        select(SubscriptionContractLine.contract_line_key)
        .join(
            SubscriptionContractVersion,
            SubscriptionContractVersion.id
            == SubscriptionContractLine.contract_version_id,
        )
        .where(
            SubscriptionContractVersion.tenant_id == tenant_id,
            SubscriptionContractVersion.contract_id == contract_id,
        )
        .distinct()
    ).all()
    return versions, sorted(keys)


def charged_since(history: list[Any]) -> bool:
    """A period was charged here after the last day that was said."""
    said = [index for index, row in enumerate(history) if said_row(row)]
    return bool(said) and said[-1] < len(history) - 1


def billed_to(db: Session, tenant_id: UUID, history: list[Any]) -> date | None:
    """The first day of a line that nothing billed here covers."""
    found: date | None = None
    for row in history:
        if said_row(row):
            continue
        state = line_state(db, tenant_id, row)
        if state is None or state.state == "withdrawn":
            continue
        if state.state == "taken_back":
            until = billed_until(db, tenant_id, row)[1]
        elif state.ends_at is not None:
            until = company_day(
                db, tenant_id, state.ends_at + timedelta(days=row.moved_days)
            )
        elif row.ends_at is not None:
            until = company_day(db, tenant_id, row.ends_at)
        else:
            continue
        found = until if found is None else max(found, until)
    return found


def _started(contract: Any) -> bool:
    return contract.started_on is not None or str(contract.status) != "waiting"


def _one_time_open(contract: Any) -> bool:
    """A one-time price that was never asked here."""
    return bool(contract.setup_price) and contract.setup_due is None


def _ever_said(db: Session, tenant_id: UUID, contract_id: UUID) -> bool:
    return (
        db.scalar(
            select(SubscriptionHandover.id)
            .where(
                SubscriptionHandover.tenant_id == tenant_id,
                SubscriptionHandover.contract_id == contract_id,
                SubscriptionHandover.direction == FROM_ELSEWHERE,
            )
            .limit(1)
        )
        is not None
    )


def _prepaid(ctx: ListContext, contract: Any) -> bool | None:
    """None: no account or no terms, so it isn't known."""
    if contract.billing_account_id is None:
        return None
    try:
        return not needs_period(
            ctx.db, ctx.tenant_id, contract.billing_account_id, ctx.now
        )
    except refusals():
        return None


@dataclass
class Plan:
    """What `say` would write; the preview shows the same."""

    problems: list[LocalizedText] = field(default_factory=list)
    #: Each thing under way, in words, with what ends it.
    waiting: list[str] = field(default_factory=list)
    #: line -> (first day charged here, discount periods used)
    days: dict[UUID, tuple[date, int]] = field(default_factory=dict)
    one_time: str = ""


def _own_service(ctx: ListContext, contract: Any) -> bool:
    """The presser is this service's customer, somebody else can say it, and the
    company asks for that. Off at the start: no second person is compulsory."""
    if not _setting(ctx.db, ctx.tenant_id, HANDOVER_OWN_BY_ANOTHER):
        return False
    try:
        actor = UUID(str(ctx.actor_id))
    except ValueError:
        return False
    if party_of(ctx.db, ctx.tenant_id, contract.customer_id) != actor:
        return False
    holders = active_with(ctx.db, ctx.tenant_id, SAY_CHARGED_RIGHT)
    return bool(holders - {actor})


def plan(ctx: ListContext, contract: Any, said: Said) -> Plan:
    """What is wrong with what was said, and what it would write. Writes
    nothing."""
    db, tenant_id = ctx.db, ctx.tenant_id
    found = Plan()
    refuse = found.problems.append
    if not charged_here():
        refuse(NOBODY_CHARGES)
        return found
    if not _setting(db, tenant_id, HANDOVER_ALLOWED):
        refuse(OFF)
        return found
    if said.answer not in (LAST_DAY, NOTHING, ELSEWHERE):
        refuse(NO_ANSWER)
        return found
    if _own_service(ctx, contract):
        refuse(OWN_SERVICE)
        return found
    if not said.why:
        refuse(NO_REASON)
    marked = contract.charged_elsewhere is True
    if said.answer == ELSEWHERE:
        if marked:
            refuse(ALREADY_ELSEWHERE)
        if str(contract.status) in ENDED:
            refuse(ENDED_SERVICE)
        found.waiting = under_way(
            db, tenant_id, contract, to_elsewhere=True, now=ctx.now
        )
        if found.waiting:
            refuse(UNDER_WAY)
        elif last_running(db, tenant_id, contract.id):
            # D-1078: after this one nothing is charged here any more
            # only what somebody can still finish holds it (D-1186)
            found.waiting = [x.said for x in open_before_stop(db, tenant_id) if x.holds]
            if found.waiting:
                refuse(LAST_OPEN)
        return found
    versions, keys = _versions_and_lines(db, tenant_id, contract.id)
    if not keys:
        refuse(NO_LINE)
        return found
    found.waiting = under_way(db, tenant_id, contract, to_elsewhere=False)
    if found.waiting:
        refuse(UNDER_WAY)
    histories = {key: list(_asked(db, tenant_id, key)) for key in keys}
    if said.answer == NOTHING:
        _plan_nothing(ctx, contract, said, versions, keys, found)
    else:
        _plan_day(ctx, contract, said, histories, found)
    if _one_time_open(contract):
        never_ran = said.answer == NOTHING and not _started(contract)
        choice = "here" if never_ran else said.one_time
        stands = contract.setup_let_go or contract.one_time_here
        if choice in ("elsewhere", "here"):
            found.one_time = choice
        elif not stands:
            refuse(ONE_TIME)
    if (
        contract.paused_on is not None
        and said.answer == LAST_DAY
        and said.pause_included is None
    ):
        refuse(PAUSE_ASKED)
    if not said.use_gap and _use_unread(ctx, contract, said, found):
        refuse(USE_GAP)
    return found


def _use_unread(ctx: ListContext, contract: Any, said: Said, found: Plan) -> bool:
    """Whether extra use of the running month becomes this application's to
    charge, and was not read here from its first day (D-1320)."""
    if not found.days:
        return False
    first = (
        said.usage_day + timedelta(days=1)
        if said.usage_day is not None
        else min(day for day, _ in found.days.values())
    )
    if first.replace(day=1) > company_day(ctx.db, ctx.tenant_id, ctx.now):
        return False  # a later month: this one stays with the other system
    read = use_read_here(ctx.db, ctx.tenant_id, contract.id, ctx.now)
    return any(not whole for whole, _ in read)


def _plan_day(
    ctx: ListContext,
    contract: Any,
    said: Said,
    histories: Mapping[UUID, list[Any]],
    found: Plan,
) -> None:
    db, tenant_id = ctx.db, ctx.tenant_id
    refuse = found.problems.append
    if said.day is None and not said.lines:
        refuse(NO_DAY)
        return
    if any(key not in histories for key in said.lines):
        refuse(NO_LINE)
        return
    marked = contract.charged_elsewhere is True
    for key, history in histories.items():
        day = said.lines.get(key, said.day)
        if day is None:
            # another line alone: only a correction, so no line is left without
            if marked or not any(said_row(row) for row in history):
                refuse(ONE_LINE)
                return
            continue
        if day.periods < 0:
            refuse(BAD_PERIODS)
        first = first_day_here(day.last_day)
        if not marked and charged_since(history):
            refuse(CHARGED_SINCE)
        floor = billed_to(db, tenant_id, history)
        if floor is not None and first < floor:
            refuse(BEFORE_BILLED)
        if contract.ended_on is not None and day.last_day >= contract.ended_on:
            refuse(AFTER_END)
        found.days[key] = (first, max(day.periods, 0))


def _plan_nothing(
    ctx: ListContext,
    contract: Any,
    said: Said,
    versions: list[Any],
    keys: list[UUID],
    found: Plan,
) -> None:
    db, tenant_id = ctx.db, ctx.tenant_id
    if contract.charged_elsewhere is not True:
        found.problems.append(NOT_MARKED)
        return
    if _ever_said(db, tenant_id, contract.id):
        found.problems.append(WAS_CHARGED)
        return
    if not _started(contract):
        return  # from its start day, as any service
    prepaid = _prepaid(ctx, contract)
    if prepaid is None:
        found.problems.append(NO_ACCOUNT)
        return
    if prepaid:
        # past days are never owed: the first period is asked now
        first = company_day(db, tenant_id, ctx.now)
    elif contract.started_on is not None:
        first = contract.started_on
    else:
        first = company_day(db, tenant_id, versions[0].starts_at)
    for key in keys:
        # what is billed here stays paid: the next period begins after it
        billed = billed_to(db, tenant_id, list(_asked(db, tenant_id, key)))
        found.days[key] = (first if billed is None else max(first, billed), 0)


def _locked(db: Session, tenant_id: UUID, contract_id: UUID) -> Any:
    """The service's lock: two at once stand in a row, and a run that began
    before the press waits and then finds what was said."""
    return db.scalars(
        select(SubscriptionContract)
        .where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.id == contract_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).one_or_none()


def take_turn(db: Session, tenant_id: UUID) -> None:
    """One handover at a time in the organisation, until the save (D-1185): two
    last services handed away at once would each see the other still running,
    and no lock on a service stops that. Taken before the service's lock."""
    if db.get_bind().dialect.name != "postgresql":
        return
    db.execute(
        select(
            func.pg_advisory_xact_lock(
                func.hashtextextended(f"subscriptions.handover:{tenant_id}", 0)
            )
        )
    )


def turn_first(ctx: ListContext, record_id: str) -> None:
    """The page locks the service's version before `say`: the turn is taken
    before that, as a file takes it (D-1234)."""
    take_turn(ctx.db, ctx.tenant_id)


def standing(db: Session, tenant_id: UUID, contract_id: UUID) -> Any:
    """What was said last for this service."""
    return db.scalar(
        select(SubscriptionHandover)
        .where(
            SubscriptionHandover.tenant_id == tenant_id,
            SubscriptionHandover.contract_id == contract_id,
        )
        .order_by(SubscriptionHandover.number.desc())
        .limit(1)
    )


def by_reference(db: Session, tenant_id: UUID, reference: str) -> Any:
    return db.scalar(
        select(SubscriptionHandover).where(
            SubscriptionHandover.tenant_id == tenant_id,
            SubscriptionHandover.said_as == reference,
        )
    )


def say(ctx: ListContext, contract_id: UUID, said: Said) -> bool:
    """Write what was said, all of it or nothing. False: it stands already."""
    db, tenant_id = ctx.db, ctx.tenant_id
    take_turn(db, tenant_id)
    contract = _locked(db, tenant_id, contract_id)
    if contract is None:
        raise ActionRefused(NO_SERVICE)
    content = digest(contract_id, said)
    if said.reference:
        used = by_reference(db, tenant_id, said.reference)
        if used is not None:
            if used.digest != content:
                raise ActionRefused(OTHER_CONTENT)
            confirm_worked()
            return False
    last = standing(db, tenant_id, contract_id)
    # said again unchanged, and nothing moved since: nothing to do
    if (
        last is not None
        and last.digest == content
        and (contract.charged_elsewhere is True) == (last.direction == TO_ELSEWHERE)
    ):
        confirm_worked()
        return False
    found = plan(ctx, contract, said)
    confirm_worked()
    if found.problems:
        raise ActionRefused(found.problems[0])
    way = direction(said)
    record = SubscriptionHandover(
        id=uuid4(),
        tenant_id=tenant_id,
        contract_id=contract_id,
        number=1 if last is None else last.number + 1,
        said_as=said.reference or f"press-{uuid4().hex}",
        digest=content,
        direction=way,
        actor_id=ctx.actor_id,
        why=said.why,
        said_at=ctx.now,
        replaces=None if last is None or last.direction != way else last.said_as,
        pause_included=None if contract.paused_on is None else said.pause_included,
    )
    db.add(record)
    db.flush()
    billed: dict[UUID, date | None] = {}
    use_up_to: date | None = None
    if way == TO_ELSEWHERE:
        use_up_to = use_charged_up_to(db, tenant_id, contract_id, ctx.now)
        if use_up_to is not None:
            db.add(
                SubscriptionHandoverLine(
                    tenant_id=tenant_id,
                    handover_id=record.id,
                    part="usage",
                    last_day=use_up_to,
                )
            )
        billed = billed_up_to(db, tenant_id, contract_id)
        for key, up_to in billed.items():
            db.add(
                SubscriptionHandoverLine(
                    tenant_id=tenant_id,
                    handover_id=record.id,
                    part="line",
                    line_key=key,
                    last_day=up_to,
                )
            )
        contract.charged_elsewhere = True
        contract.not_charged = NotCharged.charged_elsewhere
        contract.usage_here_from = None
    else:
        _take_here(ctx, contract, said, found, record)
    db.flush()
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action=HANDED_OVER_EVENT,
        entity_type="subscription",
        entity_id=str(contract_id),
        details={
            "direction": way,
            "reference": record.said_as,
            "first_days": {
                str(key): first.isoformat() for key, (first, _) in found.days.items()
            },
            "billed_here_up_to": {
                str(key): None if up_to is None else up_to.isoformat()
                for key, up_to in billed.items()
            },
            "extra_use_here_up_to": (
                None if use_up_to is None else use_up_to.isoformat()
            ),
            "one_time": found.one_time,
            "extra_use_nobody_charges": said.use_gap == "nobody",
            "why": said.why,
        },
    )
    return True


def _asked_up_to(ctx: ListContext) -> Any:
    """How far "ask them" reaches: now, or the switch's day where it is later."""
    switched = charging_from(ctx.db, ctx.tenant_id)
    if switched is None:
        return ctx.now
    return max(ctx.now, company_midnight(ctx.db, ctx.tenant_id, switched))


def _take_here(
    ctx: ListContext, contract: Any, said: Said, found: Plan, record: Any
) -> None:
    """The rows the calculation reads, and the record's lines, in one save."""
    db, tenant_id = ctx.db, ctx.tenant_id
    versions = _versions(db, tenant_id, contract.id)
    paused_today = (
        company_day(db, tenant_id, ctx.now)
        if contract.paused_on is not None and said.pause_included
        else None
    )

    def noted(part: str, **more: Any) -> None:
        db.add(
            SubscriptionHandoverLine(
                tenant_id=tenant_id, handover_id=record.id, part=part, **more
            )
        )

    for key, (first, periods) in found.days.items():
        start = company_midnight(db, tenant_id, first)
        with_line = [v for v in versions if _line(db, tenant_id, v.id, key) is not None]
        version = _in_force(with_line, start) or with_line[0]
        history = _asked(db, tenant_id, key)
        for row in history:
            row.credit_left = False
        db.add(
            SubscriptionLineCharge(
                tenant_id=tenant_id,
                contract_id=contract.id,
                contract_version_id=version.id,
                contract_line_key=key,
                number=history[-1].number + 1 if history else 1,
                period_index=None,
                due_at=start,
                starts_at=start,
                ends_at=start,
                free=True,
                discounted=False,
                elsewhere_periods=periods,
                pause_from=paused_today,
                gap_asked_until=_asked_up_to(ctx) if said.gap == "ask" else None,
                carried_in=said.carried,
            )
        )
        noted(
            "line",
            line_key=key,
            last_day=first - timedelta(days=1),
            periods_used=periods,
        )
    if found.one_time:
        contract.setup_let_go = found.one_time == "elsewhere"
        contract.one_time_here = found.one_time == "here"
        noted("one_time", charged_elsewhere=found.one_time == "elsewhere")
    if said.answer == LAST_DAY:
        given = said.usage_day
        if given is None and said.day is not None:
            given = said.day.last_day
        if given is not None:
            contract.usage_here_from = first_day_here(given)
            # said of a month that was not read from its first day: kept, as
            # that month is then nobody's to charge (charged_elsewhere False)
            nobody = bool(said.use_gap) and _use_unread(ctx, contract, said, found)
            noted("usage", last_day=given, charged_elsewhere=False if nobody else None)
    contract.charged_elsewhere = False
    contract.not_charged = None
    if str(contract.status) in ENDED:
        contract.end_owed = True  # the run asks from the day to the end


# -- the preview ----------------------------------------------------------


def first_charge(
    db: Session, tenant_id: UUID, contract: Any, key: UUID, first: date, used: int
) -> str:
    """What the first period from ``first`` comes to before VAT, worked out the
    way the run writes a charge."""
    found = first_period(db, tenant_id, contract, key, first, used)
    return found if isinstance(found, str) else found[0]


def first_period(
    db: Session, tenant_id: UUID, contract: Any, key: UUID, first: date, used: int
) -> str | tuple[str, datetime, datetime]:
    """(amount, start, end) of the first period from ``first``; a word where it
    can't be worked out."""
    from dotmac_subscriptions.charges import _charge, _discounted

    versions = [
        v
        for v in _versions(db, tenant_id, contract.id)
        if _line(db, tenant_id, v.id, key) is not None
    ]
    start = company_midnight(db, tenant_id, first)
    version = _in_force(versions, start) or (versions[0] if versions else None)
    if version is None or contract.billing_account_id is None:
        return "Not known"
    line = _line(db, tenant_id, version.id, key)
    if line is None:
        return "Not known"
    cadence = _cadence_from(version)
    # the discount is what the run would say after the said day
    before = [
        *_asked(db, tenant_id, key),
        SubscriptionLineCharge(discounted=False, elsewhere_periods=used),
    ]
    row = SubscriptionLineCharge(
        contract_line_key=key,
        number=1,
        again=0,
        period_index=None,
        due_at=start,
        discounted=_discounted(db, tenant_id, line, before, first),
    )
    if cadence.collection_timing is CollectionTiming.arrears:
        counted = counting_start(contract, version)
        for index in range(600):
            period = invoice_period(
                cadence=cadence, contract_start=counted, index=index
            )
            if period.ends_at > start:
                break
        row.period_index = index
        row.starts_at = max(start, period.starts_at)
        row.ends_at = period.ends_at
        row.due_at = period.ends_at
    else:
        row.starts_at = start
        row.ends_at = invoice_period(
            cadence=cadence, contract_start=start, index=0
        ).ends_at
    charge = _charge(contract, version, line, row)
    if charge is None:
        return "No VAT category"
    amount = f"{charge.price.currency.code} {Decimal(charge.price.amount):f}"
    return amount, row.starts_at, row.ends_at


def days_by_nobody(
    ctx: ListContext, contract: Any, key: UUID, first: date, asked: bool
) -> str:
    """The days from ``first`` that nothing would ask by itself: before the
    switch's day, or older than a run looks. Billed after use they wait for an
    answer; paid ahead they are never owed."""
    db, tenant_id = ctx.db, ctx.tenant_id
    switched = charging_from(db, tenant_id)
    floor = None if switched is None else company_midnight(db, tenant_id, switched)
    prepaid = _prepaid(ctx, contract)
    if prepaid is None:
        return ""
    if prepaid:
        today = company_day(db, tenant_id, ctx.now)
        upto = max(today, switched or today)
        if first >= upto:
            return ""
        last = upto - timedelta(days=1)
        return f"{first:%d %B %Y} to {last:%d %B %Y}: nobody charges them"
    versions = [
        v
        for v in _versions(db, tenant_id, contract.id)
        if _line(db, tenant_id, v.id, key) is not None
    ]
    start = company_midnight(db, tenant_id, first)
    said = SubscriptionLineCharge(
        contract_line_key=key, period_index=None, starts_at=start, elsewhere_periods=0
    )
    gap: list[tuple[Any, Any]] = []
    _next_postpaid(
        versions,
        [said],
        False,
        ctx.now,
        _since(db, tenant_id, ctx.now),
        start,
        None if contract.counts_from is None else contract.counts_from,
        since_from=floor,
        unanswered=gap,
    )
    if not gap:
        return ""
    begin, until = gap[0]
    if floor is not None and begin < floor:
        until = min(until, floor)
    last = company_day(db, tenant_id, until) - timedelta(days=1)
    days = f"{company_day(db, tenant_id, begin):%d %B %Y} to {last:%d %B %Y}"
    if asked:
        return f"{days}: charged by nobody, and asked here"
    return (
        f"{days}: charged by nobody. Ask them, or leave them by saying a later last day"
    )


def _periods_left(line: Any, used: int) -> str:
    if line is None or not line.discount_amount:
        return "No discount"
    if line.discount_periods is None:
        return "Every period"
    return str(max(0, line.discount_periods - used))


COLUMNS: Final = (
    "Line",
    "First day charged here",
    "First amount",
    "Discount periods left",
    "One-time price",
    "Billing account",
    "What stops it",
)


def billed_up_to(
    db: Session, tenant_id: UUID, contract_id: UUID
) -> dict[UUID, date | None]:
    """The last day billed here of each line; None: never billed here. Said when
    a service goes to another system: from the next day it is theirs."""
    found: dict[UUID, date | None] = {}
    for key in _versions_and_lines(db, tenant_id, contract_id)[1]:
        first_open = billed_to(db, tenant_id, list(_asked(db, tenant_id, key)))
        found[key] = None if first_open is None else first_open - timedelta(days=1)
    return found


def _billed_words(last: date | None, use_up_to: date | None = None) -> str:
    billed = (
        "Never billed here" if last is None else f"Billed here up to {last:%d %B %Y}"
    )
    if use_up_to is None:
        return f"{billed}. Extra use here is not asked any more"
    theirs = use_up_to + timedelta(days=1)
    return (
        f"{billed}. Extra use is charged here up to {use_up_to:%d %B %Y}. From "
        f"{theirs:%d %B %Y} it is theirs: say {use_up_to:%d %B %Y} there as the last "
        "day of extra use"
    )


def handover_preview(
    ctx: ListContext, record_id: str, values: Mapping[str, Any]
) -> Worked:
    """What will happen to this service; writes and locks nothing."""
    db, tenant_id = ctx.db, ctx.tenant_id
    contract = db.scalar(
        select(SubscriptionContract).where(
            SubscriptionContract.tenant_id == tenant_id,
            SubscriptionContract.id == UUID(record_id),
        )
    )
    if contract is None:
        return Worked()
    said = said_from(values)
    found = plan(ctx, contract, said)
    stops = [word.default for word in found.problems] + found.waiting
    account = "Set" if contract.billing_account_id is not None else "None yet"
    one_time = {
        "elsewhere": "Charged elsewhere: never asked here",
        "here": "Asked here once",
    }.get(found.one_time, "")
    if not contract.setup_price:
        one_time = "None"
    elif contract.setup_due is not None:
        one_time = "Asked here already"
    rows: list[tuple[str, ...]] = []
    if not found.problems:
        versions = _versions(db, tenant_id, contract.id)
        if said.answer == ELSEWHERE:
            use_up_to = use_charged_up_to(db, tenant_id, contract.id, ctx.now)
            for key, last in billed_up_to(db, tenant_id, contract.id).items():
                line = None
                for version in versions:
                    line = _line(db, tenant_id, version.id, key) or line
                rows.append(
                    (
                        "" if line is None else line.description,
                        "",
                        "",
                        "",
                        "",
                        account,
                        f"Charged elsewhere from now. {_billed_words(last, use_up_to)}",
                    )
                )
        for key, (first, used) in found.days.items():
            line = None
            for version in versions:
                line = _line(db, tenant_id, version.id, key) or line
            note = ""
            if contract.paused_on is not None and not _setting(
                db, tenant_id, PAUSE_MOVES_PAID_DAYS
            ):
                note = "A pause doesn't move this day"
            gap = days_by_nobody(ctx, contract, key, first, said.gap == "ask")
            note = ". ".join(part for part in (gap, note) if part)
            rows.append(
                (
                    "" if line is None else line.description,
                    f"{first:%d %B %Y}",
                    first_charge(db, tenant_id, contract, key, first, used),
                    _periods_left(line, used),
                    one_time,
                    account,
                    note,
                )
            )
        if not found.days and said.answer == NOTHING:
            rows.append(
                (
                    "Every line",
                    "From its start day",
                    "",
                    "",
                    one_time,
                    account,
                    "",
                )
            )
    # the charging comes here: what of the running month was read is shown, also
    # before the day is given (D-1300)
    if said.answer in (LAST_DAY, NOTHING):
        rows.extend(
            ("Extra use this month", "", "", "", "", "", said_of)
            for _, said_of in use_read_here(db, tenant_id, contract.id, ctx.now)
        )
    rows.extend(("", "", "", "", "", "", stop) for stop in stops)
    return Worked(columns=COLUMNS, rows=tuple(rows))


def hand_over(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    say(ctx, record_id, said_from(values))


__all__ = [
    "HANDED_OVER_EVENT",
    "REFUSALS",
    "Day",
    "Said",
    "by_reference",
    "digest",
    "hand_over",
    "handover_preview",
    "plan",
    "said_from",
    "say",
    "standing",
    "turn_first",
]
