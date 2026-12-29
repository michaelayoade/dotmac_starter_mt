"""Money-flows' own runs: the payment notice's task and the waiting charges.

Each runs under its own name with the rights its manifest entry declares, one
save per item. A payment notice comes through the integrator, whose handler only
calls ``queue_settle``; no event handler writes money.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_billing import (
    DocumentsRefused,
    bounces_since,
    get_paid_time_changes,
    get_withholding_discharge_record,
    get_withholding_release,
    tell_bounced,
)
from dotmac_kernel.audit_record import running_job
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import followers
from dotmac_kernel.display import company_day
from dotmac_kernel.jobs import JobOutcome, RunFailed
from dotmac_kernel.lists import STAFF, ListContext
from dotmac_payments import GetConfirmedCashV1, get_confirmed_cash_v1
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_money_flows import waiting
from dotmac_money_flows.charging import (
    ask_used_days,
    charge_ports,
    charge_state,
    used_days_key,
)
from dotmac_money_flows.charging_switch import (
    SwitchedOff,
    begun_with,
    may_charge,
    reaches_real_people,
    still_charging,
)
from dotmac_money_flows.contracts import (
    AccountCreditChangedV1,
    AccountTermsChangedV1,
    FundedChargeState,
    FundedChargeStepFailed,
    InvoiceIssuedV1,
    SettleConfirmationV1,
    SettledFundsV1,
    SettlePorts,
    SettleRefused,
    WithholdingAcceptedV1,
    WithholdingReleasedV1,
)
from dotmac_money_flows.funded_charge import (
    on_account_credit_changed,
    on_settlement_settled,
    record_funded_charge_attention,
    reevaluate_account_terms,
)
from dotmac_money_flows.models import FundedChargeInstance
from dotmac_money_flows.period_port import not_passed_on, period_owner
from dotmac_money_flows.settle import (
    apply_balance_on_invoice_issued,
    apply_balance_on_money_received,
    apply_balance_on_withholding_accepted,
    apply_balance_on_withholding_released,
    record_settle_refusal,
    settle_confirmation,
)
from dotmac_money_flows.waiting_money import (
    drop_settled,
    refresh_account,
    refresh_short,
    say_short,
    say_why,
)

SETTLE_TASK = "money_flows:settle"

_settle_ports: list[SettlePorts] = []


def bind_settle_ports(ports: SettlePorts | None) -> None:
    _settle_ports.clear()
    if ports is not None:
        _settle_ports.append(ports)


def settle_ports() -> SettlePorts:
    if not _settle_ports:
        raise SettleRefused("settling_not_configured")
    return _settle_ports[0]


class SettleArgs(BaseModel):
    confirmation_id: UUID
    intent_reference: str


def queue_settle(
    db: Session,
    *,
    tenant_id: UUID,
    confirmation_id: UUID,
    intent_reference: str,
) -> UUID:
    """Call it in the save that takes the payment notice."""
    from dotmac_durable_timers import enqueue_task

    return enqueue_task(
        db,
        tenant_id=tenant_id,
        task=SETTLE_TASK,
        args=SettleArgs(
            confirmation_id=confirmation_id,
            intent_reference=intent_reference,
        ),
        dedupe_key=f"money_flows.settle:{confirmation_id}",
    )


class SettledArgs(BaseModel):
    billing_account_id: UUID
    settlement_id: UUID


def settled_funds(db: Session, args: SettledArgs, context: Any) -> None:
    """Money just landed on an account: its waiting charges are tried at once.
    The five-minute run does the same and covers a failure here."""
    on_settlement_settled(
        db,
        scope=TenantScope(context.tenant_id),
        event=SettledFundsV1(args.billing_account_id, args.settlement_id),
        ports=charge_ports(),
    )


def _queue_settled(
    db: Session, tenant_id: UUID, account_id: UUID, settlement_id: UUID
) -> None:
    """Only where a charge waits."""
    from dotmac_durable_timers import enqueue_task

    waits = db.scalar(
        select(FundedChargeInstance.id)
        .where(
            FundedChargeInstance.tenant_id == tenant_id,
            FundedChargeInstance.billing_account_id == account_id,
            FundedChargeInstance.state == FundedChargeState.PENDING.value,
        )
        .limit(1)
    )
    if waits is not None:
        enqueue_task(
            db,
            tenant_id=tenant_id,
            task="money_flows:settled",
            args=SettledArgs(
                billing_account_id=account_id, settlement_id=settlement_id
            ),
            dedupe_key=f"money_flows.settled:{settlement_id}",
        )


class BalanceArgs(BaseModel):
    kind: str
    document_id: UUID
    cause_id: UUID


class _BalanceAfter:
    """Billing's ``billing.money_due``: queued in billing's own save."""

    def money_due(
        self,
        db: Session,
        tenant_id: UUID,
        kind: str,
        document_id: UUID,
        cause_id: UUID,
    ) -> None:
        from dotmac_durable_timers import enqueue_task

        enqueue_task(
            db,
            tenant_id=tenant_id,
            task="money_flows:balance",
            args=BalanceArgs(kind=kind, document_id=document_id, cause_id=cause_id),
            dedupe_key=f"money_flows.balance:{kind}:{cause_id}",
        )


BALANCE_AFTER: Final = _BalanceAfter()


def balance(db: Session, args: BalanceArgs, context: Any) -> None:
    """A postpaid customer's goodwill and unused money go on their open invoices:
    after an invoice is made, money comes in, tax withheld is recorded or an
    expectation ends.
    The pass judges everything afresh, so a repeat changes nothing."""
    from dotmac_money_flows.provider_money import standard_settle_ports

    scope = TenantScope(context.tenant_id)
    ports = _settle_ports[0] if _settle_ports else standard_settle_ports()
    if args.kind == "withheld":
        claim = get_withholding_discharge_record(
            db, scope=scope, discharge_id=args.cause_id
        )
        if claim.reverses_discharge_id is not None:
            return
        apply_balance_on_withholding_accepted(
            db,
            scope=scope,
            request=WithholdingAcceptedV1(
                discharge_id=args.cause_id,
                billing_account_id=claim.billing_account_id,
                document_id=args.document_id,
                accepted_at=claim.recorded_at,
            ),
            ports=ports,
        )
    elif args.kind == "released":
        release = get_withholding_release(db, scope=scope, release_id=args.cause_id)
        apply_balance_on_withholding_released(
            db,
            scope=scope,
            request=WithholdingReleasedV1(
                release_id=args.cause_id,
                billing_account_id=release.billing_account_id,
                document_id=args.document_id,
                released_at=release.recorded_at,
            ),
            ports=ports,
        )
    elif args.kind == "received":
        apply_balance_on_money_received(
            db,
            scope=scope,
            billing_account_id=args.document_id,  # for money, the account
            settlement_id=args.cause_id,
            ports=ports,
        )
    else:
        apply_balance_on_invoice_issued(
            db,
            scope=scope,
            request=InvoiceIssuedV1(args.document_id),
            ports=ports,
        )


#: Told of a payment that did not go where it was meant: (db, tenant, args,
#: why, account). No account: refused, and can be tried again.
_Tell = Callable[[Session, UUID, SettleArgs, str, UUID | None], None]
_unsettled: list[_Tell] = []


def on_unsettled(tell: _Tell) -> None:
    _unsettled.clear()
    _unsettled.append(tell)


def settle_failed(db: Session, args: RunFailed, context: Any) -> None:
    """The settling ran out: keep why, so that it shows and can be tried again."""
    given = SettleArgs.model_validate(args.args)
    scope = TenantScope(context.tenant_id)
    outcome = record_settle_refusal(
        db,
        scope=scope,
        command=SettleConfirmationV1(given.confirmation_id, given.intent_reference),
        ports=settle_ports(),
        refusal_code="settle_failed",
    )
    if outcome.state.value == "refused":
        for tell in _unsettled:
            tell(db, context.tenant_id, given, str(args.error_type), None)


def settle(db: Session, args: SettleArgs, context: Any) -> None:
    scope = TenantScope(context.tenant_id)
    outcome = settle_confirmation(
        db,
        scope=scope,
        command=SettleConfirmationV1(args.confirmation_id, args.intent_reference),
        ports=settle_ports(),
    )

    if outcome.state.value in ("refused", "unapplied"):
        for tell in _unsettled:
            tell(
                db,
                context.tenant_id,
                args,
                str(outcome.reason_code or ""),
                outcome.billing_account_id
                if outcome.state.value == "unapplied"
                else None,
            )
    if outcome.billing_account_id is not None:
        if outcome.settlement_id is not None and not outcome.replayed:
            _queue_settled(
                db,
                context.tenant_id,
                outcome.billing_account_id,
                outcome.settlement_id,
            )
        cash = get_confirmed_cash_v1(
            db, scope=scope, query=GetConfirmedCashV1(args.confirmation_id)
        )
        # in this save, after it: who keeps instalments records this money
        for call in followers("billing.money_on_account"):
            call(db, context.tenant_id, outcome.billing_account_id, cash.observed_at)


def _code(error: Exception) -> str:
    return str(getattr(error, "code", type(error).__name__))


def _same_thing(bounce: Any, waiting_refs: Any) -> bool:
    """A charge waits for what the bounced invoice billed: the same source,
    whatever its version (a new period). A charge's reference is its parts,
    each after its length."""
    prefixes = tuple(
        "".join(f"{len(part)}:{part}" for part in charge) for charge in bounce.charges
    )
    return any(ref.startswith(prefixes) for ref in waiting_refs)


def _pass_on_let_go(sessions: Any, tenant_id: UUID) -> set[str]:
    """A period paid ahead whose money did not stay while its owner could not be
    told is told now (D-2110): kept until the owner is back. One save each."""
    owner = period_owner()
    if owner is None:
        return set()
    try:
        with sessions.transaction() as db:
            missed = not_passed_on(db, tenant_id, owner)
    except Exception as error:  # listed; the next run tries again
        return {_code(error)}
    codes = set()
    for hold_id in missed:
        try:
            with sessions.transaction() as db:
                owner.let_go(db, tenant_id, hold_id)
        except Exception as error:  # listed; the next run tries again
            codes.add(_code(error))
    return codes


def job_time(context: Any) -> Any:
    """The instant this run is for: the module reads no clock."""
    return context.scheduled_for


def waiting_charges(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """Pay the charges that wait, withdraw those of an account no longer
    prepaid, and ask for the used days a refund left unpaid. One account's
    fault stays its own."""
    tenant_id = context.tenant_id
    job = running_job()
    if tenant_id is None or job is None:
        raise RuntimeError("this run is started by the job runner only")
    now = job_time(context)
    tenant = TenantScope(tenant_id)
    # not production, with a live connection: it would message and stop real
    # people, so nothing of this run happens (never so in production)
    with sessions.transaction() as db:
        if reaches_real_people(db, tenant_id):
            return JobOutcome(detail="live_connection", counters={})
    with sessions.transaction() as db:
        accounts = list(
            db.scalars(
                select(FundedChargeInstance.billing_account_id)
                .where(
                    FundedChargeInstance.tenant_id == tenant_id,
                    FundedChargeInstance.state == FundedChargeState.PENDING.value,
                )
                .distinct()
            )
        )
        # asking used days again begins a charge: only while charging is on,
        # its own day has come, and nothing before that day
        began = begun_with(db, tenant_id)  # this run charges for this switch only
        today_charges = may_charge(db, tenant_id, company_day(db, tenant_id, now))
        changes = [
            change.change_id
            for change in get_paid_time_changes(db, tenant_id, unpaid_only=True)
            if today_charges
            and may_charge(
                db, tenant_id, company_day(db, tenant_id, change.period_starts_at)
            )
            and charge_state(db, tenant_id, used_days_key(change.change_id)) is None
        ]
    counted = {"accounts": 0, "used_days": 0, "failed": 0, "refused": 0}
    codes: set[str] = _pass_on_let_go(sessions, tenant_id)
    counted["failed"] += len(codes)
    # what is waiting, as the account and its customer are shown it
    unsaid: set[str] = set()
    unrefreshed = 0
    try:
        with sessions.transaction() as db:
            drop_settled(db, tenant_id)
    except Exception as error:  # listed; the money run goes on
        unsaid.add(str(getattr(error, "code", type(error).__name__)))
    for account in accounts:
        refused: list[tuple[Any, DocumentsRefused]] = []
        priced: list[Any] = []
        try:
            with sessions.transaction() as db:
                refresh_account(db, tenant_id, account, now, refused, priced)
            counted["refused"] += len(refused)
            codes.update(error.code for _key, error in refused)
            with sessions.transaction() as db:
                say_why(db, tenant_id, account, now, refused, priced)
        except Exception as error:  # listed; the money run goes on
            unsaid.add(str(getattr(error, "code", type(error).__name__)))
            unrefreshed += 1
    for account in accounts:
        try:
            with sessions.transaction() as db:
                ports = charge_ports()
                reevaluate_account_terms(
                    db,
                    scope=tenant,
                    request=AccountTermsChangedV1(account, now),
                    ports=ports,
                )
                on_account_credit_changed(
                    db,
                    scope=tenant,
                    request=AccountCreditChangedV1(account),
                    ports=ports,
                )
        except FundedChargeStepFailed as error:
            counted["failed"] += 1
            codes.add(error.code)
            with sessions.transaction() as db:
                record_funded_charge_attention(
                    db,
                    scope=tenant,
                    code=error.code,
                    ports=charge_ports(),
                    instance_id=error.instance_id,
                )
        except Exception as error:  # listed; the other accounts go on
            counted["failed"] += 1
            codes.add(_code(error))
            if isinstance(error, DocumentsRefused) and error.key is not None:
                with sessions.transaction() as db:
                    waiting.keep(
                        db,
                        tenant_id,
                        error.key,
                        error.billing_account_id or account,
                        error,
                    )
        else:
            counted["accounts"] += 1
    with sessions.transaction() as db:
        # asked while it was on, lacking something: tried again only while on;
        # "Try again" by a person stays
        kept = (
            waiting.waiting_ids(db, tenant_id)
            if may_charge(db, tenant_id, company_day(db, tenant_id, now))
            else []
        )
    # one message for a bounce, once a charge of that account waits again
    for account in accounts:
        try:
            with sessions.transaction() as db:
                waiting_for = db.scalars(
                    select(FundedChargeInstance.charge_ref).where(
                        FundedChargeInstance.tenant_id == tenant_id,
                        FundedChargeInstance.billing_account_id == account,
                        FundedChargeInstance.state == FundedChargeState.PENDING.value,
                    )
                ).all()
                for bounce in bounces_since(
                    db, tenant_id, account, now - timedelta(days=30)
                ):
                    if _same_thing(bounce, waiting_for):
                        tell_bounced(db, tenant_id, account, bounce)
        except Exception as error:  # listed; the money run goes on
            codes.add(_code(error))
    for waiting_id in kept:
        try:
            with sessions.transaction() as db:
                waiting.retry(db, tenant_id, waiting_id, by_run=True)
                still_charging(db, tenant_id, began)
        except SwitchedOff:
            break
        except Exception as error:  # it stays listed; the others go on
            counted["failed"] += 1
            codes.add(_code(error))
            if (code := waiting.refusal_code(error)) is None:
                continue
            try:
                with sessions.transaction() as db:
                    waiting.failed(db, tenant_id, waiting_id, code)
            except Exception as again:  # the run goes on to the used days
                codes.add(_code(again))
    for change in changes:
        try:
            with sessions.transaction() as db:
                ask_used_days(
                    ListContext(
                        db=db,
                        tenant_id=tenant_id,
                        actor=None,
                        actor_id=job,
                        now=now,
                        permissions=frozenset(),
                        # the organisation's own run; no right comes with it
                        audience=STAFF,
                    ),
                    change,
                )
                still_charging(db, tenant_id, began)
        except SwitchedOff:
            break
        except Exception as error:  # listed; the next run tries again
            counted["failed"] += 1
            codes.add(_code(error))
        else:
            counted["used_days"] += 1
    # what is still short is told only now, after the money was paid out: told
    # before, a customer heard of a shortage this same run then covered
    try:
        with sessions.transaction() as db:
            drop_settled(db, tenant_id)
    except Exception as error:  # listed; the next run tries again
        unsaid.add(str(getattr(error, "code", type(error).__name__)))
    for account in accounts:
        try:
            with sessions.transaction() as db:
                shorts = refresh_short(db, tenant_id, account)
            with sessions.transaction() as db:
                say_short(db, tenant_id, account, shorts)
        except Exception as error:  # listed; the other accounts go on
            unsaid.add(str(getattr(error, "code", type(error).__name__)))
    if accounts and (unrefreshed == len(accounts) or not counted["accounts"]):
        # every account failed: a run that did nothing must not read as done
        raise RuntimeError(f"every account failed: {' '.join(sorted(codes | unsaid))}")
    return JobOutcome(detail=" ".join(sorted(codes)) or None, counters=counted)
