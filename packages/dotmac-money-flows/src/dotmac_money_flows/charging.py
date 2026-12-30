"""The one place a charge is asked for.

The asker says what is charged, never whether the account is prepaid or
postpaid: that is read from the account's terms at ``due_at``. Postpaid is
invoiced; prepaid is invoiced and paid at once when covered, and otherwise waits
without an invoice. The same key with the same content is answered again, never
charged twice. All charges of one call are for one account and one save: the
caller owns the transaction and rolls it back on any error.

A source of charges contributes a ``ChargeSource``; no application wires one.

For now, until the invoice itself is built here, the parts Billing cannot work
out from a charge (tax, parties, numbering, series) come from
``bind_charge_documents``; without it a new charge is refused. For now too, each
postpaid charge gets an invoice of its own.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final, NamedTuple, Protocol
from uuid import UUID

from dotmac_billing import (
    BilledChargeV1,
    BillingConflict,
    BillingPorts,
    BillingRuleViolation,
    CreditInvoice,
    DocumentsRefused,
    GetFundingAvailabilityV1,
    IssueRatedInvoiceV3,
    NumberingProvider,
    ObligationSourceRegistry,
    account_is_closed,
    currency_accounts_of_customer,
    free_money,
    get_billed_charge,
    get_charge_tax_terms,
    get_effective_account_terms,
    get_funding_availability,
    get_paid_time_changes,
    read_funding_availability,
)
from dotmac_kernel.app_keys import LastRestore, last_restore
from dotmac_kernel.audit_record import signed_in_person
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key
from dotmac_kernel.contributions import active_contributions, switched_off_keys
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError, ForbiddenError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Tenant
from dotmac_kernel.money import Money
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_money_flows import waiting
from dotmac_money_flows._billing_road import run_billing
from dotmac_money_flows.contracts import (
    FundedChargePolicyReader,
    FundedChargePorts,
    FundedChargeRefused,
    FundedChargeState,
    RatedChargeKeyV1,
    RatedChargeV1,
    StartFundedChargeV1,
)
from dotmac_money_flows.funded_charge import (
    _find,
    charge_ref_for,
    key_for_charge_ref,
    paid_period,
    pay_from_order,
    start_funded_charge,
    waiting_amount,
)
from dotmac_money_flows.invoice_setup import WaitingCharge, WaitingStatus
from dotmac_money_flows.models import FundedChargeInstance
from dotmac_money_flows.order_funds import order_held, own_money

CHARGE_SOURCES_POINT = "money_flows.charge_sources"
_KINDS = frozenset({"service", "add_on", "usage", "one_off", "used_days"})


#: The version of a charge that has no contract line: it has only the one.
NO_LINE_VERSION: Final = "1"


def no_line_ref(key: RatedChargeKeyV1) -> str:
    """What a charge without a contract line is named by: its own source, the
    same each time it is asked. A contract's line is a UUID, which this never is."""
    return (
        f"money_flows.charge:{key.source_system}:{key.source_kind}:"
        f"{key.source_fact_id}:{key.source_fact_version}"
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class ChargeV1:
    key: RatedChargeKeyV1  # holds no date. Prepaid: line + how many-th charge
    billing_account_id: UUID
    kind: str  # service | add_on | usage | one_off | used_days
    description: str
    price: Money  # the whole period, as agreed
    price_includes_tax: bool
    tax_category: str  # the plan's; "exempt" is said, never left empty
    due_at: datetime
    starts_at: datetime | None  # both: postpaid, or a part of a running period
    ends_at: datetime | None  # neither: prepaid, the period starts when it's paid
    service_ref: str | None  # only if the service is off while this waits
    #: The contract's line and version. What has none, as bought data or a moving
    #: fee, is named by itself: ``no_line_ref`` of its key, and ``NO_LINE_VERSION``.
    contract_line_ref: str
    contract_version: str
    price_version_id: str
    #: The total with tax the customer agreed to; no invoice may say another.
    agreed_total: Money | None = None
    #: A part of a running prepaid period only: the days the source moved the
    #: paid time on after ``ends_at`` (a pause). They are paid for as well.
    days_moved: int = 0
    #: ``starts_at``/``ends_at`` are the whole period and stay so however late
    #: it is paid: the service was kept on through it.
    period_fixed: bool = False
    #: Without a paid period: when it was used or bought, which is what an
    #: account that pays after use is invoiced for. Empty: the day it was due.
    used_in: tuple[datetime, datetime] | None = None
    #: The sold line this is the first bill of (its set-up price or first
    #: period): money set aside for that line's order pays it.
    sale_line: UUID | None = None


@dataclass(frozen=True, slots=True)
class ChargeAnswerV1:
    key: RatedChargeKeyV1
    state: str  # waiting | paid | invoiced | withdrawn | needs_a_look | taken_back
    invoice_id: UUID | None
    starts_at: datetime | None  # the period really charged
    ends_at: datetime | None  # the next charge is due here
    reason: str | None
    invoice_number: str | None = None
    contract_version: str | None = None  # the terms the invoice was made at
    credited_by: str | None = None  # who credited it in full, why and when
    credited_why: str | None = None
    credited_at: datetime | None = None
    #: Taken back because the money never came in, not by a person's credit note.
    money_went_back: bool = False
    #: The part whose money never came in, with and without tax.
    went_back: Money | None = None
    went_back_pre_tax: Money | None = None
    #: All that went back from the invoice, where this charge's part of it
    #: can't be known: a person decides.
    went_back_unclear: Money | None = None
    went_back_words: str = ""
    #: After money left: the days before this one are not billed again.
    settled_until: datetime | None = None
    bounced_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class ChargeSource:
    """Contributed at the point ``money_flows.charge_sources``."""

    source_kind: str  # its key
    #: The charge as it is now; None: no longer asked.
    read: Callable[[Session, UUID, RatedChargeKeyV1], ChargeV1 | None]
    #: Whether a person may stop asking for this one; no answer: never.
    may_stop: Callable[[Session, UUID, RatedChargeKeyV1], bool] | None = None
    #: Whether "Stop" on a waiting charge would mean that nothing after it is
    #: ever asked of a running service; no answer: it never does.
    stop_ends_billing: Callable[[Session, UUID, RatedChargeKeyV1], bool] | None = None
    #: Keeps the answer to "bill this again?" of a void; no answer: none taken.
    answered: (
        Callable[[Session, UUID, RatedChargeKeyV1, bool, UUID | None, str], bool] | None
    ) = None
    #: The moment what is charged was bought or began, where the charge's own
    #: dates say something else (``charging_switch.begun_on``).
    begun: Callable[[Session, UUID, RatedChargeKeyV1], datetime | None] | None = None
    #: When what is charged began, asked after a restore alone; no answer: its
    #: own dates. Not ``begun``: that says from when the run may ask by itself.
    really_began: (
        Callable[[Session, UUID, RatedChargeKeyV1], datetime | None] | None
    ) = None
    #: From which day what is charged was in use; None: never, and no used days
    #: are charged. Not declared: from the period's own start.
    in_use_from: Callable[[Session, UUID, RatedChargeKeyV1], date | None] | None = None
    #: Where another system charges what this charge is of: the part of the days
    #: from the first to the second on which it ran by its own record, or
    #: ``(None, None)`` when that isn't known. None: charged here.
    elsewhere_days: (
        Callable[
            [Session, UUID, RatedChargeKeyV1, date, date],
            tuple[date | None, date | None] | None,
        ]
        | None
    ) = None


class ChargeDocuments(Protocol):
    """What the invoice for a charge needs beyond the charge (for now)."""

    policy: FundedChargePolicyReader
    obligation_sources: ObligationSourceRegistry
    numbering: NumberingProvider

    def total(
        self,
        db: Session,
        *,
        scope: TenantScope,
        charge: ChargeV1,
        at: datetime | None = None,
    ) -> Money:
        """The whole period with tax; with ``at``, what is due for a period
        paid for from then."""

    def invoice(
        self,
        db: Session,
        *,
        scope: TenantScope,
        charge: ChargeV1,
        issue_at: datetime,
    ) -> IssueRatedInvoiceV3: ...


_bound: list[ChargeDocuments] = []


def bind_charge_documents(documents: ChargeDocuments | None) -> None:
    _bound.clear()
    if documents is not None:
        _bound.append(documents)


def _documents() -> ChargeDocuments:
    if not _bound:
        raise FundedChargeRefused("charging_not_configured")
    return _bound[0]


def charge_of(db: Session, tenant_id: UUID, key: RatedChargeKeyV1) -> ChargeV1 | None:
    """The charge as its source holds it now; None: no longer asked."""
    return _source(key).read(db, tenant_id, key)


def _source(key: RatedChargeKeyV1) -> ChargeSource:
    for entry in active_contributions(CHARGE_SOURCES_POINT):
        if isinstance(entry, ChargeSource) and entry.source_kind == key.source_kind:
            return entry
    raise FundedChargeRefused("charge_source_unknown")


def owner_off(key: Any) -> str:
    """The sentence where the module that owns this charge is switched off, so
    that nobody can be asked about it; "" otherwise (running, or never here)."""
    if key.source_kind not in switched_off_keys(CHARGE_SOURCES_POINT):
        return ""
    name = str(key.source_system).replace("_", " ").capitalize()
    return (
        f"{name} holds this charge and is switched off; "
        "an administrator can switch it on."
    )


def stop_would_end_billing(db: Session, tenant_id: UUID, key: Any) -> bool:
    """What its source says of stopping this one; no source: it can be stopped.
    Refused while the source's module is switched off: nobody can say."""
    for entry in active_contributions(CHARGE_SOURCES_POINT):
        if isinstance(entry, ChargeSource) and entry.source_kind == key.source_kind:
            asks = entry.stop_ends_billing
            return asks is not None and asks(db, tenant_id, key)
    if why := owner_off(key):
        raise ConflictError(why, code="blocked")
    return False


def declared_begun(
    db: Session, tenant_id: UUID, key: RatedChargeKeyV1
) -> datetime | None:
    """What the source says of when this began; None: it says nothing."""
    asks = _source(key).begun
    return None if asks is None else asks(db, tenant_id, key)


def began_at(db: Session, tenant_id: UUID, charge: Any) -> datetime:
    """When what this charge is of began: what its source says, else the start of
    its period, else of the use, else the moment it is due (D-1795)."""
    asks = _source(charge.key).really_began
    said = None if asks is None else asks(db, tenant_id, charge.key)
    return (
        said
        or charge.starts_at
        or (charge.used_in[0] if charge.used_in else None)
        or charge.due_at
    )


def may_stop(db: Session, tenant_id: UUID, key: RatedChargeKeyV1) -> bool:
    asks = _source(key).may_stop
    return asks is not None and asks(db, tenant_id, key)


def lock_account(db: Session, tenant_id: UUID, billing_account_id: UUID) -> None:
    """Hold the account until the save ends, so that no money lands on a charge
    while its source decides what becomes of it."""
    scope = TenantScope(tenant_id)
    get_funding_availability(
        db, scope=scope, request=GetFundingAvailabilityV1(scope, billing_account_id)
    )


def account_first(db: Session, tenant_id: UUID, billing_account_id: UUID) -> None:
    """Before a waiting row is locked, its account: one order on every road
    (D-1657), so that two of them can't block each other."""
    try:
        lock_account(db, tenant_id, billing_account_id)
    except BillingRuleViolation:
        pass  # billing holds no such account: what asks for it says so


def _total(
    db: Session, scope: TenantScope, charge: ChargeV1, at: datetime | None = None
) -> Money:
    try:
        total = _documents().total(db, scope=scope, charge=charge, at=at)
        # refused as the invoice would be: nothing is asked before the yes
        if charge.agreed_total is not None and total != charge.agreed_total:
            raise DocumentsRefused(
                "total_differs",
                f"Tax gives {total.amount}, not the "
                f"{charge.agreed_total.amount} agreed.",
            )
        return total
    except DocumentsRefused as refused:
        refused.key, refused.billing_account_id = charge.key, charge.billing_account_id
        raise


def _today_total(
    db: Session, scope: TenantScope, key: RatedChargeKeyV1, billed: Any
) -> Decimal:
    """What a period billed before costs at today's tax, as its charge would be
    taxed now; what was billed only where the source holds it no longer or tax
    refuses, and then nothing is charged either."""
    charge = _source(key).read(db, scope.tenant_id, key)
    if charge is not None:
        try:
            return _total(db, scope, charge).amount
        except DocumentsRefused:
            pass
    return billed.total_amount.amount


def price_of(db: Session, scope: TenantScope, charge: ChargeV1) -> Money:
    """With tax, as the charge would be priced now; refused as it would be."""
    return _total(db, scope, charge)


class _Rated:
    """A ``ChargeSource`` as the funded charge reads it."""

    @property
    def may_withhold(self) -> bool:
        return bool(getattr(_documents(), "may_withhold", True))

    def amount_due(
        self, db: Session, *, scope: TenantScope, key: RatedChargeKeyV1, at: datetime
    ) -> Money:
        charge = _source(key).read(db, scope.tenant_id, key)
        if charge is None:
            raise FundedChargeRefused("charge_not_found")
        return _total(db, scope, charge, at)

    def read(
        self, db: Session, *, scope: TenantScope, key: RatedChargeKeyV1
    ) -> RatedChargeV1 | None:
        charge = _source(key).read(db, scope.tenant_id, key)
        if charge is None:
            return None
        return RatedChargeV1(
            key=key,
            billing_account_id=charge.billing_account_id,
            service_ref=charge.service_ref,
            total=_total(db, scope, charge),
            due_at=charge.due_at,
            period_starts_at=charge.starts_at,
            period_ends_at=charge.ends_at,
            days_moved=charge.days_moved,
            period_fixed=charge.period_fixed,
            sale_line=charge.sale_line,
        )

    def dated(
        self, db: Session, *, scope: TenantScope, key: RatedChargeKeyV1
    ) -> RatedChargeV1 | None:
        """A charge's dates without working out tax: ``total`` here is the bare
        price and is never an amount due."""
        charge = _source(key).read(db, scope.tenant_id, key)
        if charge is None:
            return None
        return RatedChargeV1(
            key=key,
            billing_account_id=charge.billing_account_id,
            service_ref=charge.service_ref,
            total=charge.price,
            due_at=charge.due_at,
            period_starts_at=charge.starts_at,
            period_ends_at=charge.ends_at,
            days_moved=charge.days_moved,
            period_fixed=charge.period_fixed,
            sale_line=charge.sale_line,
        )

    def issue_command(
        self,
        db: Session,
        *,
        scope: TenantScope,
        key: RatedChargeKeyV1,
        issue_at: datetime,
    ) -> IssueRatedInvoiceV3:
        charge = _source(key).read(db, scope.tenant_id, key)
        if charge is None:
            raise FundedChargeRefused("charge_not_found")
        try:
            return _documents().invoice(
                db, scope=scope, charge=charge, issue_at=issue_at
            )
        except DocumentsRefused as refused:
            refused.key = charge.key
            refused.billing_account_id = charge.billing_account_id
            raise


def charge_ports() -> FundedChargePorts:
    """The funded-charge ports over the contributed sources, for the events that
    pay a waiting charge."""
    documents = _documents()
    return FundedChargePorts(
        charges=_Rated(),
        policy=documents.policy,
        obligation_sources=documents.obligation_sources,
        numbering=documents.numbering,
    )


def _refuse_other(
    charge: ChargeV1, billed: BilledChargeV1 | Any, total: Money, pre_tax: Money
) -> None:
    """``billed`` (a billed charge or an obligation to be) is this charge."""
    asked = total if charge.price_includes_tax else pre_tax
    part = charge.starts_at is not None
    if (
        billed.billing_account_id != charge.billing_account_id
        or billed.contract_line_ref != charge.contract_line_ref
        or billed.contract_version != charge.contract_version
        or billed.price_version_id != charge.price_version_id
        or asked.currency != charge.price.currency
        or (asked.amount > charge.price.amount and not charge.days_moved)
        or (not part and asked.amount != charge.price.amount)
    ):
        raise ConflictError(
            "This charge was asked for with other content.", code="effect_differs"
        )


def _billed(
    db: Session, scope: TenantScope, key: RatedChargeKeyV1
) -> BilledChargeV1 | None:
    return get_billed_charge(
        db,
        scope=scope,
        source_system=key.source_system,
        source_kind=key.source_kind,
        source_fact_id=key.source_fact_id,
        source_fact_version=key.source_fact_version,
    )


def charge_state(
    db: Session, tenant_id: UUID, key: RatedChargeKeyV1
) -> ChargeAnswerV1 | None:
    """Where a charge stands; None if it was never taken. A charge waiting for
    something its invoice needs says ``needs_a_look`` and what."""
    taken = _taken(db, tenant_id, key)
    if taken is not None:
        return taken
    reason = waiting.reason_of(db, tenant_id, key)
    if reason is None:
        return None
    return ChargeAnswerV1(key, "needs_a_look", None, None, None, reason)


def charge_account(db: Session, tenant_id: UUID, key: RatedChargeKeyV1) -> UUID | None:
    """The account a charge asked for stands on: the funded charge's, else the
    waiting one's; None where neither is kept. Its source holds this one
    (``lock_account``), whoever pays for the service by now (D-1906). Read only."""
    funded = _find(db, tenant_id, charge_ref=charge_ref_for(key))
    if funded is not None:
        return funded.billing_account_id
    kept = waiting._row(db, tenant_id, key)
    return None if kept is None else kept.billing_account_id


def charge_stopped(db: Session, tenant_id: UUID, key: RatedChargeKeyV1) -> bool:
    """Whether a person pressed "Stop" on a charge that waited: it is never
    asked again. Read only, nothing is locked."""
    row = waiting._row(db, tenant_id, key)
    return row is not None and row.status == WaitingStatus.stopped


def open_charges(
    db: Session, tenant_id: UUID, source_system: str
) -> list[RatedChargeKeyV1]:
    """Every charge of one source that may be unfinished, the oldest first,
    without being given them (D-1188). Money held for a period that has begun is
    paid and stands here too: pass what matters to ``standing_charges``, which
    looks at each, so that only those are looked at one by one (D-1233)."""
    funded, kept = FundedChargeInstance, WaitingCharge
    refs = db.scalars(
        select(funded.charge_ref)
        .where(
            funded.tenant_id == tenant_id,
            funded.charge_ref.startswith(
                f"{len(source_system)}:{source_system}", autoescape=True
            ),
            funded.state.in_(
                (
                    FundedChargeState.PENDING.value,
                    FundedChargeState.ATTENTION_REQUIRED.value,
                )
            ),
        )
        .order_by(funded.created_at, funded.id)
    )
    found = dict.fromkeys(key_for_charge_ref(ref) for ref in refs)
    for row in db.scalars(
        select(kept)
        .where(
            kept.tenant_id == tenant_id,
            kept.source_system == source_system,
            kept.status.in_((WaitingStatus.waiting, WaitingStatus.never)),
        )
        .order_by(kept.created_at, kept.id)
    ):
        key = RatedChargeKeyV1(
            row.source_system,
            row.source_kind,
            row.source_fact_id,
            row.source_fact_version,
        )
        found[key] = None
    return list(found)


def standing_charges(
    db: Session, tenant_id: UUID, keys: Sequence[RatedChargeKeyV1]
) -> list[RatedChargeKeyV1]:
    """Of these charges, those nobody has finished: money that waits or needs a
    look, or an invoice that could not be made and that nobody stopped. Asked in
    two questions for every 5,000, however many there are (D-1078)."""
    by_ref = {charge_ref_for(key): key for key in keys}
    refs = list(by_ref)
    wanted = set(keys)
    found: set[RatedChargeKeyV1] = set()
    for at in range(0, len(refs), 5000):
        piece = refs[at : at + 5000]
        funded = FundedChargeInstance
        found.update(
            by_ref[ref]
            for ref in db.scalars(
                select(funded.charge_ref).where(
                    funded.tenant_id == tenant_id,
                    funded.charge_ref.in_(piece),
                    funded.state.in_(
                        (
                            FundedChargeState.PENDING.value,
                            FundedChargeState.ATTENTION_REQUIRED.value,
                        )
                    ),
                )
            )
        )
        kept = WaitingCharge
        for row in db.scalars(
            select(kept).where(
                kept.tenant_id == tenant_id,
                kept.source_fact_id.in_([by_ref[r].source_fact_id for r in piece]),
                kept.status.in_((WaitingStatus.waiting, WaitingStatus.never)),
            )
        ):
            key = RatedChargeKeyV1(
                row.source_system,
                row.source_kind,
                row.source_fact_id,
                row.source_fact_version,
            )
            if key in wanted:
                found.add(key)
    # money held for a period that has begun is paid: asked only of the open ones
    return [
        key
        for key in keys
        if key in found
        and ((said := charge_state(db, tenant_id, key)) is None or said.state != "paid")
    ]


#: Paid charges whose period is being read from their source just now.
_reading: ContextVar[frozenset[str]] = ContextVar(
    "paid_period_read", default=frozenset()
)


def _taken(
    db: Session, tenant_id: UUID, key: RatedChargeKeyV1
) -> ChargeAnswerV1 | None:
    """Where the money of a charge stands."""
    row = _find(db, tenant_id, charge_ref=charge_ref_for(key))
    billed = _billed(db, TenantScope(tenant_id), key)
    reason = None if row is None else row.reason_code
    if billed is not None and billed.invoice_id is not None:
        if billed.credited_in_full:
            state = "taken_back"
        elif billed.voided:
            state = "withdrawn"
        else:
            state = "invoiced" if row is None else "paid"
        return ChargeAnswerV1(
            key,
            state,
            billed.invoice_id,
            billed.period_starts_at,
            billed.period_ends_at,
            reason,
            billed.invoice_number,
            contract_version=billed.contract_version,
            credited_by=billed.credited_by,
            credited_why=billed.credited_why,
            credited_at=billed.credited_at,
            money_went_back=billed.money_went_back,
            went_back=billed.went_back,
            went_back_pre_tax=billed.went_back_pre_tax,
            went_back_unclear=billed.went_back_unclear,
            went_back_words=billed.went_back_words,
            settled_until=billed.settled_until,
            bounced_at=billed.bounced_at,
        )
    if row is None:
        return None
    if row.paid_from is not None and row.state == FundedChargeState.PENDING.value:
        ref = row.charge_ref
        if ref in _reading.get():  # its source asks how it stands: it is paid
            return ChargeAnswerV1(key, "paid", None, None, None, reason)
        token = _reading.set(_reading.get() | {ref})
        try:
            period = paid_period(db, tenant_id, row, charge_ports())
        finally:
            _reading.reset(token)
        if period is not None:
            return ChargeAnswerV1(key, "paid", None, *period, reason)
    state = {
        FundedChargeState.PENDING.value: "waiting",
        FundedChargeState.WITHDRAWN.value: "withdrawn",
    }.get(row.state, "needs_a_look")
    return ChargeAnswerV1(key, state, None, None, None, reason)


def needs_period(
    db: Session, tenant_id: UUID, billing_account_id: UUID, at: datetime
) -> bool:
    """Whether a charge of this account says its period: postpaid does, a
    prepaid period starts when it is paid. Read from the account's terms; where
    there are none the charge can't be shaped and is refused
    ``no_account_terms``, for a person to look at."""
    try:
        terms = get_effective_account_terms(
            db, scope=TenantScope(tenant_id), account_id=billing_account_id, at=at
        )
    except BillingRuleViolation as error:
        raise FundedChargeRefused("no_account_terms") from error
    return terms.contract_type.value != "prepaid"


#: The period of an account's terms as a subscription counts one.
_TERM_PERIODS: Final = {
    "daily": ("day", 1),
    "monthly": ("month", 1),
    "quarterly": ("month", 3),
    "annually": ("month", 12),
}


def prepaid_period_differs(
    db: Session,
    tenant_id: UUID,
    account_id: UUID,
    unit: str,
    count: int,
    at: datetime,
) -> bool:
    """Whether a price per ``count`` ``unit`` can't be charged to this account
    ahead: a prepaid charge covers the period of the account's terms. An account
    that pays after use, or has no terms yet, differs from nothing."""
    try:
        if needs_period(db, tenant_id, account_id, at):
            return False
    except (FundedChargeRefused, DocumentsRefused):
        return False
    terms = get_effective_account_terms(
        db, scope=TenantScope(tenant_id), account_id=account_id, at=at
    )
    if unit == "year":
        unit, count = "month", 12 * count
    return _TERM_PERIODS.get(terms.period.value) != (unit, count)


def accounts_of(
    db: Session, tenant_id: UUID, customer_id: UUID | None
) -> tuple[tuple[UUID, str], ...]:
    """``(id, currency)`` of the customer's billing accounts."""
    if customer_id is None:
        # an order may name no customer: accounts naming none are strangers'
        return ()
    return currency_accounts_of_customer(
        db, scope=TenantScope(tenant_id), customer_id=customer_id
    )


def account_closed(db: Session, tenant_id: UUID, account_id: UUID) -> bool:
    """Nothing new is sold on a closed account."""
    return account_is_closed(db, tenant_id, account_id)


def covers_again(
    db: Session,
    tenant_id: UUID,
    account_id: UUID,
    key: RatedChargeKeyV1,
    *,
    needs: Decimal | None = None,
    beside: Sequence[RatedChargeKeyV1] = (),
    held: Mapping[RatedChargeKeyV1, Decimal] | None = None,
) -> bool:
    """Whether the account's unused money and goodwill cover the billed period
    of ``key`` once more, at today's VAT: at ``needs`` where its price has changed,
    and with the periods of ``beside``, which take from the same money.
    ``held``: what is set aside for the coming period of a key, which counts for
    that one only; a line of ``beside`` with money set aside asks nothing
    more."""
    scope = TenantScope(tenant_id)
    billed = _billed(db, scope, key)
    if billed is None:
        return False
    get_funding_availability(  # takes the account lock
        db, scope=scope, request=GetFundingAvailabilityV1(scope, account_id)
    )
    aside = held or {}
    had: dict[UUID, Decimal] = {}  # of each order line's money, already counted

    def short(of: RatedChargeKeyV1, amount: Decimal) -> Decimal:
        # first what is set aside for this key's coming period, then its
        # order's own money, which is there once per order (D-756, D-706)
        left = max(amount - aside.get(of, Decimal(0)), Decimal(0))
        charge = _source(of).read(db, tenant_id, of)
        if order_held(db, scope, account_id, charge and charge.sale_line) is None:
            return left
        # no more than this line's share of the order's money (D-932, D-980)
        line = charge.sale_line
        own = min(left, own_money(db, scope, account_id, line, had))
        own = max(own, Decimal(0))
        had[line] = had.get(line, Decimal(0)) + own
        return left - own

    if needs is None:
        needs = _today_total(db, scope, key, billed)
    wanted = short(key, needs)
    for other in beside:
        # its coming period is set aside in full, at its own price: what it
        # cost last time says nothing (D-807)
        if other in aside:
            continue
        found = _billed(db, scope, other)
        if found is not None:
            wanted += short(other, _today_total(db, scope, other, found))
        else:  # asked again and waiting: not billed yet
            try:
                waits = waiting_amount(db, tenant_id, other)
            except DocumentsRefused:
                return False  # it can't be said to be covered
            wanted += short(other, waits)
    free = free_money(db, scope=scope, account_id=account_id)
    from dotmac_money_flows.funded_charge import goodwill_left

    goodwill = goodwill_left(db, scope, account_id, billed.total_amount.currency.code)
    return bool(free + goodwill >= wanted)


def total_again(db: Session, tenant_id: UUID, charge: ChargeV1) -> Decimal | None:
    """What ``charge`` would come to asked today, VAT included: the calculation
    the charge itself uses. None where it can't be worked out."""
    try:
        return _total(db, TenantScope(tenant_id), charge).amount
    except DocumentsRefused:
        return None


def _shown_free(db: Session, scope: TenantScope, account_id: UUID) -> Money:
    """What nothing is held of, read without the account lock."""
    funds = read_funding_availability(
        db, scope=scope, request=GetFundingAvailabilityV1(scope, account_id)
    )
    free = free_money(db, scope=scope, account_id=account_id)
    return Money.of(free, funds.unrestricted.currency)


def unused_money(db: Session, tenant_id: UUID, account_id: UUID) -> Money:
    """The account's unused money, held money left out. To be shown: the account
    is not held, and a charge asks again."""
    scope = TenantScope(tenant_id)
    return _shown_free(db, scope, account_id)


def renewal_need(
    db: Session, tenant_id: UUID, account_id: UUID, keys: Sequence[RatedChargeKeyV1]
) -> tuple[Money, Money] | None:
    """What the billed periods of ``keys`` came to, VAT included, and the
    account's unused money; None where one of them was never billed."""
    scope = TenantScope(tenant_id)
    billed = [_billed(db, scope, key) for key in keys]
    totals = [one.total_amount for one in billed if one is not None]
    if not totals or len(totals) != len(billed):
        return None
    needs = totals[0]
    for more in totals[1:]:
        needs = needs + more
    # shown only: the account is not held, the charge itself asks again
    return needs, _shown_free(db, scope, account_id)


def credit_unused(
    ctx: ListContext,
    key: RatedChargeKeyV1,
    used_until: datetime,
    reason: str,
    *,
    days_moved: int = 0,
    share: Decimal = Decimal(1),
    ref: str = "unused",
    of_original: bool = False,
) -> UUID | None:
    """Credit the days of a billed period after ``used_until``, in the caller's
    save; None when there is nothing to give back. The whole days not used, as a
    share of the invoiced total. Billing's credit command asks its own right and
    refuses what may not be credited; asked twice it credits once.
    ``days_moved``: the days the source moved the paid time on (a pause), which
    are paid for and not used. ``share``: the part of the price that is given
    up, under a ``ref`` of its own (a change to a smaller price).
    ``of_original``: ``share`` is already less what went back, so the days are
    those of the period as first billed, not of the shortened one."""
    scope = TenantScope(ctx.tenant_id)
    billed = _billed(ctx.db, scope, key)
    if billed is None or billed.invoice_id is None:
        return None
    if billed.voided or billed.credited_in_full:
        return None
    starts, ends = billed.period_starts_at, billed.period_ends_at
    if starts is None or ends is None:
        return None
    if of_original:
        ends = getattr(billed, "original_ends_at", None) or ends
    if used_until >= ends + timedelta(days=days_moved):
        return None
    first, last, used = (
        company_day(ctx.db, ctx.tenant_id, moment)
        for moment in (starts, ends, max(used_until, starts))
    )
    paid_days = (last - first).days
    unused = min(paid_days, (last - used).days + days_moved)
    # a shortened period: each day is still worth a day of the period as billed
    original = getattr(billed, "original_ends_at", None) or ends
    whole = (company_day(ctx.db, ctx.tenant_id, original) - first).days
    if whole <= 0 or unused <= 0:
        return None
    total = billed.total_amount
    part = (total.amount * share * unused / whole).quantize(
        Decimal(1).scaleb(-total.currency.minor_units), rounding=ROUND_HALF_UP
    )
    if part <= 0:
        return None
    charge_ref = charge_ref_for(key)
    return run_billing(
        ctx.db,
        scope,
        "billing.invoice.credit",
        CreditInvoice(
            invoice_id=billed.invoice_id,
            total=Money.of(part, total.currency),
            # The day it ended, so that asking again is the same request.
            occurred_at=used_until,
            source_ref=f"{ref}:{charge_ref}",
            reason=reason,
            actor_ref=ctx.actor_id,
        ),
        key=f"{ref}:{charge_ref}",
        at=ctx.now,
    )


def _check(charge: ChargeV1) -> None:
    dated = (charge.starts_at, charge.ends_at)
    if (
        charge.kind not in _KINDS
        or not charge.description.strip()
        or not charge.tax_category.strip()
        or not charge.contract_line_ref
        # what an invoice line can hold; longer would undo the whole save
        or len(charge.contract_line_ref) > 255
        or not charge.contract_version
        or not charge.price.is_positive
        or charge.days_moved < 0
        or (charge.days_moved and dated[1] is None)
        or charge.due_at.utcoffset() is None
        or (dated[0] is None) != (dated[1] is None)
        or (dated[0] is not None and dated[1] is not None and not dated[0] < dated[1])
        or (
            charge.used_in is not None
            and (
                any(at.utcoffset() is None for at in charge.used_in)
                or not charge.used_in[0] < charge.used_in[1]
            )
        )
    ):
        raise FundedChargeRefused("charge_invalid")


def _ask(
    db: Session, scope: TenantScope, charge: ChargeV1, *, keep_refused: bool = False
) -> ChargeAnswerV1:
    """Charge it; what lacks something for its invoice is kept, with the reason,
    instead of being refused back to its source. Nothing of an invoice or its
    tax is stored before such a refusal. With ``keep_refused`` (a run, not a
    person's press) a charge billing refuses is undone alone and kept waiting, so
    the account's other charges are asked."""
    stopped = waiting.stopped(db, scope.tenant_id, charge.key)
    kept = None
    if not stopped:
        try:
            answer = (
                _asked_alone(db, scope, charge)
                if keep_refused
                else _asked(db, scope, charge)
            )
        except DocumentsRefused as refused:
            kept = waiting.keep(
                db, scope.tenant_id, charge.key, charge.billing_account_id, refused
            )
        else:
            if answer.invoice_id is not None:
                waiting.charged(db, scope.tenant_id, charge.key)
            elif answer.state == "withdrawn":
                waiting.withdrawn(db, scope.tenant_id, charge.key)
            return answer
    reason = kept or waiting.reason_of(db, scope.tenant_id, charge.key)
    return ChargeAnswerV1(charge.key, "needs_a_look", None, None, None, reason)


def _asked_alone(db: Session, scope: TenantScope, charge: ChargeV1) -> ChargeAnswerV1:
    """This charge in its own savepoint: what is wrong with it is said as a
    refusal to keep, and the account's other charges go on. A busy or changed
    record and a database fault are not caught."""
    try:
        with conflict_savepoint(db):
            return _asked(db, scope, charge)
    except DocumentsRefused:
        raise
    except (BillingRuleViolation, BillingConflict) as error:
        refused = error
        said = f"Billing refused it: {error}"
    except FundedChargeRefused as error:
        refused = error
        said = f"It was refused: {error.code}."
    except ConflictError as error:
        # the second: no number until a person has answered after a restore
        if error.code not in ("effect_differs", "numbering.restore_not_answered"):
            raise
        refused = error
        said = str(error)
    raise DocumentsRefused("charge_refused", said) from refused


def _asked(db: Session, scope: TenantScope, charge: ChargeV1) -> ChargeAnswerV1:
    key = charge.key
    answer = _taken(db, scope.tenant_id, key)
    if answer is not None:
        billed = _billed(db, scope, key)
        if billed is not None:
            _refuse_other(charge, billed, billed.total_amount, billed.pre_tax_amount)
        elif answer.state != "withdrawn" and (
            _source(key).read(db, scope.tenant_id, key) != charge
        ):
            raise ConflictError(
                "This charge was asked for with other content.", code="effect_differs"
            )
        return answer
    # kept with this reason, tried daily, invoiced once the account is open again
    if account_is_closed(db, scope.tenant_id, charge.billing_account_id):
        raise DocumentsRefused(
            "account_closed",
            # the list links the account: its name is not kept in this text
            f"The {charge.price.currency.code} billing account is closed: reopen it.",
        )
    if _source(key).read(db, scope.tenant_id, key) != charge:
        raise ConflictError(
            "The charge is not what its source holds now.", code="effect_differs"
        )
    try:
        terms = get_effective_account_terms(
            db, scope=scope, account_id=charge.billing_account_id, at=charge.due_at
        )
    except BillingRuleViolation as error:
        raise DocumentsRefused(
            "terms_missing", "The billing account has no payment terms."
        ) from error
    if terms.contract_type.value == "prepaid":
        start_funded_charge(
            db, scope=scope, command=StartFundedChargeV1(key), ports=charge_ports()
        )
    else:
        _held_after_restore(db, scope.tenant_id, charge)
        documents = _documents()
        command = documents.invoice(
            db, scope=scope, charge=charge, issue_at=charge.due_at
        )
        asked = command.obligation
        if (
            asked.source_system,
            asked.source_kind,
            asked.source_fact_id,
            asked.source_fact_version,
        ) != (
            key.source_system,
            key.source_kind,
            key.source_fact_id,
            key.source_fact_version,
        ) or (
            charge.starts_at is not None
            and (asked.service_period.starts_at, asked.service_period.ends_at)
            != (charge.starts_at, charge.ends_at)
        ):
            raise FundedChargeRefused("charge_command_mismatch")
        _refuse_other(charge, asked, asked.total_amount, asked.pre_tax_amount)
        invoice_id = run_billing(
            db,
            scope,
            "billing.invoice.issue",
            command,
            key=(
                f"charge:{key.source_system}:{key.source_kind}:"
                f"{key.source_fact_id}:{key.source_fact_version}"
            ),
            at=command.due_date_basis.issued_at or charge.due_at,
            ports=BillingPorts(
                numbering=documents.numbering,
                obligation_sources=documents.obligation_sources,
            ),
        )
        if charge.sale_line is not None:
            pay_from_order(
                db,
                scope,
                charge.billing_account_id,
                charge.sale_line,
                invoice_id,
                charge_ref_for(key),
                command.due_date_basis.issued_at or charge.due_at,
            )
    taken = _taken(db, scope.tenant_id, key)
    if taken is None:
        raise FundedChargeRefused("charge_not_recorded")
    return taken


def _unanswered(db: Session, tenant_id: UUID, charge: ChargeV1) -> LastRestore | None:
    """The last restore, where this charge is of something begun before its pause
    and nobody has said "Bill it" for that restore."""
    restore = last_restore(db)
    if restore is None or began_at(db, tenant_id, charge) >= restore.restored_until:
        return None
    if waiting.answered(db, tenant_id, charge.key, restore.mark):
        return None
    return restore


def may_have_been_billed(db: Session, tenant_id: UUID, charge: ChargeV1) -> bool:
    """Whether asking this charge now would keep it for a person, because of a
    restore. By reading only, for a preview."""
    if _unanswered(db, tenant_id, charge) is None:
        return False
    try:
        return needs_period(db, tenant_id, charge.billing_account_id, charge.due_at)
    except (FundedChargeRefused, DocumentsRefused):
        return False


def _held_after_restore(db: Session, tenant_id: UUID, charge: ChargeV1) -> None:
    """A restored database doesn't know what was billed in the lost hours
    (D-1795): a charge of what began before the pause waits until a person says
    to bill it, or stops it. Only for accounts that pay after use: prepaid money
    pays what it covers, and is never a debt."""
    restore = _unanswered(db, tenant_id, charge)
    if restore is None:
        return
    ahead = (
        "Press Bill it, or Stop."
        if waiting.BILL_AGAIN_READY
        else "Billing it again isn't open yet. If it was billed, press Stop."
    )
    refused = DocumentsRefused(
        "after_restore",
        "It may have been billed before the database was restored "
        f"({company_day(db, tenant_id, restore.restored_until):%d %B %Y}). "
        f"{ahead}",
    )
    refused.restore = restore.mark
    refused.key = charge.key
    refused.billing_account_id = charge.billing_account_id
    raise refused


def _require_charger(ctx: ListContext) -> None:
    person: Any = signed_in_person(ctx.db)
    tenant = ctx.db.get(Tenant, ctx.tenant_id)
    if (
        person is None
        or tenant is None
        or str(person.id) != str(ctx.actor_id)
        or not authorize_party(
            ctx.db, tenant=tenant, party=person, code="billing.invoice.issue"
        )
    ):
        raise ForbiddenError("You do not have the right to do this.")


class _Invoiced(NamedTuple):
    """What used days need of a charge nobody answers for any more."""

    description: str
    price_includes_tax: bool
    tax_category: str


def _used_days(db: Session, tenant_id: UUID, key: RatedChargeKeyV1) -> ChargeV1 | None:
    """The used time a refund left unpaid, taxed as the charge it came from."""
    found = get_paid_time_changes(db, tenant_id, change_id=UUID(key.source_fact_id))
    if not found or not found[0].used_unpaid.is_positive:
        return None
    change = found[0]
    origin = RatedChargeKeyV1(
        change.source_system,
        change.source_kind,
        change.source_fact_id,
        change.source_fact_version,
    )
    # no price or tax is taken from an invoice for one charged elsewhere
    if _elsewhere_days(db, tenant_id, origin, change) is not None:
        return None
    scope = TenantScope(tenant_id)
    first = _source(origin).read(db, tenant_id, origin)
    if first is None:
        # the service has ended: price and tax as the credited invoice had them
        billed = _billed(db, scope, origin)
        terms = billed and get_charge_tax_terms(
            db, scope=scope, obligation_id=billed.obligation_id
        )
        if not terms or not terms[0].startswith("category:"):
            return None
        first = _Invoiced(
            "Service used before the payment was taken back",
            terms[1],
            terms[0].removeprefix("category:").rsplit(":from:", 1)[0],
        )
    price = change.used_unpaid
    if not first.price_includes_tax:
        # without tax, split as the first invoice was
        billed = _billed(db, TenantScope(tenant_id), origin)
        if billed is None:
            return None
        share = price.amount * billed.pre_tax_amount.amount
        price = Money.of(
            (share / billed.total_amount.amount).quantize(
                Decimal(1).scaleb(-price.currency.minor_units), rounding=ROUND_HALF_UP
            ),
            price.currency,
        )
    return ChargeV1(
        key=key,
        billing_account_id=change.billing_account_id,
        kind="used_days",
        description=first.description,
        price=price,
        price_includes_tax=first.price_includes_tax,
        tax_category=first.tax_category,
        due_at=change.recorded_at,
        starts_at=change.period_starts_at,
        ends_at=change.recorded_at,
        service_ref=None,
        contract_line_ref=change.contract_line_ref,
        contract_version=change.contract_version,
        price_version_id=change.price_version_id,
    )


USED_DAYS_SOURCE = ChargeSource("used_days", _used_days)


class _InUseFrom:
    """Billing's "billing.service_in_use_from", answered by the charge's owner."""

    def began(
        self, db: Session, tenant_id: UUID, key: tuple[str, str, str, str]
    ) -> datetime | None:
        """``began_at`` of a charge of ours, for the invoice; None: not one."""
        charge_key = RatedChargeKeyV1(*key)
        for entry in active_contributions(CHARGE_SOURCES_POINT):
            if isinstance(entry, ChargeSource) and (
                entry.source_kind == charge_key.source_kind
            ):
                charge = entry.read(db, tenant_id, charge_key)
                return None if charge is None else began_at(db, tenant_id, charge)
        return None

    def in_use_from(
        self, db: Session, tenant_id: UUID, key: tuple[str, str, str, str]
    ) -> tuple[bool, date | None]:
        charge = RatedChargeKeyV1(*key)
        for entry in active_contributions(CHARGE_SOURCES_POINT):
            if isinstance(entry, ChargeSource) and (
                entry.source_kind == charge.source_kind
            ):
                if entry.in_use_from is None:
                    break
                return True, entry.in_use_from(db, tenant_id, charge)
        if charge.source_kind in switched_off_keys(CHARGE_SOURCES_POINT):
            raise BillingRuleViolation(
                "source_switched_off", "the owner of this charge is switched off"
            )
        return False, None


IN_USE_FROM: Final = _InUseFrom()


def _elsewhere_days(
    db: Session, tenant_id: UUID, origin: RatedChargeKeyV1, change: Any
) -> tuple[date | None, date | None] | None:
    asks = _source(origin).elsewhere_days
    if asks is None:
        return None
    return asks(
        db,
        tenant_id,
        origin,
        company_day(db, tenant_id, change.period_starts_at),
        company_day(db, tenant_id, change.recorded_at),
    )


def used_days_key(change_id: UUID) -> RatedChargeKeyV1:
    return RatedChargeKeyV1("money_flows", "used_days", str(change_id), "1")


def _list_used_days(
    db: Session, tenant_id: UUID, key: RatedChargeKeyV1
) -> ChargeAnswerV1 | None:
    """Used days nothing can price are listed, so that a person sees them and can
    stop them; they are never dropped by themselves."""
    found = get_paid_time_changes(db, tenant_id, change_id=UUID(key.source_fact_id))
    if not found or not found[0].used_unpaid.is_positive:
        return None
    change = found[0]
    amount = f"{change.used_unpaid.currency.code} {change.used_unpaid.amount:,}"
    days = _elsewhere_days(
        db,
        tenant_id,
        RatedChargeKeyV1(
            change.source_system,
            change.source_kind,
            change.source_fact_id,
            change.source_fact_version,
        ),
        change,
    )
    if days is not None:
        first, last = days
        used = (
            f"Used days from {first:%Y-%m-%d} to {last:%Y-%m-%d}: the amount is "
            "not known here."
            if first is not None and last is not None
            else "Used days: not known here."
        )
        waiting.keep(
            db,
            tenant_id,
            key,
            change.billing_account_id,
            DocumentsRefused(
                "used_days_elsewhere",
                f"{used} It is charged elsewhere. Stop it to write them off.",
            ),
        )
        return charge_state(db, tenant_id, key)
    since = company_day(db, tenant_id, change.period_starts_at)
    until = company_day(db, tenant_id, change.recorded_at)
    waiting.keep(
        db,
        tenant_id,
        key,
        change.billing_account_id,
        DocumentsRefused(
            "used_days_unpriced",
            f"{amount} for used days from {since:%Y-%m-%d} to "
            f"{until:%Y-%m-%d} {waiting.UNPRICED}: the first charge "
            "can't be read and its invoice names no tax category. Stop it to "
            "write them off.",
        ),
    )
    return charge_state(db, tenant_id, key)


def ask_used_days(ctx: ListContext, change_id: UUID) -> ChargeAnswerV1 | None:
    """Ask for the used days one refund left unpaid; asked twice, one charge."""
    key = used_days_key(change_id)
    answer = charge_state(ctx.db, ctx.tenant_id, key)
    if answer is not None:
        return answer
    charge = _used_days(ctx.db, ctx.tenant_id, key)
    if charge is None:
        return _list_used_days(ctx.db, ctx.tenant_id, key)
    return ask_for_charges(ctx, [charge], Key("job", f"used_days:{change_id}"))[0]


def ask_for_charges(
    ctx: ListContext, charges: Sequence[ChargeV1], request: Key
) -> tuple[ChargeAnswerV1, ...]:
    """Charge one account, in the given order, in the caller's save."""
    # Background work, or a person who may issue invoices.
    if request.kind != "job":
        _require_charger(ctx)
    if len({charge.billing_account_id for charge in charges}) > 1:
        raise FundedChargeRefused("one_account_per_call")
    for charge in charges:
        _check(charge)
    scope = TenantScope(ctx.tenant_id)
    if charges:  # one account a call: taken once, before any waiting row
        account_first(ctx.db, ctx.tenant_id, charges[0].billing_account_id)
    return tuple(
        _ask(ctx.db, scope, charge, keep_refused=request.kind == "job")
        for charge in charges
    )


__all__ = [
    "CHARGE_SOURCES_POINT",
    "USED_DAYS_SOURCE",
    "ChargeAnswerV1",
    "ChargeDocuments",
    "ChargeSource",
    "ChargeV1",
    "accounts_of",
    "ask_for_charges",
    "ask_used_days",
    "bind_charge_documents",
    "charge_ports",
    "charge_state",
    "covers_again",
    "credit_unused",
    "lock_account",
    "may_have_been_billed",
    "may_stop",
    "needs_period",
    "total_again",
    "used_days_key",
]
