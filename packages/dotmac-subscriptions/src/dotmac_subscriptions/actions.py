"""What a subscription's actions do besides setting its status.

A customer pauses and resumes their own service within the settings' limits;
resuming lifts only their own pause.

Ending also ends the contract version in force; taking over ends the service
and starts a new one for the other customer. Both are one save."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.audit import AuditEvent, write_audit_event
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import DONE, Answer, Key, run_command
from dotmac_kernel.contributions import (
    ContributionError,
    Partner,
    active_contributions,
    loaded_modules,
)
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype import kind_of
from dotmac_kernel.exceptions import ConflictError, ForbiddenError
from dotmac_kernel.lists import STAFF, ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.record_actions import (
    Act,
    Step,
    actions_of,
    asked_command,
    carried_by,
)
from dotmac_kernel.record_numbers import give_numbers
from dotmac_kernel.settings_resolver import resolve, resolve_value
from dotmac_kernel.web_surfaces import CUSTOMER
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from dotmac_subscriptions.cadence import BillingCadence
from dotmac_subscriptions.charges import (
    begin_paid_days,
    count_rule_for,
    live_period,
    move_paid_days,
    one_time_undecided,
    unpaid_asked_again,
    unpaid_once,
)
from dotmac_subscriptions.commands import (
    DurableTimerPort,
    EndContractVersionCommand,
    RecordSubscriptionContractVersionCommand,
    TimerCancelResult,
    TimerScheduleResult,
)
from dotmac_subscriptions.contract_end import contract_last_day
from dotmac_subscriptions.definitions import BUY_AHEAD_RIGHT, TAKE_OVER_RIGHT, WRITE
from dotmac_subscriptions.models import (
    EndReason,
    SubscriptionContract,
    SubscriptionContractLine,
    SubscriptionContractVersion,
    SubscriptionLineCharge,
)
from dotmac_subscriptions.money import (
    account_closed,
    recheck_waiting,
)
from dotmac_subscriptions.next_hold import PRESSES, check_soon
from dotmac_subscriptions.rows import elsewhere
from dotmac_subscriptions.service import (
    _cadence_from,
    _stored_utc,
    end_contract_version,
    line_input,
    record_contract_version,
)
from dotmac_subscriptions.settings import (
    BUY_AHEAD,
    END_NOTICE_DAYS,
    END_NOTICE_ENFORCED,
    PAUSE_APART,
    PAUSE_MAX_DAYS,
    PAUSE_PER_YEAR,
    TAKE_OVER,
)
from dotmac_subscriptions.statuses import Cause, NotCharged, causes_of, held_causes
from dotmac_subscriptions.vocabulary import SubscriptionVocabularyRegistry

_TIMER: list[DurableTimerPort] = []
_VOCABULARY: list[SubscriptionVocabularyRegistry] = []
_ENDING: list[Callable[..., Any]] = []
#: ``heard(db, contract, planned)``: a service is set to end, or no longer is.
_END_HEARD: list[Callable[[Session, Any, bool], None]] = []


def on_end_change(heard: Callable[[Session, Any, bool], None]) -> None:
    if heard not in _END_HEARD:
        _END_HEARD.append(heard)


def _say_end(record: Any, planned: bool) -> None:
    for heard in _END_HEARD:
        heard(object_session(record), record, planned)


class ChargeRunTimer:
    """For an application whose charges the charge run finds by itself: there is
    no timer to set."""

    def schedule(
        self,
        db: Session,
        *,
        scope: object,
        contract_line_key: UUID,
        due_at: datetime,
        recorded_at: datetime,
    ) -> TimerScheduleResult:
        return TimerScheduleResult(generation=1, due_at=due_at)

    def cancel(
        self,
        db: Session,
        *,
        scope: object,
        contract_line_key: UUID,
        recorded_at: datetime,
    ) -> TimerCancelResult:
        return TimerCancelResult(canceled=True)


def bind_contract_ports(
    timer: DurableTimerPort | None,
    registry: SubscriptionVocabularyRegistry | None = None,
) -> None:
    """What the application composes the contract commands with. Unbound, ending
    and taking over are refused."""
    _TIMER[:] = [] if timer is None else [timer]
    _VOCABULARY[:] = [] if registry is None else [registry]


def _timer() -> DurableTimerPort:
    if not _TIMER:
        raise ConflictError("Contracts are not set up here.", code="not_configured")
    return _TIMER[0]


def _registry() -> SubscriptionVocabularyRegistry:
    if not _VOCABULARY:
        raise ConflictError("Contracts are not set up here.", code="not_configured")
    return _VOCABULARY[0]


def contract_ports_bound() -> bool:
    """The readiness check: an app that loads the module binds both."""
    if not _TIMER or not _VOCABULARY:
        raise RuntimeError(
            "subscriptions: call dotmac_subscriptions.actions.bind_contract_ports("
            "timer, registry) when the application is composed"
        )
    return True


def _add_cause(cause: Cause) -> Any:
    def rule(_locked: object, record: Any, _act: Act, _now: datetime) -> tuple:
        record.causes = held_causes(causes_of(record.causes) | {cause.value})
        return ()

    return rule


def _pause_over(record: Any, now: datetime) -> None:
    """Once per pause: ``paused_on`` is emptied in the same save."""
    since = getattr(record, "paused_on", None)
    if since is None:
        return
    record.paused_on = None
    db = object_session(record)
    assert db is not None
    own = causes_of(record.causes) == {Cause.holiday.value}
    moved = move_paid_days(db, record, since, now, own=own)
    if moved:
        # composed when a pause ends: plan_change reads this module
        from dotmac_subscriptions.plan_change import move_written_ahead

        move_written_ahead(db, record, moved, now=now)


def _last_day(record: Any, act: Act, now: datetime) -> date:
    held = act.values["last_day"]
    last = held if isinstance(held, date) else date.fromisoformat(str(held))
    db = object_session(record)
    assert db is not None
    if last < company_day(db, record.tenant_id, now):
        raise ConflictError("That day has passed.", code="blocked")
    return last


#: The planned reason of an end the customer asked for: what staff read, and
#: what says it may be withdrawn.
BY_CUSTOMER: Final = "Asked by the customer"
BY_STAFF: Final = "Asked for the customer by staff"
_ASKED: Final = (BY_CUSTOMER, BY_STAFF)


def _setting(db: Session, tenant_id: UUID, spec: Any) -> Any:
    return resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id)


def _asked_to_end(_locked: object, record: Any, act: Act, now: datetime) -> tuple:
    if record.planned_step is not None and record.planned_reason not in _ASKED:
        # a step staff planned stands: a customer neither moves nor drops it
        raise ConflictError("Another step is already planned.", code="blocked")
    last = _last_day(record, act, now)
    db = object_session(record)
    assert db is not None
    if _setting(db, record.tenant_id, END_NOTICE_ENFORCED):
        today = company_day(db, record.tenant_id, now)
        # a signed contract says the day; without one, the service's own notice
        signed = contract_last_day(db, record.tenant_id, record.id, today)
        days = record.notice_days
        if days is None:
            days = int(str(_setting(db, record.tenant_id, END_NOTICE_DAYS)))
        if signed is not None:
            if last < signed:
                raise ConflictError(
                    f"Under contract: the earliest last day is {signed:%d %B %Y}.",
                    code="blocked",
                )
        elif (last - today).days < days:
            raise ConflictError(
                f"{days} days of notice: choose a later day.", code="blocked"
            )
    record.end_asked_on = last
    # the same road as staff's "End on a day"
    record.planned_step, record.planned_on = "end", last
    record.planned_reason = BY_CUSTOMER
    record.planned_key = None
    _say_end(record, True)
    return ()


def _not_asked(_locked: object, record: Any) -> str | None:
    if record.planned_step != "end" or record.planned_reason not in _ASKED:
        return "There is no end of yours to withdraw."
    if record.planned_on < _company_today(record, datetime.now(UTC)):
        return "That day has passed."
    return None


def _say_why_left(record: Any, act: Act) -> None:
    """The reason chosen, if one is: a later step without one keeps it."""
    said = act.values.get("leaving_reason")
    if not said:
        return
    db = object_session(record)
    assert db is not None
    chosen = db.get(EndReason, UUID(str(said)))
    if chosen is None or chosen.tenant_id != record.tenant_id or not chosen.active:
        raise ConflictError("That reason is not on the list.", code="blocked")
    record.end_reason_id = chosen.id


def _withdrawn(_locked: object, record: Any, _act: Act, _now: datetime) -> tuple:
    record.end_reason_id = None
    _drop_planned(record)
    record.end_asked_on = None
    _say_end(record, False)
    return ()


def _planned(step: str) -> Any:
    def rule(_locked: object, record: Any, act: Act, now: datetime) -> tuple:
        if record.planned_step not in (None, step):
            raise ConflictError(
                "Another step is planned; drop it first.", code="blocked"
            )
        record.planned_on = _last_day(record, act, now)
        record.planned_step = step
        record.planned_reason = act.reason[:255]
        record.planned_key = None
        if step == "end":
            db = object_session(record)
            assert db is not None
            check_soon(db, record.tenant_id, record.id)
            _say_why_left(record, act)
            _say_end(record, True)
        return ()

    return rule


def _drop_planned(record: Any) -> None:
    record.planned_step = record.planned_on = None
    record.planned_reason = record.planned_key = None


def _kept_running(_locked: object, record: Any, _act: Act, _now: datetime) -> tuple:
    was_ending = record.planned_step == "end"
    _drop_planned(record)
    record.end_asked_on = None
    if was_ending:
        record.end_reason_id = None
        _say_end(record, False)
    return ()


def _company_today(record: Any, now: datetime) -> date:
    db = object_session(record)
    assert db is not None
    return company_day(db, record.tenant_id, now)


def _count_days_from(record: Any, now: datetime) -> None:
    if record.started_on is None:
        db = object_session(record)
        assert db is not None
        begin_paid_days(db, record, now)


def _activated(_locked: object, record: Any, _act: Act, now: datetime) -> tuple:
    _pause_over(record, now)
    record.causes = None
    record.paused_until = None
    _count_days_from(record, now)
    record.started_on = record.started_on or _company_today(record, now)
    return ()


NO_ACCOUNT_YET: Final = "Choose the new customer's billing account first."


def billing_here() -> bool:
    """Whether the application is composed with billing."""
    try:
        return "billing" in loaded_modules().codes
    except ContributionError:  # nothing composed: a test of the definition
        return True


def _not_approved(_locked: object, record: Any) -> str | None:
    # taken over from another customer: it has no account of theirs yet, and
    # without one it would run and never be charged
    if (
        record.replaces_id is not None
        and record.billing_account_id is None
        and not elsewhere(record)
        and billing_here()
    ):
        return NO_ACCOUNT_YET
    if record.held_for_payment:
        return "It waits for its order's payment."
    if Cause.billing_not_approved.value in causes_of(record.causes):
        return "Billing is not approved for this service."
    return None


def _no_paying_ahead(_locked: object, record: Any) -> str | None:
    db = object_session(record)
    if db is None or not resolve(db, BUY_AHEAD, tenant_id=record.tenant_id):
        return "Paying ahead isn't offered."
    return None


def _nothing_ahead(_locked: object, record: Any) -> str | None:
    db = object_session(record)
    if db is None or not any(
        live_period(db, record.tenant_id, key)
        for key in db.scalars(
            select(SubscriptionLineCharge.contract_line_key)
            .where(
                SubscriptionLineCharge.tenant_id == record.tenant_id,
                SubscriptionLineCharge.contract_id == record.id,
            )
            .distinct()
        )
    ):
        return "Nothing is paid ahead."
    return None


#: Set while a customer's own pause is being made.
_OWN_PAUSE: ContextVar[bool] = ContextVar("own_pause", default=False)
OWN_PAUSE_EVENT: Final = "subscriptions.subscription.own_pause"


def _paused(_locked: object, record: Any, _act: Act, _now: datetime) -> tuple:
    # staff's pause is a staff cause, so the customer can't lift it
    cause = Cause.holiday if _OWN_PAUSE.get() else Cause.staff
    record.causes = held_causes(causes_of(record.causes) | {cause.value})
    return ()


def _not_own_pause(_locked: object, record: Any) -> str | None:
    if causes_of(record.causes) != {Cause.holiday.value}:
        return "Something else stops this service too."
    return None


def _within_limits(ctx: ListContext, contract_id: UUID, until: object) -> None:
    """How long and how often a customer may pause."""

    def said(spec: Any) -> int:
        held = resolve_value(ctx.db, spec.domain, spec.key, tenant_id=ctx.tenant_id)
        return int(str(held))

    today = company_day(ctx.db, ctx.tenant_id, ctx.now)
    last = until if isinstance(until, date) else date.fromisoformat(str(until))
    longest = said(PAUSE_MAX_DAYS)
    if not 1 <= (last - today).days <= longest:
        raise ConflictError(f"A pause lasts from 1 to {longest} days.", code="blocked")
    made = ctx.db.scalars(
        select(AuditEvent.occurred_at)
        .where(
            AuditEvent.tenant_id == ctx.tenant_id,
            AuditEvent.action == OWN_PAUSE_EVENT,
            AuditEvent.entity_id == str(contract_id),
        )
        .order_by(AuditEvent.occurred_at.desc())
    )
    days = [company_day(ctx.db, ctx.tenant_id, _stored_utc(at)) for at in made]
    most = said(PAUSE_PER_YEAR)
    if most and sum(day.year == today.year for day in days) >= most:
        raise ConflictError("No more pauses this year.", code="blocked")
    apart = said(PAUSE_APART)
    if apart and days and (today - days[0]).days < apart:
        raise ConflictError("It is too soon to pause again.", code="blocked")


def _disabled(_locked: object, record: Any, _act: Act, now: datetime) -> tuple:
    _pause_over(record, now)
    record.causes = held_causes(causes_of(record.causes) | {Cause.staff.value})
    return ()


def _ended(_locked: object, record: Any, act: Act, now: datetime) -> tuple:
    _say_why_left(record, act)
    # paused days that were paid for are given back with the unused ones
    _pause_over(record, now)
    _count_days_from(record, now)  # one never installed has used no day
    today = _company_today(record, now)
    if record.planned_step == "end" and record.planned_on < today:
        # done the day after: the agreed last day stays on record
        record.agreed_last_day = record.planned_on
    _drop_planned(record)
    record.causes = None
    record.ended_on = today
    return ()


def _end_versions(
    ctx: ListContext, contract_id: UUID, reason: str, now: datetime
) -> None:
    from dotmac_subscriptions.price_changes import apply_contract

    # a new price due by now still takes; one not yet due never comes
    apply_contract(ctx.db, ctx.tenant_id, contract_id, ctx.now, ending=True)
    scope = TenantScope(ctx.tenant_id)
    found = ctx.db.scalars(
        select(SubscriptionContractVersion)
        .where(
            SubscriptionContractVersion.tenant_id == ctx.tenant_id,
            SubscriptionContractVersion.contract_id == contract_id,
            SubscriptionContractVersion.state == "effective",
        )
        .with_for_update()
    ).all()
    for version in found:
        # A version that has not started yet ends right after its start; one
        # whose declared end has passed ends there.
        at = max(now, _stored_utc(version.starts_at) + timedelta(microseconds=1))
        if version.declared_ends_at is not None:
            declared = _stored_utc(version.declared_ends_at)
            if _stored_utc(version.starts_at) < declared < at:
                at = declared
        end_contract_version(
            ctx.db,
            EndContractVersionCommand(
                scope=scope,
                contract_version_id=version.id,
                ended_at=at,
                actor=ctx.actor_id,
                reason=reason,
                command_id=uuid4(),
            ),
            timer=_timer(),
        )
    PRESSES[0].check_service(ctx, contract_id)
    contract = ctx.db.get(SubscriptionContract, contract_id)
    if contract is not None:
        # the run keeps it until its last part is asked; nothing is owed here
        # for what another system charges
        contract.end_owed = not elsewhere(contract)
    if contract is not None and contract.billing_account_id is not None:
        # a charge cut to the days used may fit the money already there
        recheck_waiting(ctx.db, ctx.tenant_id, contract.billing_account_id)


def open_subscription(
    db: Session,
    command: RecordSubscriptionContractVersionCommand,
    *,
    customer_id: UUID,
    billing_account_id: UUID | None,
    description: str | None,
    connection_kind: str | None,
    registry: SubscriptionVocabularyRegistry,
    timer: DurableTimerPort,
) -> UUID:
    """A sale: the contract, its first terms and the service record, waiting."""
    result = record_contract_version(db, command, registry=registry, timer=timer)
    scope = command.scope
    if not isinstance(scope, TenantScope):
        raise ConflictError("A service belongs to an organisation.", code="plane")
    contract = db.scalars(
        select(SubscriptionContract)
        .where(
            SubscriptionContract.tenant_id == scope.tenant_id,
            SubscriptionContract.id == result.contract_id,
        )
        .with_for_update()
    ).one()
    if contract.customer_id not in (None, customer_id):
        raise ConflictError(
            "This service is another customer's.", code="other_customer"
        )
    if contract.service_number is None:
        table = SubscriptionContract.__table__
        for name, number in give_numbers(
            db,
            scope.tenant_id,
            table,  # type: ignore[arg-type]
            contract.id,
        ).items():
            setattr(contract, name, number)
        contract.customer_id = customer_id
        contract.billing_account_id = billing_account_id
        contract.description = description
        contract.connection_kind = connection_kind
        # as a subscription made on its page: a plan that starts when installed
        contract.count_rule = count_rule_for(db, scope.tenant_id, contract.id)
    db.flush()
    return contract.id


#: What the application's other modules hold of a service being taken over. An
#: entry's target says it before the press (``preview(ctx, subscription_id,
#: new_customer)`` gives rows) and does it in it (``carry(ctx, subscription_id,
#: new_customer, values, key=)``, which refuses where it can't be done cleanly).
TAKE_OVER_POINT: Final = "subscriptions.take_over"


def _roads() -> list[Any]:
    try:
        entries = active_contributions(TAKE_OVER_POINT)
    except ContributionError:
        return []
    return [entry.target for entry in entries if isinstance(entry, Partner)]


def take_over_rows(
    ctx: ListContext, subscription_id: UUID, new_customer: UUID | None
) -> Sequence[tuple[str, str]]:
    return [
        row
        for road in _roads()
        for row in road.preview(ctx, subscription_id, new_customer)
    ]


def _take_over_allowed(ctx: ListContext) -> bool:
    return bool(
        resolve_value(ctx.db, TAKE_OVER.domain, TAKE_OVER.key, tenant_id=ctx.tenant_id)
    )


def _take_over(
    ctx: ListContext,
    old_id: UUID,
    *,
    new_customer: UUID,
    reason: str,
    now: datetime,
    request: str,
) -> None:
    db = ctx.db
    old = db.get(SubscriptionContract, old_id)
    if old is None or old.tenant_id != ctx.tenant_id:
        raise ConflictError("This record was not found.", code="gone")
    if new_customer == old.customer_id:
        raise ConflictError("Choose another customer.", code="same_customer")
    version = db.scalars(
        select(SubscriptionContractVersion)
        .where(
            SubscriptionContractVersion.tenant_id == ctx.tenant_id,
            SubscriptionContractVersion.contract_id == old_id,
            SubscriptionContractVersion.state.in_(("effective", "ended")),
        )
        .order_by(SubscriptionContractVersion.version.desc())
        .limit(1)
    ).one_or_none()
    if version is None or not _VOCABULARY:
        raise ConflictError("There are no terms to carry over.", code="no_terms")
    lines = db.scalars(
        select(SubscriptionContractLine)
        .where(
            SubscriptionContractLine.tenant_id == ctx.tenant_id,
            SubscriptionContractLine.contract_version_id == version.id,
        )
        .order_by(SubscriptionContractLine.contract_line_key)
    ).all()
    ends = version.declared_ends_at
    if ends is not None:
        ends = _stored_utc(ends)
    cadence: BillingCadence = _cadence_from(version)
    new_id = open_subscription(
        db,
        RecordSubscriptionContractVersionCommand(
            scope=TenantScope(ctx.tenant_id),
            contract_id=None,
            source_code=version.source_code,
            source_id=uuid4(),
            source_version=1,
            starts_at=now,
            ends_at=ends if ends is not None and ends > now else None,
            currency=version.currency,
            cadence=cadence,
            lines=tuple(
                # a discount for a number of periods, or until a day, was the
                # first customer's
                line_input(line, contract_line_key=None)
                if line.discount_periods is None and line.discount_until is None
                else line_input(
                    line,
                    contract_line_key=None,
                    discount_amount=Decimal(0),
                    discount_periods=None,
                    discount_until=None,
                    discount_percent=None,
                )
                for line in lines
            ),
            actor=ctx.actor_id,
            reason=reason,
            recorded_at=now,
            command_id=uuid4(),
            correlation_id=uuid4(),
            idempotency_key=f"take_over:{old_id}:{request}"[:200],
        ),
        customer_id=new_customer,
        # The other customer pays from an account of their own, chosen later.
        billing_account_id=None,
        description=old.description,
        connection_kind=old.connection_kind,
        registry=_VOCABULARY[0],
        timer=_timer(),
    )
    contract = db.get(SubscriptionContract, new_id)
    assert contract is not None
    contract.replaces_id = old_id
    # the service is taken over as it is: it waits for installation only if the
    # first customer's never started
    contract.count_rule = None if old.started_on is not None else old.count_rule
    # moving it to another customer doesn't bring its charging here
    if elsewhere(old):
        contract.charged_elsewhere = True
        contract.not_charged = NotCharged.charged_elsewhere
    db.flush()


#: The end command, for `end_unstarted`.
_END_COMMAND: list[Any] = []


def end_unstarted(
    ctx: ListContext, contract_id: UUID, right: str, reason: str, key: Key
) -> None:
    """End a subscription that has neither started nor charged, under the right
    the caller was allowed to cancel its sale with. The caller has seen that it
    is so."""
    _timer()  # refused before anything is written
    command = replace(_END_COMMAND[0], permission=right)
    if run_command(ctx, command, Act(contract_id, reason), key).outcome == DONE:
        _end_versions(ctx, contract_id, reason, datetime.now(UTC))


def _still_asked_about(locked: Any, row: SubscriptionContract) -> str | None:
    """An archived one is asked nothing further, and there is no way back."""
    db = object_session(row)
    assert db is not None
    if unpaid_asked_again(db, row.tenant_id, row.id):
        return 'Say first what happens to the unpaid period ("Unpaid period").'
    return None


def wire(module: ModuleManifest) -> None:
    """The actions as commands of ``module``."""
    commands = actions_of(
        SubscriptionContract,
        module=module,
        steps={
            "activate": Step(rule=_activated, blocked=_not_approved),
            "suspend": Step(rule=_add_cause(Cause.staff)),
            "block": Step(rule=_add_cause(Cause.staff)),
            "pause": Step(rule=_paused),
            "resume": Step(rule=_activated, blocked=_not_own_pause),
            "disable": Step(rule=_disabled),
            "end": Step(rule=_ended),
            "expire": Step(rule=_ended),
            "archive": Step(blocked=_still_asked_about),
            "ask_to_end": Step(rule=_asked_to_end),
            "withdraw_end": Step(rule=_withdrawn, blocked=_not_asked),
            "end_on": Step(rule=_planned("end")),
            "suspend_on": Step(rule=_planned("suspend")),
            "keep_running": Step(rule=_kept_running),
            "buy_next_period": Step(blocked=_no_paying_ahead),
            "take_back_next_period": Step(blocked=_nothing_ahead),
        },
    )
    ending = commands["end"]
    _END_COMMAND[:] = [ending]

    def end(
        ctx: ListContext,
        record_id: UUID,
        *,
        key: Key,
        reason: str,
        day: object,
        values: Mapping[str, Any],
    ) -> Answer:
        _timer()  # refused before anything is written
        if ctx.actor is not None and one_time_undecided(
            ctx.db, ctx.tenant_id, record_id
        ):
            raise ConflictError(
                'Say first what happens to the paid one-time price ("One-time price").',
                code="blocked",
            )
        if ctx.actor is not None and (
            unpaid_asked_again(ctx.db, ctx.tenant_id, record_id)
            or unpaid_once(ctx.db, ctx.tenant_id, record_id)
        ):
            raise ConflictError(
                'Say first whether what is not paid stays asked ("Unpaid period").',
                code="blocked",
            )
        answer = run_command(ctx, ending, Act(record_id, reason, values=values), key)
        if answer.outcome == DONE:
            _end_versions(ctx, record_id, reason, ctx.now)
        return answer

    expiring = commands["expire"]

    def expire(
        ctx: ListContext,
        record_id: UUID,
        *,
        key: Key,
        reason: str,
        day: object,
        values: Mapping[str, Any],
    ) -> Answer:
        _timer()
        answer = run_command(ctx, expiring, Act(record_id, reason), key)
        if answer.outcome == DONE:
            _end_versions(ctx, record_id, reason or "expired", ctx.now)
        return answer

    def pause(
        ctx: ListContext,
        record_id: UUID,
        *,
        key: Key,
        reason: str,
        day: object,
        values: Mapping[str, Any],
    ) -> Answer:
        own = ctx.audience != STAFF
        if own:
            if not values.get("paused_until"):
                raise ConflictError("Say until when.", code="blocked")
            _within_limits(ctx, record_id, values["paused_until"])
        command = asked_command(ctx, SubscriptionContract, "pause", record_id)
        marked = _OWN_PAUSE.set(own)
        try:
            answer = run_command(
                ctx, command, Act(record_id, reason, values=values), key
            )
        finally:
            _OWN_PAUSE.reset(marked)
        if answer.outcome == DONE:
            contract = ctx.db.get(SubscriptionContract, record_id)
            # a repeat of the same request keeps the day it began
            if contract.status == "paused" and contract.paused_on is None:
                contract.paused_on = company_day(ctx.db, ctx.tenant_id, ctx.now)
        if own and answer.outcome == DONE:
            write_audit_event(
                ctx.db,
                tenant_id=ctx.tenant_id,
                actor_type="user",
                actor_id=ctx.actor_id,
                action=OWN_PAUSE_EVENT,
                entity_type="subscription",
                entity_id=str(record_id),
            )
        return answer

    carried_by(
        SubscriptionContract,
        "pause",
        pause,
        moves_value=False,
        audiences=(CUSTOMER,),
    )

    def ask_to_end(
        ctx: ListContext,
        record_id: UUID,
        *,
        key: Key,
        reason: str,
        day: object,
        values: Mapping[str, Any],
    ) -> Answer:
        command = asked_command(ctx, SubscriptionContract, "ask_to_end", record_id)
        answer = run_command(ctx, command, Act(record_id, reason, values=values), key)
        if ctx.audience == STAFF and answer.outcome == DONE:
            ctx.db.get(SubscriptionContract, record_id).planned_reason = BY_STAFF
        if answer.outcome == DONE:
            # an end before the next period gives back what is paid ahead
            held = kind_of(SubscriptionContract.__table__)
            assert held is not None
            right = (
                WRITE
                if ctx.audience == STAFF
                else held.audience_right(ctx.audience, "ask_to_end")
            )
            PRESSES[0].check_service(ctx, record_id, right=right)
        return answer

    def withdraw_end(
        ctx: ListContext,
        record_id: UUID,
        *,
        key: Key,
        reason: str,
        day: object,
        values: Mapping[str, Any],
    ) -> Answer:
        command = asked_command(ctx, SubscriptionContract, "withdraw_end", record_id)
        return run_command(ctx, command, Act(record_id, reason), key)

    for own_step, run in (("ask_to_end", ask_to_end), ("withdraw_end", withdraw_end)):
        carried_by(
            SubscriptionContract,
            own_step,
            run,
            moves_value=False,
            audiences=(CUSTOMER,),
        )

    def _ahead_right(ctx: ListContext, code: str) -> str:
        """The billing command is run under the right of this action."""
        if ctx.audience == STAFF:
            return BUY_AHEAD_RIGHT
        held = kind_of(SubscriptionContract.__table__)
        assert held is not None
        return held.audience_right(ctx.audience, code)

    def ahead(step: str) -> Callable[..., Answer]:
        def run(
            ctx: ListContext,
            record_id: UUID,
            *,
            key: Key,
            reason: str,
            day: object,
            values: Mapping[str, Any],
        ) -> Answer:
            command = asked_command(ctx, SubscriptionContract, step, record_id)
            answer = run_command(ctx, command, Act(record_id, reason), key)
            if answer.outcome == DONE:
                right = _ahead_right(ctx, step)
                if step == "buy_next_period":
                    PRESSES[0].buy(ctx, record_id, right=right, code=step)
                else:
                    PRESSES[0].take_back(ctx, record_id, right=right)
            return answer

        return run

    for step in ("buy_next_period", "take_back_next_period"):
        carried_by(
            SubscriptionContract,
            step,
            ahead(step),
            moves_value=True,
            audiences=(CUSTOMER,),
        )
    _ENDING[:] = [end]
    carried_by(SubscriptionContract, "end", end, moves_value=False)
    carried_by(SubscriptionContract, "expire", expire, moves_value=False)


def take_over(
    ctx: ListContext,
    record_id: UUID,
    new_customer: UUID,
    *,
    reason: str,
    key: Key,
    values: Mapping[str, Any] | None = None,
) -> None:
    """ "Take over by another customer": the service ends and a new one starts
    for the other customer, in the caller's one save. Off by a setting. It asks
    its own right, and ending asks the right to end."""
    if not ctx.can(TAKE_OVER_RIGHT):
        raise ForbiddenError("You may not move a service to another customer.")
    if not _take_over_allowed(ctx):
        raise ConflictError(
            "Moving a service to another customer is not allowed.",
            code="not_allowed",
        )
    if not reason.strip() or not _ENDING:
        raise ConflictError("Say why.", code="no_reason")
    now = datetime.now(UTC)
    for road in _roads():  # while the service is still the first customer's
        road.carry(ctx, record_id, new_customer, values or {}, key=key.value)
    answer = _ENDING[0](ctx, record_id, key=key, reason=reason, day=None, values={})
    if answer.outcome != DONE:  # the same request again: already moved
        return
    _take_over(
        ctx,
        record_id,
        new_customer=new_customer,
        reason=reason,
        now=now,
        request=key.value,
    )


def open_of(db: Session, tenant_id: UUID, held: list[UUID]) -> list[UUID] | None:
    """The customer's accounts that take something new: closed ones are left out
    before counting. None: they have accounts and every one is closed."""
    found = [one for one in held if not account_closed(db, tenant_id, one)]
    return None if held and not found else found
