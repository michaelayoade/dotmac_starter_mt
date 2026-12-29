"""Money through a payment provider, from the ask to the books.

A payment is real by the provider's own answer only, asked of the connection
that started it; live and test must agree; the day is the provider's day of
payment in the company's time. A notice (the provider's
signed call) or a waiting ask makes us ask the provider about our reference;
what it answers is what is confirmed and settled. A browser coming back says
nothing. Anything that does not fit (unknown reference, other currency or
amount, a dispute, a refund we did not order) is kept for a person as a
provider report, never forced on an invoice.

Every connection is the integrator's. Compose ``module_with_providers`` in
place of ``module``, and bind ``settle_ports()`` with ``standard_settle_ports``.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, Final, Protocol
from uuid import UUID, uuid4

from dotmac_billing import (
    BEING_PAID,
    BillingPorts,
    BillingRuleViolation,
    account_is_closed,
    accounts_of_customer,
    accounts_of_same_holder,
    billing_commands,
    customer_has_history,
    get_document_exposure,
    goodwill_of_customer,
    invoices_of_account,
    money_of_customer,
    noted_bank,
    paid_twice_days,
    paid_twice_words,
    received_as,
    still_to_pay,
)
from dotmac_integration import (
    connections_of,
    payment_started,
    read_connections,
)
from dotmac_integration.flows import (
    CALLBACK_POINT,
    FLOW_POINT,
    CallbackSpec,
    FlowSpec,
)
from dotmac_integration.payment_state import FAILED, UNKNOWN, later_state
from dotmac_integration.payments import (
    REFERENCE_STATUS,
    PaymentNotice,
    PaymentRefused,
    ProviderNotAnswering,
    account_mark,
    ask_reference,
    connection_facts,
    connection_on,
    payment_connection,
    payment_connections,
    payment_notice,
    payment_unknown,
    start_payment,
)
from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.app_keys import outside_paused
from dotmac_kernel.audit_record import signed_in_person
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key, lock_together
from dotmac_kernel.config import in_production
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.display import company_zone
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.jobs import JobOutcome, JobSpec, RunFailed, TaskSpec
from dotmac_kernel.lists import ListContext, SaidRefusal, Worked
from dotmac_kernel.models import Tenant
from dotmac_kernel.money import Money, currency
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_payments import (
    GAVE_NOTHING,
    NOT_THERE,
    GetConfirmedCashV1,
    ProviderAsk,
    ProviderSaid,
    accept_slip,
    account_answer,
    account_connections,
    asked_twice,
    asks_to_check,
    close_provider_report,
    end_dispute_reports,
    end_report,
    end_reports_like,
    expire_old_asks,
    get_confirmed_cash_v1,
    held_elsewhere,
    held_from,
    keep_asking,
    keep_confirmation,
    note_asked,
    note_not_there,
    note_provider_state,
    open_asks,
    open_provider_ask,
    open_report,
    payment_said,
    provider_ask,
    provider_reported,
    record_provider_report,
    refund_in_doubt,
    refund_word,
    reported_of,
    slip_waiting,
    submit_slip,
    take_provider_answer,
    take_provider_refund,
    taken_back_in_full,
    waiting_for_account,
    waiting_money,
)
from pydantic import BaseModel
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from dotmac_money_flows.chosen import (
    INVOICE_TARGET,
    account_of_chosen,
    invoice_of,
    is_chosen,
)
from dotmac_money_flows.contracts import (
    DepositApplication,
    SettleConfirmationV1,
    SettlementTargetV1,
    SettlePolicyV1,
    SettlePorts,
)
from dotmac_money_flows.jobs import (
    SettleArgs,
    job_time,
    on_unsettled,
    queue_settle,
    settle_ports,
)
from dotmac_money_flows.manifest import module
from dotmac_money_flows.money_checks import RETRY
from dotmac_money_flows.order_pay import CUSTOMERS_PAY_IN_PORTAL
from dotmac_money_flows.order_port import (
    ORDER_TARGET,
    UNTOLD,
    TellOrderArgs,
    order_owed,
)
from dotmac_money_flows.period_port import NEXT_TARGET, period_owner
from dotmac_money_flows.settle import receive_unused, settle_again
from dotmac_money_flows.waiting import LIST_UNREAD

INTENT_CAPABILITY: Final = "payments.intent.v1"
NOTICE_CAPABILITY: Final = "payments.settlement.observation.v1"
ASK_TASK: Final = "money_flows:provider_payment"
BOOK_TASK: Final = "money_flows:book_report"

#: What an intent's target reference names; invoices and choices in `chosen`.
ACCOUNT_TARGET: Final = "account:"
#: The reports a person may say whose money they are.
UNPLACED: Final = frozenset(
    {"unknown_reference", "currency_without_account", "settle_failed"}
)
#: Where asking the provider again can still end it.
ASKABLE: Final = frozenset(
    # "another_account": once the connection is said to be the account
    {
        "could_not_ask",
        "never_answered",
        "not_confirmed",
        "wrong_mode",
        "another_account",
    }
)
AGAIN_TASK: Final = "money_flows:ask_again"

ASK_AFTER = SettingSpec(
    domain=SettingDomain("money_flows"),
    key="provider_ask_after_minutes",
    value_type=SettingValueType("integer"),
    default=10,
    min_value=1,
    max_value=1440,
    label="Minutes before the provider is asked about a payment it has not told",
)
ASK_FOR = SettingSpec(
    domain=SettingDomain("money_flows"),
    key="provider_ask_for_days",
    value_type=SettingValueType("integer"),
    default=7,
    min_value=1,
    max_value=90,
    label="Days an ask stands; money for an older one is kept unused",
)
NOT_THERE_HOURS = SettingSpec(
    domain=SettingDomain("money_flows"),
    key="provider_not_there_hours",
    value_type=SettingValueType("integer"),
    default=24,
    min_value=1,
    max_value=168,
    label="Hours a provider does not know a payment before it is asked again",
)
UNKNOWN_ASK_DAYS = SettingSpec(
    domain=SettingDomain("money_flows"),
    key="provider_unknown_ask_days",
    value_type=SettingValueType("integer"),
    default=3,
    min_value=0,
    max_value=90,
    label="Days before a customer is told whom to call about an unconfirmed payment",
)
UNKNOWN_CONTACT = SettingSpec(
    domain=SettingDomain("money_flows"),
    key="provider_unknown_contact",
    value_type=SettingValueType("string"),
    default="",
    label="Whom a customer contacts about a payment we could not confirm",
)
DIFFERING_AMOUNT = SettingSpec(
    domain=SettingDomain("money_flows"),
    key="provider_differing_amount",
    value_type=SettingValueType("string"),
    default="keep",
    allowed={"keep", "apply"},
    label="Another amount than asked is kept as unused money (keep) or applied (apply)",
)
CLOSE_WAITING = SettingSpec(
    domain=SettingDomain("money_flows"),
    key="close_waiting_payments",
    value_type=SettingValueType("string"),
    default="warn",
    allowed={"nothing", "warn", "block"},
    label="Payments or slips still waiting of a customer being closed",
    description="nothing, warn, or block: not closed while there is any.",
)


def _level(key: str, default: str, label: str) -> SettingSpec:
    return SettingSpec(
        domain=SettingDomain("money_flows"),
        key=key,
        value_type=SettingValueType("string"),
        default=default,
        allowed={"nothing", "warn", "block"},
        label=label,
        description="nothing, warn, or block: not closed while there is any.",
    )


CLOSE_UNUSED = _level(
    "close_unused_money", "block", "Unused money of a customer being closed"
)
CLOSE_GOODWILL = _level(
    "close_unused_goodwill", "warn", "Unused goodwill of a customer being closed"
)
CLOSE_UNPAID = _level(
    "close_unpaid_invoices", "warn", "Unpaid invoices of a customer being closed"
)
CUSTOMERS_ADD_MONEY = SettingSpec(
    domain=SettingDomain("money_flows"),
    key="customers_add_money",
    value_type=SettingValueType("boolean"),
    default=True,
    label="Customers may add money to their account",
)
ADD_LEAST = SettingSpec(
    domain=SettingDomain("money_flows"),
    key="add_money_least",
    value_type=SettingValueType("integer"),
    default=0,
    min_value=0,
    label="Least a customer may add at once (0: any)",
)
ADD_MOST = SettingSpec(
    domain=SettingDomain("money_flows"),
    key="add_money_most",
    value_type=SettingValueType("integer"),
    default=0,
    min_value=0,
    label="Most a customer may add at once (0: any)",
)
register_specs(
    [
        CUSTOMERS_PAY_IN_PORTAL,
        CUSTOMERS_ADD_MONEY,
        ADD_LEAST,
        ADD_MOST,
        ASK_AFTER,
        ASK_FOR,
        NOT_THERE_HOURS,
        UNKNOWN_ASK_DAYS,
        UNKNOWN_CONTACT,
        DIFFERING_AMOUNT,
        CLOSE_WAITING,
        CLOSE_UNUSED,
        CLOSE_UNPAID,
        CLOSE_GOODWILL,
    ]
)


def _ever_billed(db: Session, tenant_id: UUID, account_id: UUID) -> bool:
    return customer_has_history(
        db, scope=TenantScope(tenant_id), customer_id=account_id
    )


class _Held:
    """For ``customers.still_stands``: the accounts with unused money, or with
    invoices not paid."""

    right = "billing.account.read"
    money = True

    def __init__(
        self, label: str, level: Any, owed: bool, said: str, step: int
    ) -> None:
        self.label, self.level = label, level
        self._owed, self._said = owed, said
        self.step = step

    def ever_in(self, db: Session, tenant_id: UUID, account_id: UUID) -> bool:
        return _ever_billed(db, tenant_id, account_id)

    def open_in(
        self, db: Session, tenant_id: UUID, account_id: UUID
    ) -> list[tuple[str, str, str]]:
        found = []
        for row_id, code, unused, owed in money_of_customer(
            db, scope=TenantScope(tenant_id), customer_id=account_id
        ):
            amount = owed if self._owed else unused
            if amount > 0:
                said = f"{self._said} {amount:,} {code}"
                found.append((said, "billing_account", str(row_id)))
        return found


class _Goodwill:
    """For ``customers.still_stands``: goodwill given and not used yet."""

    label = "Unused goodwill"
    money = True
    step = 70
    right = "billing.account.read"
    level = CLOSE_GOODWILL

    def ever_in(self, db: Session, tenant_id: UUID, account_id: UUID) -> bool:
        return _ever_billed(db, tenant_id, account_id)

    def open_in(
        self, db: Session, tenant_id: UUID, account_id: UUID
    ) -> list[tuple[str, str, str]]:
        return [
            (f"Goodwill {left:,} {code}", "billing_account", str(row_id))
            for row_id, code, left in goodwill_of_customer(
                db, scope=TenantScope(tenant_id), customer_id=account_id
            )
            if left > 0
        ]


_UNUSED = _Held("Unused money of the customer", CLOSE_UNUSED, False, "Unused", 60)
_UNPAID = _Held("Unpaid invoices", CLOSE_UNPAID, True, "Unpaid", 50)


class _Waiting:
    """For ``customers.still_stands``: slips to look at and money on its way."""

    money = True
    label = "Payments or slips still waiting"
    step = 40
    right = "payments.ask.read"
    level = CLOSE_WAITING

    def ever_in(self, db: Session, tenant_id: UUID, account_id: UUID) -> bool:
        # money that came in is history of the account; this is what still waits
        return _ever_billed(db, tenant_id, account_id) or bool(
            self.open_in(db, tenant_id, account_id)
        )

    def open_in(
        self, db: Session, tenant_id: UUID, account_id: UUID
    ) -> list[tuple[str, str, str]]:
        payers = tuple(
            f"{ACCOUNT_TARGET}{row_id}"
            for row_id in accounts_of_customer(
                db, scope=TenantScope(tenant_id), customer_id=account_id
            )
        )
        return [
            (f"Payment {reference}", "payment_ask", str(row_id))
            for row_id, reference in waiting_money(
                db, scope=TenantScope(tenant_id), payer_references=payers
            )
        ]


def _stopped_for_another(error: Exception) -> bool:
    """Ended by the database because two saves waited for each other, or a row
    was held too long."""
    if isinstance(error, ConflictError):
        return error.code == "busy"
    return getattr(getattr(error, "orig", None), "sqlstate", None) == "40P01"


class MoneyRefused(ValueError):
    """``code`` is one the asking side has words for."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class BankLine:
    day: date
    amount: Money
    incoming: bool
    #: Already tied to other money.
    matched: bool
    #: Who paid and why, in the bank's words; the bank's own reference.
    said: str = ""
    reference: str = ""


class BankLines(Protocol):
    """The bank statement's side of a transfer, bound by the application."""

    def line(self, ctx: ListContext, line_id: UUID) -> BankLine | None: ...

    def words(self, ctx: ListContext, line_id: UUID) -> tuple[str, str]:
        """Who paid and why, in the bank's words, and the bank's own reference."""

    def tie(self, ctx: ListContext, line_id: UUID, source_ref: str) -> None:
        """Match the whole line to this money, under the person's banking
        rights. A line that is already matched is refused."""

    def locks(self, ctx: ListContext, line_id: UUID) -> list[tuple[Any, Any, Any]]:
        """What `tie` will lock, for `lock_together`."""


_bank_lines: list[BankLines] = []


def bind_bank_lines(lines: BankLines | None) -> None:
    _bank_lines.clear()
    # at start, not at the first approval: without the words every slip would
    # ask for a reason
    if lines is not None and not callable(getattr(lines, "words", None)):
        raise TypeError("a bank binding answers words(ctx, line_id)")
    if lines is not None:
        _bank_lines.append(lines)


def _test_money_allowed() -> bool:
    """Only where the whole app resolved at start that it is no production app."""
    return not in_production()


def _may(ctx: ListContext, code: str) -> None:
    db = ctx.db
    person: Any = signed_in_person(db)
    tenant = db.get(Tenant, ctx.tenant_id)
    if (
        person is None
        or tenant is None
        or str(person.id) != ctx.actor_id
        or not authorize_party(db, tenant=tenant, party=person, code=code)
    ):
        raise MoneyRefused("not_allowed")


def _exposure(db: Session, tenant_id: UUID, invoice_id: UUID) -> Any:
    try:
        found = get_document_exposure(
            db, scope=TenantScope(tenant_id), document_id=invoice_id
        )
    except BillingRuleViolation as error:
        raise MoneyRefused("no_invoice") from error
    # less what a credit note still has to take off: that is asked of nobody
    owing = still_to_pay(db, scope=TenantScope(tenant_id), document_id=invoice_id)
    if not owing.is_positive:
        raise MoneyRefused("nothing_open")
    return replace(found, collectible_receivable=owing)


def _say(
    db: Session,
    tenant_id: UUID,
    *,
    key: str,
    kind: str,
    provider: str,
    reference: str,
    amount: Decimal,
    code: str,
    account: UUID | None = None,
    other: str | None = None,
    connection_id: UUID | None = None,
    outcome_id: UUID | None = None,
    provider_ref: str | None = None,
) -> None:
    record_provider_report(
        db,
        scope=TenantScope(tenant_id),
        said=ProviderSaid(
            key,
            kind,
            provider,
            reference,
            amount,
            code,
            account,
            other,
            connection_id,
            outcome_id,
            provider_ref,
        ),
    )


def _reported(db: Session, tenant_id: UUID, key: str) -> str | None:
    return provider_reported(db, scope=TenantScope(tenant_id), said_key=key)


# --------------------------------------------------------------------------
# What a person asks for, on Payments' own records
# --------------------------------------------------------------------------
def merchant_account(
    db: Session, tenant_id: UUID, connection_id: UUID, *, keep: bool = True
) -> str:
    """Whether this connection, with the keys it has now, is the provider's
    merchant account: "same", "another" or "" (not answered). The question is
    kept the first time it is seen, unless ``keep=False``."""
    provider, _ = connection_facts(db, tenant_id=tenant_id, connection_id=connection_id)
    mark = account_mark(db, tenant_id=tenant_id, connection_id=connection_id)
    if not provider or mark is None:
        return ""
    theirs: dict[UUID, bool] = {}
    name = ""
    for each, its, takes, said in payment_connections(db, tenant_id=tenant_id):
        if its == provider:
            theirs[each] = takes
            if each == connection_id:
                name = said
    chosen = payment_connection(
        db, tenant_id=tenant_id, capability_id=INTENT_CAPABILITY
    )
    if chosen is not None and chosen.provider == provider:
        first = chosen.connection_id == connection_id  # payments go through it now
    else:
        # none chosen: the one that takes payments, or else the only one there is
        takers = [each for each, takes in theirs.items() if takes] or list(theirs)
        first = takers == [connection_id]
    return account_answer(
        db,
        scope=TenantScope(tenant_id),
        provider=provider,
        connection_id=connection_id,
        mark=mark,
        first=first,
        name=name,
        keep=keep,
    )


def _note_accounts(db: Session, tenant_id: UUID) -> None:
    """Every connection's question stands where a person sees it, also before
    any money comes through it."""
    found = payment_connections(db, tenant_id=tenant_id)
    for connection_id, *_ in sorted(found, key=lambda each: not each[2]):
        merchant_account(db, tenant_id, connection_id)


_ACCOUNT_REFUSED: Final = {"": "which_account", "another": "other_account"}


def _accounts_with(
    db: Session, tenant_id: UUID, provider: str, connection_id: UUID | None
) -> set[UUID]:
    """The connections of the one merchant account, this one among them; empty
    where this one is not said to be it."""
    if (
        connection_id is None
        or merchant_account(db, tenant_id, connection_id) != "same"
    ):
        return set()
    return {
        connection_id,
        *account_connections(db, TenantScope(tenant_id), provider),
    }


def _own_ask(db: Session, tenant_id: UUID, ask: Any, connection_id: UUID) -> bool:
    """Our ask, through its connection with the keys it was asked with."""
    return (
        ask is not None
        and ask.connection_id == connection_id
        and (
            ask.account_mark is None
            or ask.account_mark
            == account_mark(db, tenant_id=tenant_id, connection_id=connection_id)
        )
    )


def _may_book(db: Session, tenant_id: UUID, ask: Any, connection_id: UUID) -> bool:
    """A connection said to be the merchant account; while that is not answered,
    only a payment on our own ask through it (nothing stops meanwhile)."""
    answer = merchant_account(db, tenant_id, connection_id)
    return answer == "same" or (
        answer == "" and _own_ask(db, tenant_id, ask, connection_id)
    )


def usable_connection(db: Session, tenant_id: UUID, *, keep: bool = True) -> Any:
    """The connection a payment would be started on now, or the refusal.
    ``keep=False``: by reading only (`merchant_account`)."""
    connection = payment_connection(
        db, tenant_id=tenant_id, capability_id=INTENT_CAPABILITY
    )
    if connection is None:
        raise MoneyRefused("no_provider")
    if not connection.can_ask:
        raise MoneyRefused("cannot_be_asked")
    if connection.live is None or not (connection.live or _test_money_allowed()):
        raise MoneyRefused("test_money")
    answer = merchant_account(db, tenant_id, connection.connection_id, keep=keep)
    if answer != "same":
        raise MoneyRefused(_ACCOUNT_REFUSED[answer])
    return connection


def start_ask(
    db: Session,
    tenant_id: UUID,
    reference: str,
    amount: Money,
    payer_contact: str,
    return_url: str = "",
) -> UUID:
    """The delivery that asks the provider; the same reference gives the same."""
    try:
        return start_payment(
            db,
            tenant_id=tenant_id,
            capability_id=INTENT_CAPABILITY,
            reference=reference,
            amount=amount.amount,
            currency=amount.currency.code,
            minor_units=amount.currency.minor_units,
            payer_contact=payer_contact,
            return_url=return_url,
        )
    except PaymentRefused as error:
        raise MoneyRefused("no_provider") from error


def in_doubt(db: Session, tenant_id: UUID, reference: str) -> bool:
    """The ask was sent and not answered."""
    return payment_unknown(db, tenant_id=tenant_id, reference=reference)


def open_ask(
    db: Session,
    tenant_id: UUID,
    invoice_id: UUID,
    payer_contact: str,
    *,
    payer_mark: str | None = None,
    another_payer: bool = False,
    return_url: str = "",
) -> tuple[str, UUID]:
    """Ask a payer for what is owed on one invoice: (reference, delivery)."""
    exposure = _exposure(db, tenant_id, invoice_id)
    return open_ask_for(
        db,
        tenant_id,
        account_id=exposure.billing_account_id,
        target=f"{INVOICE_TARGET}{invoice_id}",
        amount=exposure.collectible_receivable,
        pays_document=True,
        payer_contact=payer_contact,
        payer_mark=payer_mark,
        another_payer=another_payer,
        return_url=return_url,
    )


def _paying_online(db: Session, tenant_id: UUID, invoice_id: UUID) -> bool:
    """An online ask for it that is open and that the provider hasn't said
    failed."""
    return any(
        ask.provider_state not in GAVE_NOTHING
        for ask in open_asks(
            db,
            scope=TenantScope(tenant_id),
            target_reference=f"{INVOICE_TARGET}{invoice_id}",
        )
    )


BEING_PAID[:] = [_paying_online]


def open_ask_for(
    db: Session,
    tenant_id: UUID,
    *,
    account_id: UUID,
    target: str,
    amount: Money,
    pays_document: bool,
    payer_contact: str,
    payer_mark: str | None = None,
    another_payer: bool = False,
    return_url: str = "",
    documents: Sequence[UUID] = (),
    since: datetime | None = None,
    seen: Collection[str] | None = None,
) -> tuple[str, UUID]:
    """The one way a payer is asked. The caller says what the money is for and
    has worked the amount out. ``documents``: the invoices of a choice; an
    invoice target names its own. None of them is asked for again while it is
    in doubt or under way under another target, nor where one was opened at or
    after ``since``."""
    alone = invoice_of(target)
    documents = documents or (() if alone is None else (alone,))
    connection = usable_connection(db, tenant_id)
    reference = uuid4().hex
    open_provider_ask(
        db,
        scope=TenantScope(tenant_id),
        reference=reference,
        payer_reference=f"{ACCOUNT_TARGET}{account_id}",
        target_reference=target,
        pays_document=pays_document,
        provider=connection.provider,
        channel="ONLINE",
        amount=amount,
        connection_id=connection.connection_id,
        live=connection.live,
        account_mark=connection.mark,
        payer_mark=payer_mark,
        another_payer=another_payer,
        doubtful=lambda earlier: in_doubt(db, tenant_id, earlier),
        documents=documents,
        also=tuple(f"{INVOICE_TARGET}{each}" for each in documents),
        since=since,
        seen=seen,
    )
    return reference, start_ask(
        db, tenant_id, reference, amount, payer_contact, return_url
    )


class Ledger:
    """This side's answers to the actions on Payments' records. The action has
    asked its own right; what reaches billing or banking asks theirs."""

    def ask(
        self, ctx: ListContext, invoice_id: UUID, payer_contact: str
    ) -> tuple[str, UUID]:
        """Ask a payer for what is owed on one invoice: (reference, delivery)."""
        return open_ask(ctx.db, ctx.tenant_id, invoice_id, payer_contact)

    def checkout_url(self, db: Session, tenant_id: UUID, delivery_id: UUID) -> str:
        try:
            said = payment_started(db, tenant_id=tenant_id, delivery_id=delivery_id)
        except LookupError:
            return ""
        if said["state"] == UNKNOWN:
            raise MoneyRefused("checking")
        return said["checkout_url"]

    def place(
        self,
        ctx: ListContext,
        report_id: UUID,
        billing_account_id: UUID,
        why: str,
        another: bool = False,
    ) -> None:
        """ "This is customer X": the provider is asked again, then the money is
        kept unused on the account and the report closed, once."""
        _may(ctx, "billing.payment.receive")
        report = open_report(
            ctx.db, scope=TenantScope(ctx.tenant_id), report_id=report_id
        )
        if report.kind not in UNPLACED:
            raise MoneyRefused("not_placeable")
        came = report.connection_id
        if came is not None and report.kind != "settle_failed":
            ask = provider_ask(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                reference=report.external_reference,
            )
            if not _may_book(ctx.db, ctx.tenant_id, ask, came):
                answer = merchant_account(ctx.db, ctx.tenant_id, came)
                raise MoneyRefused(_ACCOUNT_REFUSED.get(answer, "which_account"))
        # the same amount already on the account is said before it goes there
        if not another and paid_twice_words(
            ctx.db,
            ctx.tenant_id,
            billing_account_id,
            Money.of(report.amount, currency(report.currency_code)),
            report.seen_at,
            f"payments:{report.provider_type}",
        ):
            raise MoneyRefused("same_amount")
        if report.kind == "settle_failed":
            _place_confirmed(ctx, report, billing_account_id, why)
            return
        from dotmac_durable_timers import enqueue_task

        enqueue_task(
            ctx.db,
            tenant_id=ctx.tenant_id,
            task=BOOK_TASK,
            args=PlaceArgs(
                report_id=report_id,
                billing_account_id=billing_account_id,
                actor=str(ctx.actor_id),
                why=why,
            ),
            dedupe_key=f"money_flows.place:{report_id}:{ctx.key}",
        )

    def not_taken(self, ctx: ListContext, report_id: UUID, why: str) -> None:
        """A person's evidence that the provider never took this ask. It is
        asked once now and the usual days on, so money that does come is
        booked."""
        _may(ctx, "billing.payment.receive")
        scope = TenantScope(ctx.tenant_id)
        report = open_report(ctx.db, scope=scope, report_id=report_id)
        if report.kind != "not_known":
            raise MoneyRefused("not_placeable")
        close_provider_report(
            ctx.db,
            scope=scope,
            report_id=report_id,
            actor=str(ctx.actor_id),
            note=why,
            outcome="not_paid",
        )
        reference = report.external_reference
        ask = provider_ask(ctx.db, scope=scope, reference=reference)
        if ask is not None and ask.provider_state in ("paid", "under_way"):
            raise MoneyRefused("not_placeable")
        note_provider_state(ctx.db, scope=scope, reference=reference, state=FAILED)
        keep_asking(ctx.db, scope=scope, reference=reference)
        from dotmac_durable_timers import enqueue_task

        enqueue_task(
            ctx.db,
            tenant_id=ctx.tenant_id,
            task=ASK_TASK,
            args=AskArgs(reference=reference),
            dedupe_key=f"money_flows.not_taken:{report_id}",
        )

    def try_again(self, ctx: ListContext, report_id: UUID, why: str) -> None:
        """Settle what was refused; the report ends once the money is on the
        account."""
        _may(ctx, RETRY)
        scope = TenantScope(ctx.tenant_id)
        report = open_report(ctx.db, scope=scope, report_id=report_id)
        if report.kind != "settle_failed" or not report.other_reference:
            raise MoneyRefused("not_placeable")
        outcome = settle_again(
            ctx.db,
            scope=scope,
            command=SettleConfirmationV1(
                UUID(report.other_reference), report.external_reference
            ),
            ports=settle_ports(),
            actor_ref=str(ctx.actor_id),
        )
        # "unapplied": the invoice is paid or gone, the money is on the account
        if outcome.state.value not in ("settled", "unapplied"):
            raise MoneyRefused("still_refused")
        close_provider_report(
            ctx.db,
            scope=scope,
            report_id=report_id,
            actor=str(ctx.actor_id),
            note=why,
            outcome="done",
            billing_account_id=outcome.billing_account_id,
        )

    def same_payment(
        self, ctx: ListContext, report_id: UUID, reference: str, why: str
    ) -> None:
        """ "This is the payment already in": only one that is on an account,
        with this much money."""
        scope = TenantScope(ctx.tenant_id)
        report = open_report(ctx.db, scope=scope, report_id=report_id)
        if not received_as(
            ctx.db,
            tenant_id=ctx.tenant_id,
            source_key=reference,
            amount=Money.of(report.amount, currency(report.currency_code)),
        ):
            raise MoneyRefused("no_such_payment")
        close_provider_report(
            ctx.db,
            scope=scope,
            report_id=report_id,
            actor=str(ctx.actor_id),
            note=why,
            outcome="same_payment",
            other_reference=reference,
        )

    def record_payout(
        self, ctx: ListContext, payout: Any, bank_account_id: UUID | None
    ) -> UUID:
        from dotmac_money_flows.payouts import record_payout

        return record_payout(ctx, payout, bank_account_id=bank_account_id)

    def book_payout(
        self, ctx: ListContext, payout_id: UUID, bank_account_id: UUID | None
    ) -> None:
        from dotmac_money_flows.payouts import book_payout

        book_payout(ctx, payout_id, bank_account_id=bank_account_id)

    def withdraw_payout(self, ctx: ListContext, payout_id: UUID, why: str) -> None:
        from dotmac_money_flows.payouts import withdraw_payout

        withdraw_payout(ctx, payout_id, why)

    def ask_again(self, ctx: ListContext, report_id: UUID, why: str) -> None:
        """Ask the same connection once more."""
        report = open_report(
            ctx.db, scope=TenantScope(ctx.tenant_id), report_id=report_id
        )
        if report.kind not in ASKABLE:
            raise MoneyRefused("not_placeable")
        if report.kind == "another_account" and report.connection_id is not None:
            answer = merchant_account(ctx.db, ctx.tenant_id, report.connection_id)
            if answer != "same":
                raise MoneyRefused(_ACCOUNT_REFUSED[answer])
        from dotmac_durable_timers import enqueue_task

        enqueue_task(
            ctx.db,
            tenant_id=ctx.tenant_id,
            task=AGAIN_TASK,
            args=AgainArgs(report_id=report_id, actor=str(ctx.actor_id), why=why),
            dedupe_key=f"money_flows.again:{report_id}:{ctx.key}",
        )

    def submit_slip(
        self,
        ctx: ListContext,
        invoice_id: UUID,
        amount: Decimal,
        bank_reference: str,
        document: str,
    ) -> UUID:
        """A transfer someone says they made for one invoice. Books nothing."""
        return transfer_for_invoice(
            ctx.db, ctx.tenant_id, invoice_id, amount, bank_reference, document
        )

    def slip_line(
        self,
        ctx: ListContext,
        line_id: UUID,
        *,
        bank_reference: str,
        names: Sequence[str],
        slip_amount: Money,
    ) -> Worked:
        """The bank line beside the slip, always shown before approving."""
        if not _bank_lines:
            raise MoneyRefused("no_bank")
        bank = _bank_lines[0]
        line = bank.line(ctx, line_id)
        # refused here as at the press, so nothing unusable is shown
        if line is None or not _fits_slip(line, slip_amount):
            raise MoneyRefused("line_does_not_fit")
        said, reference = bank.words(ctx, line_id)
        line = replace(line, said=said, reference=reference)
        theirs = _theirs_on_line(line, bank_reference, names)
        amount = line.amount
        return Worked(
            columns=("", ""),
            rows=(
                (_LINE_SAYS.default, said or _NOTHING_SAID.default),
                (_LINE_REF.default, reference or _NONE.default),
                (_LINE_DAY.default, line.day.isoformat()),
                (_LINE_AMOUNT.default, f"{amount.currency.code} {amount.amount:,}"),
                (
                    _THEIR_AMOUNT.default,
                    f"{slip_amount.currency.code} {slip_amount.amount:,}",
                ),
                (_CUSTOMER_SAID.default, ", ".join(names) or _NOT_NAMED.default),
                (_THEIR_REF.default, bank_reference or _NONE.default),
                (
                    _NAMES_THEM.default,
                    _YES.default if theirs else _GIVE_REASON.default,
                ),
            ),
        )

    def approve_slip(
        self,
        ctx: ListContext,
        proof_id: UUID,
        line_id: UUID,
        **said: Any,
    ) -> None:
        """The settle run takes the same customer's rows the other way round, so
        the database may stop one of the two: the run is tried again by its
        task, this press once more here, from the start."""
        for last in (False, True):
            try:
                with ctx.db.begin_nested():
                    self._approve_slip(ctx, proof_id, line_id, **said)
                return
            except (ConflictError, OperationalError) as error:
                if not _stopped_for_another(error):
                    raise
                if last:
                    raise ConflictError(
                        "Someone else is changing this. Try again.", code="busy"
                    ) from error

    def _approve_slip(
        self,
        ctx: ListContext,
        proof_id: UUID,
        line_id: UUID,
        *,
        why: str = "",
        bank_reference: str = "",
        names: Sequence[str] = (),
    ) -> None:
        """Against the bank line, never the slip alone. The line is tied to the
        money in the same save, so the same money counts once. The money is in
        the bank, so it goes on the account at once; where a provider payment
        may already be this money, a finding says so."""
        if not _bank_lines:
            raise MoneyRefused("no_bank")
        bank = _bank_lines[0]
        scope = TenantScope(ctx.tenant_id)
        slip = slip_waiting(ctx.db, scope=scope, proof_id=proof_id)
        line = bank.line(ctx, line_id)
        if slip is None or line is None:
            raise MoneyRefused("line_does_not_fit")
        said_by_bank, its_reference = bank.words(ctx, line_id)
        line = replace(line, said=said_by_bank, reference=its_reference)
        amount, reference, _ = slip
        if not _fits_slip(line, amount):
            raise MoneyRefused("line_does_not_fit")
        # a made-up proof must not take another customer's money
        if not why.strip() and not _theirs_on_line(line, bank_reference, names):
            raise SaidRefusal(
                f"The bank line says: {line.said or 'nothing'}. The customer is "
                f"{', '.join(names) or 'not named'} and gave the reference "
                f"{bank_reference or 'none'}. Say why this line is their money."
            )
        # banking's rows for the tie and billing's account for the money, all
        # before the first command of this save
        said = provider_ask(ctx.db, scope=scope, reference=reference)
        known = None if said is None else _account_of(ctx.db, ctx.tenant_id, said)
        calls = list(bank.locks(ctx, line_id))
        if known is not None:
            receive = billing_commands(BillingPorts())["billing.payment.receive"]
            money_of = SimpleNamespace(billing_account_id=known)
            calls.append((receive, money_of, Key("form", "locks")))
        lock_together(ctx, calls)
        # asked by the page: nothing is booked unless this is what was shown
        confirm_worked()
        taken = accept_slip(
            ctx.db,
            scope=scope,
            proof_id=proof_id,
            reviewer=str(ctx.actor_id),
            received_at=datetime.combine(
                line.day, time(12), tzinfo=company_zone(ctx.db, ctx.tenant_id)
            ),
            same_payment=_same_payment(ctx.db, ctx.tenant_id),
        )
        bank.tie(ctx, line_id, f"payments.transfer:{proof_id}")
        assert taken.confirmation_id is not None
        ask = provider_ask(ctx.db, scope=scope, reference=reference)
        account = None if ask is None else _account_of(ctx.db, ctx.tenant_id, ask)
        cash = get_confirmed_cash_v1(
            ctx.db, scope=scope, query=GetConfirmedCashV1(taken.confirmation_id)
        )
        provider, slip_reference = cash.provider_type, cash.external_reference

        def say(kind: str, **more: Any) -> None:
            _say(
                ctx.db,
                ctx.tenant_id,
                key=f"{kind}:{proof_id}",
                kind=kind,
                provider="BANK",
                reference=reference,
                amount=amount.amount,
                code=amount.currency.code,
                **more,
            )

        if account is not None:
            other = taken.other_reference or paid_twice_words(
                ctx.db,
                ctx.tenant_id,
                account,
                amount,
                cash.observed_at,
                f"payments:{provider}",
            )
            if other:
                say("booked_twice", account=account, other=other[:160])
        if taken.verdict != "kept":
            queue_settle(
                ctx.db,
                tenant_id=ctx.tenant_id,
                confirmation_id=taken.confirmation_id,
                intent_reference=reference,
            )
            return
        if account is None:
            say("settle_failed", other=str(taken.confirmation_id))
            return
        receive_unused(
            ctx.db,
            scope=scope,
            billing_account_id=account,
            provider=provider,
            reference=slip_reference,
            amount=cash.confirmed,
            at=cash.observed_at,
            evidence="uploaded_proof",
            bank=noted_bank(ctx.db, ctx.tenant_id, f"payments.transfer:{proof_id}"),
        )


def _fits_slip(line: BankLine, amount: Money) -> bool:
    """Money in, not yet matched, of exactly the slip's amount."""
    return line.incoming and not line.matched and line.amount == amount


def _plain_text(value: str) -> str:
    return "".join(char for char in value.lower() if char.isalnum())


def _line_word(code: str, english: str) -> LocalizedText:
    return LocalizedText(f"money_flows.slip_line.{code}", english)


_LINE_SAYS: Final = _line_word("says", "The bank line says")
_LINE_REF: Final = _line_word("reference", "Its reference")
_LINE_DAY: Final = _line_word("day", "Day")
_LINE_AMOUNT: Final = _line_word("amount", "Amount")
_THEIR_AMOUNT: Final = _line_word("their_amount", "Amount they said")
_CUSTOMER_SAID: Final = _line_word("customer", "The customer")
_THEIR_REF: Final = _line_word("their_reference", "Reference they gave")
_NAMES_THEM: Final = _line_word("names_them", "The line names them")
_NOTHING_SAID: Final = _line_word("nothing", "nothing")
_NONE: Final = _line_word("none", "none")
_NOT_NAMED: Final = _line_word("not_named", "not named")
_YES: Final = _line_word("yes", "yes")
_GIVE_REASON: Final = _line_word("give_reason", "no: give a reason")


def _words(value: str) -> list[str]:
    return re.findall(r"[^\W_]+", value.lower())


def _says(line: Sequence[str], name: str) -> bool:
    """The whole name as whole words, and enough of it to be no accident: five
    characters with a digit (a number), six without. Else a person chooses."""
    words = _words(name)
    letters = "".join(words)
    enough = 5 if any(char.isdigit() for char in letters) else 6
    if len(letters) < enough:
        return False
    return any(
        line[at : at + len(words)] == words for at in range(len(line) - len(words) + 1)
    )


def _theirs_on_line(line: BankLine, reference: str, names: Sequence[str]) -> bool:
    """The line names this customer, or its bank reference is the one they gave."""
    said = _words(line.said)
    if any(_says(said, name) for name in names):
        return True
    given = _plain_text(reference)
    return len(given) >= 6 and given == _plain_text(line.reference)


def transfer_for_invoice(
    db: Session,
    tenant_id: UUID,
    invoice_id: UUID,
    amount: Decimal,
    bank_reference: str,
    document: str,
    sent_on: date | None = None,
    sent_from: str = "",
) -> UUID:
    """A transfer someone says they made for one invoice. Books nothing until it
    is accepted against the bank line."""
    scope = TenantScope(tenant_id)
    exposure = _exposure(db, tenant_id, invoice_id)
    said = Money.of(amount, exposure.collectible_receivable.currency)
    if said.amount != amount or not said.is_positive:
        raise MoneyRefused("amount")
    intent_id = open_provider_ask(
        db,
        scope=scope,
        reference=f"slip-{uuid4().hex}",
        payer_reference=f"{ACCOUNT_TARGET}{exposure.billing_account_id}",
        target_reference=f"{INVOICE_TARGET}{invoice_id}",
        pays_document=True,
        provider="BANK",
        channel="TRANSFER",
        amount=said,
    )
    return submit_slip(
        db,
        scope=scope,
        intent_id=intent_id,
        amount=said,
        bank_reference=bank_reference,
        document=document,
        sent_on=sent_on,
        sent_from=sent_from,
    )


def transfer_to_account(
    db: Session,
    tenant_id: UUID,
    account_id: UUID,
    amount: Money,
    bank_reference: str,
    document: str,
    target: str = "",
    documents: Sequence[UUID] = (),
    sent_on: date | None = None,
    sent_from: str = "",
) -> UUID:
    """A transfer a customer says they made to their own account, or for chosen
    invoices of it (``target``). Books nothing until it is accepted against the
    bank line."""
    scope = TenantScope(tenant_id)
    intent_id = open_provider_ask(
        db,
        scope=scope,
        reference=f"slip-{uuid4().hex}",
        payer_reference=f"{ACCOUNT_TARGET}{account_id}",
        target_reference=target or f"{ACCOUNT_TARGET}{account_id}",
        pays_document=False,
        provider="BANK",
        channel="TRANSFER",
        amount=amount,
        documents=documents,
        also=tuple(f"{INVOICE_TARGET}{each}" for each in documents),
    )
    return submit_slip(
        db,
        scope=scope,
        intent_id=intent_id,
        amount=amount,
        bank_reference=bank_reference,
        document=document,
        sent_on=sent_on,
        sent_from=sent_from,
    )


# --------------------------------------------------------------------------
# Settling what an intent named
# --------------------------------------------------------------------------
class _Targets:
    def resolve(
        self,
        db: Session,
        *,
        scope: TenantScope,
        target_reference: str | None,
        purpose: str,
    ) -> SettlementTargetV1 | None:
        if is_chosen(target_reference):
            account = account_of_chosen(str(target_reference))
            return None if account is None else SettlementTargetV1(account)
        kind, _, value = (target_reference or "").partition(":")
        try:
            named = UUID(value)
        except ValueError:
            return None
        if f"{kind}:" == ACCOUNT_TARGET:
            return SettlementTargetV1(named)
        if f"{kind}:" == NEXT_TARGET:
            owner = period_owner()
            account = owner and owner.account(db, scope.tenant_id, named)
            return None if account is None else SettlementTargetV1(account)
        if f"{kind}:" == ORDER_TARGET:
            owed = order_owed(db, scope.tenant_id, named)
            if owed is None:
                return None
            return SettlementTargetV1(owed.billing_account_id)
        if f"{kind}:" != INVOICE_TARGET:
            return None
        try:
            exposure = get_document_exposure(db, scope=scope, document_id=named)
        except BillingRuleViolation:
            return None
        return SettlementTargetV1(exposure.billing_account_id, named)


class _Policy:
    def read(self, db: Session, *, scope: TenantScope) -> SettlePolicyV1:
        differing = str(resolve(db, DIFFERING_AMOUNT, tenant_id=scope.tenant_id))
        return SettlePolicyV1(
            version=f"provider-1-{differing}",
            deposit_application=DepositApplication.OLDEST_DUE_FIRST,
            differing_amount_pays=differing == "apply",
        )


def standard_settle_ports() -> SettlePorts:
    return SettlePorts(targets=_Targets(), policy=_Policy())


# --------------------------------------------------------------------------
# What the provider says
# --------------------------------------------------------------------------
class AskArgs(BaseModel):
    reference: str
    #: What a notice said, to keep if the provider's answer does not bear it out.
    said_amount: Decimal | None = None
    said_currency: str = ""
    said_provider: str = ""
    #: The connection the notice came in by.
    connection_id: UUID | None = None


class AgainArgs(BaseModel):
    report_id: UUID
    actor: str
    why: str


class PlaceArgs(BaseModel):
    report_id: UUID
    billing_account_id: UUID
    actor: str
    why: str


def _pays_open_invoices(
    db: Session, tenant_id: UUID, account_id: UUID, settlement_id: UUID
) -> None:
    """Money a person gave to a customer pays open invoices as money recorded by
    hand does, by the same switch and rules (D-627). Not where the same amount
    already stands on the account."""
    from dotmac_money_flows.jobs import BALANCE_AFTER

    BALANCE_AFTER.money_due(db, tenant_id, "received", account_id, settlement_id)


def _place_confirmed(
    ctx: ListContext, report: Any, billing_account_id: UUID, why: str
) -> None:
    """A confirmed payment that could not be settled: onto the account a person
    names, unused, from our own confirmation."""
    scope = TenantScope(ctx.tenant_id)
    cash = get_confirmed_cash_v1(
        ctx.db,
        scope=scope,
        query=GetConfirmedCashV1(UUID(str(report.other_reference))),
    )
    doubtful = paid_twice_words(
        ctx.db,
        ctx.tenant_id,
        billing_account_id,
        cash.confirmed,
        cash.observed_at,
        f"payments:{cash.provider_type}",
    )
    settlement_id = receive_unused(
        ctx.db,
        scope=scope,
        billing_account_id=billing_account_id,
        another_payment=why,
        provider=cash.provider_type,
        reference=cash.external_reference,
        amount=cash.confirmed,
        at=cash.observed_at,
        evidence=(
            "uploaded_proof"
            if cash.source.value == "TRANSFER_PROOF"
            else "provider_settled"
        ),
    )
    if not doubtful:
        _pays_open_invoices(ctx.db, ctx.tenant_id, billing_account_id, settlement_id)
    close_provider_report(
        ctx.db,
        scope=scope,
        report_id=report.id,
        actor=str(ctx.actor_id),
        note=why,
        outcome="booked_to_customer",
        billing_account_id=billing_account_id,
    )


def _same_payment(db: Session, tenant_id: UUID) -> timedelta:
    """One setting for "paid twice?", billing's."""
    return timedelta(days=paid_twice_days(db, tenant_id))


def _account_of(db: Session, tenant_id: UUID, ask: ProviderAsk) -> UUID | None:
    target = _Targets().resolve(
        db,
        scope=TenantScope(tenant_id),
        target_reference=ask.target_reference,
        purpose=ask.purpose,
    )
    return None if target is None else target.billing_account_id


def _aware(moment: datetime, like: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=like.tzinfo)


def take_payment(sessions: Any, tenant_id: UUID, args: AskArgs) -> str:
    """Ask about one reference and book the answer once.

    Money the provider confirms on a reference we know is the customer's: it is
    booked also when it comes late or in another currency, then reported. One
    exception: what may already prove this payment is reported, not booked."""
    scope = TenantScope(tenant_id)
    reference = args.reference
    claimed = args.said_amount

    with sessions.transaction() as db:
        ask = provider_ask(db, scope=scope, reference=reference)
        if ask is None:
            if claimed is not None:
                came = args.connection_id
                key = f"unknown_reference:{reference}"
                if came and merchant_account(db, tenant_id, came) != "same":
                    key += f":{came}"  # another account's REF is other money
                elif came and any(
                    # kept while this connection, or another of the account,
                    # was not answered: the same money
                    _reported(db, tenant_id, f"{key}:{one}") is not None
                    for one in _accounts_with(db, tenant_id, args.said_provider, came)
                ):
                    return "unknown_reference"
                _say(
                    db,
                    tenant_id,
                    key=key,
                    kind="unknown_reference",
                    provider=args.said_provider,
                    reference=reference,
                    amount=claimed,
                    code=args.said_currency,
                    connection_id=args.connection_id,
                )
            return "unknown_reference"
    if ask.connection_id is None:
        with sessions.transaction() as db:
            held = held_from(
                db, scope=scope, provider=ask.provider, reference=reference
            )
        if held:  # a person placed it: kept without a connection
            return _keep_claim(sessions, tenant_id, args, ask, "already")
        raise ProviderNotAnswering("no connection is known for this reference")
    own = ask.connection_id
    with sessions.transaction() as db:
        order = _who_to_ask(db, tenant_id, ask.provider, own, args.connection_id)
    via, answer = _ask_in_turn(sessions, tenant_id, reference, order, own)
    booked = _book_answer(sessions, tenant_id, args, ask, answer, via)
    outcome = _keep_claim(sessions, tenant_id, args, ask, booked)
    # answered "paid" for money kept before: the doubt is over there too
    if (
        ask.provider_state == UNKNOWN
        and booked == "already"
        and answer is not None
        and answer.paid
        and answer.reference == reference
    ):
        with sessions.transaction() as db:
            _end_doubt(db, tenant_id, reference, answer, booked)
    if (
        outcome in ("paid", "unused", "already")
        and answer is not None
        and answer.paid
        and answer.reference == reference
    ):
        with sessions.transaction() as db:
            _end_waiting(db, tenant_id, ask, via, answer, outcome)
    return outcome


def _end_waiting(
    db: Session,
    tenant_id: UUID,
    ask: ProviderAsk,
    via: UUID,
    answer: Any,
    outcome: str,
) -> None:
    """The money is on the account through a connection of the merchant
    account: what waited for that connection, or for a switched-off one of the
    same account, has its answer."""
    if merchant_account(db, tenant_id, via) != "same":
        return
    scope = TenantScope(tenant_id)
    ended = "same_payment" if outcome == "already" else "booked_to_customer"
    account = None
    if outcome != "already" and answer.currency == ask.requested.currency.code:
        account = _account_of(db, tenant_id, ask)
    for one in (
        via,
        *(
            each
            for each in account_connections(db, scope, ask.provider) - {via}
            if not connection_on(db, tenant_id=tenant_id, connection_id=each)
        ),
    ):
        end_report(
            db,
            scope=scope,
            said_key=f"another_account:{one}:{ask.reference}",
            outcome=ended,
            billing_account_id=account,
            amount=answer.amount,
        )


def _say_waits(
    db: Session,
    tenant_id: UUID,
    *,
    ask: Any,
    connection_id: UUID,
    amount: Decimal,
    code: str,
) -> None:
    """Money through a connection that isn't said to be the merchant account:
    kept for a person, never booked."""
    _say(
        db,
        tenant_id,
        key=f"another_account:{connection_id}:{ask.reference}",
        kind="another_account",
        provider=ask.provider,
        reference=ask.reference,
        amount=amount,
        code=code,
        connection_id=connection_id,
    )


def _keep_claim(
    sessions: Any, tenant_id: UUID, args: AskArgs, ask: ProviderAsk, outcome: str
) -> str:
    """What another connection than the ask's told of, where the ask's own did
    not book it just now: a second payment is never passed over."""
    came, claimed = args.connection_id, args.said_amount
    if (
        came is None
        or claimed is None
        or came == ask.connection_id
        or outcome not in ("already", "not_paid", "not_ours")
    ):
        return outcome
    with sessions.transaction() as db:
        if merchant_account(db, tenant_id, came) == "same":
            return outcome
        _say_waits(
            db,
            tenant_id,
            ask=ask,
            connection_id=came,
            amount=claimed,
            code=args.said_currency,
        )
    return "waits_account"


def _who_to_ask(
    db: Session, tenant_id: UUID, provider: str, own: UUID, told_by: UUID | None
) -> list[UUID]:
    """The connections to ask about one reference, in turn: the one that told
    of it where it is the merchant account, the ask's own, then every other of
    the account that is switched on (an old key still knows what it took)."""

    def ours(connection_id: UUID) -> bool:
        theirs, _ = connection_facts(
            db, tenant_id=tenant_id, connection_id=connection_id
        )
        return (
            theirs == provider
            and merchant_account(db, tenant_id, connection_id) == "same"
        )

    first = [told_by] if told_by not in (None, own) and ours(told_by) else []
    others = sorted(
        account_connections(db, TenantScope(tenant_id), provider) - {own}, key=str
    )
    return list(
        dict.fromkeys(
            [
                *first,
                own,
                *(
                    each
                    for each in others
                    if connection_on(db, tenant_id=tenant_id, connection_id=each)
                    and ours(each)
                ),
            ]
        )
    )


def _ask_in_turn(
    sessions: Any, tenant_id: UUID, reference: str, order: list[UUID], own: UUID
) -> tuple[UUID, Any]:
    """The first that says it is paid; else what the ask's own connection said.
    Where that one could not be asked and no other says paid, it isn't known."""
    said: Any = None
    unasked: ProviderNotAnswering | None = None
    for each in order:
        try:
            answer = ask_reference(sessions, tenant_id, reference, connection_id=each)
        except ProviderNotAnswering as error:
            if each == own:
                unasked = error
            continue
        if answer is not None and answer.paid and answer.reference == reference:
            return each, answer
        if each == own:
            said = answer
    if unasked is not None:
        raise unasked
    return own, said


def _payment_id(answer: Any) -> str:
    """The provider's own id of the payment; a connector that repeats our
    reference in its place says none."""
    said = answer.provider_reference
    return "" if said == answer.reference else said[:160]


def _note_unknown(db: Session, tenant_id: UUID, reference: str) -> None:
    """The start was sent and not answered: kept on the ask, so it stays asked
    about, and listed at once for a person who knows it was not taken."""
    scope = TenantScope(tenant_id)
    ask = provider_ask(db, scope=scope, reference=reference)
    if ask is None:
        return
    if ask.provider_state != UNKNOWN:
        if ask.provider_state or not payment_unknown(
            db, tenant_id=tenant_id, reference=reference
        ):
            return
        note_provider_state(db, scope=scope, reference=reference, state=UNKNOWN)
    _say(
        db,
        tenant_id,
        key=f"not_known:{reference}",
        kind="not_known",
        provider=ask.provider,
        reference=reference,
        amount=ask.requested.amount,
        code=ask.requested.currency.code,
    )


def _book_answer(
    sessions: Any,
    tenant_id: UUID,
    args: AskArgs,
    ask: ProviderAsk,
    answer: Any,
    via: UUID,
) -> str:
    """The second save of ``take_payment``. Where the start was in doubt, a
    paid answer kept here ends the doubt in this same save: a run cut after it
    would else leave money that is booked "not known" (D-2137)."""
    with sessions.transaction() as db:
        outcome = _book_in(db, tenant_id, args, ask, answer, via)
        if ask.provider_state == UNKNOWN and outcome not in (
            "waits_account",
            "not_paid",
            "not_ours",
            "already",  # booked before: ``take_payment`` ends it
        ):
            _end_doubt(db, tenant_id, args.reference, answer, outcome)
    return outcome


def _end_doubt(
    db: Session, tenant_id: UUID, reference: str, answer: Any, outcome: str
) -> None:
    note_provider_state(
        db,
        scope=TenantScope(tenant_id),
        reference=reference,
        # test money is no money: the ask took nothing
        state=FAILED if outcome == "wrong_mode" and answer.live is False else "paid",
    )


def _book_in(
    db: Session,
    tenant_id: UUID,
    args: AskArgs,
    ask: ProviderAsk,
    answer: Any,
    via: UUID,
) -> str:
    scope = TenantScope(tenant_id)
    reference = args.reference
    claimed = args.said_amount

    def unconfirmed(db: Session) -> None:
        came = args.connection_id
        if (
            came is not None
            and came != ask.connection_id
            and merchant_account(db, tenant_id, came) != "same"
        ):
            return  # ``_keep_claim`` keeps that one, once
        if claimed is not None:
            _say(
                db,
                tenant_id,
                key=f"not_confirmed:{reference}",
                kind="not_confirmed",
                provider=ask.provider,
                reference=reference,
                amount=claimed,
                code=args.said_currency,
            )

    note_asked(db, scope=scope, reference=reference, answered=True)
    # only where the start was in doubt: elsewhere an unfinished page reads
    # "failed" at a provider while it can still be paid. "Not there" says
    # nothing once the connection speaks for another account: it stays in
    # doubt, on a person's list.
    apart = timedelta(hours=int(resolve(db, NOT_THERE_HOURS, tenant_id=tenant_id)))

    def said_not(*, there: bool) -> bool:
        return note_not_there(
            db, scope=scope, reference=reference, apart=apart, there=there
        )

    if ask.provider_state == UNKNOWN:
        # a person or another run may have said something since it was asked:
        # the ask and the key's mark are read again under the ask's lock
        ask = provider_ask(db, scope=scope, reference=reference, lock=True) or ask
    if (
        ask.provider_state == UNKNOWN
        and (
            answer is not None
            or (
                ask.account_mark is not None
                and ask.account_mark
                == account_mark(
                    db, tenant_id=tenant_id, connection_id=ask.connection_id
                )
            )
        )
        and (
            said_not(there=False)
            if answer is None
            else said_not(there=True)
            or (answer.reference == reference and answer.state == FAILED)
        )
    ):
        note_provider_state(
            db,
            scope=scope,
            reference=reference,
            state=NOT_THERE if answer is None else FAILED,
        )
    # "not there" from a replaced key or account proves nothing: the payment
    # goes on a person's list, by name, and stays as it is
    if (
        answer is None
        and ask.provider_state not in ("paid", "under_way", *GAVE_NOTHING)
        and ask.account_mark is not None
        and ask.account_mark
        != account_mark(db, tenant_id=tenant_id, connection_id=ask.connection_id)
    ):
        _say(
            db,
            tenant_id,
            key=f"not_known:{reference}",
            kind="not_known",
            provider=ask.provider,
            reference=reference,
            amount=ask.requested.amount,
            code=ask.requested.currency.code,
        )
    if answer is None or not answer.paid:
        unconfirmed(db)
        return "not_paid"
    if answer.reference != reference:
        unconfirmed(db)
        return "not_ours"
    _, mode = connection_facts(db, tenant_id=tenant_id, connection_id=via)
    if not (answer.live is not None and answer.live == ask.live == mode) or not (
        answer.live or _test_money_allowed()
    ):
        # test money is no money; anything else here may be
        kind = "test_money" if answer.live is False else "wrong_mode"
        _say(
            db,
            tenant_id,
            key=f"{kind}:{reference}",
            kind=kind,
            provider=ask.provider,
            reference=reference,
            amount=answer.amount,
            code=answer.currency,
        )
        return "wrong_mode"
    if answer.paid_at is None:
        # the day of the money is the provider's, never ours
        raise ProviderNotAnswering("no day of payment")
    pid = _payment_id(answer)
    kept = payment_said(
        db,
        scope=scope,
        provider=ask.provider,
        reference=reference,
        payment_id=pid,
    )
    if kept == "same":
        return "already"
    if kept == "another":
        # a second payment under one reference: a person looks
        _say(
            db,
            tenant_id,
            key=f"another_account:{reference}:{pid}",
            kind="another_account",
            provider=ask.provider,
            reference=reference,
            amount=answer.amount,
            code=answer.currency,
            connection_id=via,
        )
        return "another_payment"
    # looked at again in the save that books: an answer may have come
    if not _may_book(db, tenant_id, ask, via):
        _say_waits(
            db,
            tenant_id,
            ask=ask,
            connection_id=via,
            amount=answer.amount,
            code=answer.currency,
        )
        return "waits_account"
    at = answer.paid_at.astimezone(company_zone(db, tenant_id))
    account = _account_of(db, tenant_id, ask)

    def say(kind: str, **more: Any) -> None:
        _say(
            db,
            tenant_id,
            key=f"{kind}:{reference}",
            kind=kind,
            provider=ask.provider,
            reference=reference,
            amount=answer.amount,
            code=answer.currency,
            **more,
        )

    def look(account_id: UUID, money: Money, other: str = "") -> None:
        """It is booked; where it looks like a second time, a person is told."""
        other = other or paid_twice_words(
            db,
            tenant_id,
            account_id,
            money,
            at,
            f"payments:{ask.provider}",
        )
        if other:
            say("booked_twice", account=account_id, other=other[:160])

    def keep_unused(account_id: UUID, money: Money, other: str = "") -> None:
        look(account_id, money, other)
        receive_unused(
            db,
            scope=scope,
            billing_account_id=account_id,
            provider=ask.provider,
            reference=reference,
            amount=money,
            at=at,
        )

    if answer.currency != ask.requested.currency.code:
        if _reported(db, tenant_id, f"other_currency:{reference}") is not None:
            return "already"
        theirs: list[UUID] = []
        if account is not None:
            theirs = [
                found
                for found, code in accounts_of_same_holder(
                    db, scope=scope, billing_account_id=account
                )
                if code == answer.currency
            ]
        if len(theirs) > 1:
            theirs = [
                one for one in theirs if not account_is_closed(db, tenant_id, one)
            ]
        # several: which one is meant is a person's decision
        other = theirs[0] if len(theirs) == 1 else None
        if other is None:
            say("currency_without_account")
            return "for_finance"
        money = Money.of(answer.amount, currency(answer.currency))
        keep_confirmation(
            db,
            scope=scope,
            reference=reference,
            payer_reference=f"{ACCOUNT_TARGET}{other}",
            provider=ask.provider,
            amount=money,
            paid_at=at,
            connection_id=via,
            live=answer.live,
            payment_id=pid,
        )
        keep_unused(other, money)
        say("other_currency", account=other)
        return "unused"

    taken = take_provider_answer(
        db,
        scope=scope,
        reference=reference,
        amount=answer.amount,
        currency_code=answer.currency,
        paid_at=at,
        stands=timedelta(days=int(resolve(db, ASK_FOR, tenant_id=tenant_id))),
        same_payment=_same_payment(db, tenant_id),
        payment_id=pid,
    )
    if taken.verdict == "already":
        return "already"
    if taken.verdict == "twice":
        # this ask is confirmed by other money already: this is money too
        if account is None:
            say("currency_without_account")
            return "for_finance"
        money = Money.of(answer.amount, ask.requested.currency)
        keep_confirmation(
            db,
            scope=scope,
            reference=reference,
            payer_reference=ask.payer_reference,
            provider=ask.provider,
            amount=money,
            paid_at=at,
            connection_id=via,
            live=answer.live,
            payment_id=pid,
        )
        keep_unused(account, money, taken.other_reference)
        return "unused"
    assert taken.confirmation_id is not None
    # given up as never received, and paid after all: a person is told of
    # the other payment; nothing is paid back by itself
    second = asked_twice(db, scope=scope, reference=reference)
    if second and account is not None:
        say("booked_twice", account=account, other=second[:160])
    if taken.verdict == "late":
        if account is None:
            say("currency_without_account")
            return "for_finance"
        keep_unused(
            account,
            Money.of(answer.amount, ask.requested.currency),
            taken.other_reference,
        )
        say("late_payment", account=account)
        return "unused"
    if answer.amount != ask.requested.amount:
        say("amount_differs", account=account)
    if account is not None:
        look(
            account,
            Money.of(answer.amount, ask.requested.currency),
            taken.other_reference,
        )
    queue_settle(
        db,
        tenant_id=tenant_id,
        confirmation_id=taken.confirmation_id,
        intent_reference=reference,
    )
    return "paid"


def provider_payment(sessions: Any, args: AskArgs, context: Any) -> dict[str, object]:
    return {"outcome": take_payment(sessions, context.tenant_id, args)}


def ask_failed(db: Session, args: RunFailed, context: Any) -> None:
    """A signed notice came and the provider could not be asked: say so."""
    given = AskArgs.model_validate(args.args)
    if given.said_amount is None:
        return
    _say(
        db,
        context.tenant_id,
        key=f"could_not_ask:{given.reference}",
        kind="could_not_ask",
        provider=given.said_provider,
        reference=given.reference,
        amount=given.said_amount,
        code=given.said_currency,
        connection_id=given.connection_id,
    )


def book_report(sessions: Any, args: PlaceArgs, context: Any) -> dict[str, object]:
    """Book a report's money on the account a person named."""
    tenant_id = context.tenant_id
    scope = TenantScope(tenant_id)
    with sessions.transaction() as db:
        report = open_report(db, scope=scope, report_id=args.report_id)
        reference, provider = report.external_reference, report.provider_type
        code = report.currency_code
        ask = provider_ask(db, scope=scope, reference=reference)
        # a reference we never asked is asked where the report came from,
        # never at whatever is chosen now
        connection_id = report.connection_id if ask is None else ask.connection_id
        came = report.connection_id
        if connection_id is None or not all(
            _may_book(db, tenant_id, ask, each)
            for each in {connection_id, came or connection_id}
        ):
            return {"outcome": "not_confirmed"}  # the report stays open
        asked_provider, _ = connection_facts(
            db, tenant_id=tenant_id, connection_id=connection_id
        )
        if asked_provider != provider:
            return {"outcome": "not_confirmed"}  # the report stays open
        order = _who_to_ask(db, tenant_id, provider, connection_id, came)
    connection_id, answer = _ask_in_turn(
        sessions, tenant_id, reference, order, connection_id
    )
    with sessions.transaction() as db:
        _, mode = connection_facts(db, tenant_id=tenant_id, connection_id=connection_id)
    if (
        answer is None
        or not answer.paid
        or answer.reference != reference
        or answer.currency != code
        or answer.paid_at is None
        or answer.live is None
        or answer.live != mode
        or (ask is not None and answer.live != ask.live)
        or not (answer.live or _test_money_allowed())
    ):
        return {"outcome": "not_confirmed"}
    at = answer.paid_at
    money = Money.of(answer.amount, currency(code))
    with sessions.transaction() as db:
        open_report(db, scope=scope, report_id=args.report_id)
        pid = _payment_id(answer)
        if not _may_book(db, tenant_id, ask, connection_id) or (
            payment_said(
                db,
                scope=scope,
                provider=provider,
                reference=reference,
                payment_id=pid,
            )
            == "another"
        ):
            return {"outcome": "not_confirmed"}
        at = at.astimezone(company_zone(db, tenant_id))
        keep_confirmation(
            db,
            scope=scope,
            reference=reference,
            payer_reference=f"{ACCOUNT_TARGET}{args.billing_account_id}",
            provider=provider,
            amount=money,
            paid_at=at,
            connection_id=connection_id,
            live=answer.live,
            payment_id=pid,
        )
        doubtful = paid_twice_words(
            db,
            tenant_id,
            args.billing_account_id,
            money,
            at,
            f"payments:{provider}",
        )
        settlement_id = receive_unused(
            db,
            scope=scope,
            billing_account_id=args.billing_account_id,
            provider=provider,
            reference=reference,
            amount=money,
            at=at,
        )
        if not doubtful:
            _pays_open_invoices(db, tenant_id, args.billing_account_id, settlement_id)
        close_provider_report(
            db,
            scope=scope,
            report_id=args.report_id,
            actor=args.actor,
            note=args.why,
            outcome="booked_to_customer",
            billing_account_id=args.billing_account_id,
        )
    return {"outcome": "booked"}


def ask_again(sessions: Any, args: AgainArgs, context: Any) -> dict[str, object]:
    """Ask once more about a report's reference; end the report when the answer
    puts the money on an account, or says none was paid."""
    tenant_id = context.tenant_id
    scope = TenantScope(tenant_id)
    with sessions.transaction() as db:
        report = open_report(db, scope=scope, report_id=args.report_id)
        reference = report.external_reference
        # the provider's answer itself ends this kind, so it may be ended already
        own_key = f"not_known:{reference}" if report.kind == "not_known" else ""
        # money that waited for the connection's answer
        waited = report.kind == "another_account"
        came = report.connection_id if waited else None
    outcome = take_payment(
        sessions, tenant_id, AskArgs(reference=reference, connection_id=came)
    )
    with sessions.transaction() as db:
        end: dict[str, Any] = {}
        ask = provider_ask(db, scope=scope, reference=reference)
        account = None if ask is None else _account_of(db, tenant_id, ask)
        # "not paid yet" says nothing where the outcome itself is not known
        doubtful = ask is not None and ask.provider_state == UNKNOWN
        if waited:
            pass  # ``take_payment`` ends it, where it is this money
        elif outcome in ("paid", "unused", "already") and account is not None:
            end = {"outcome": "booked_to_customer", "billing_account_id": account}
        elif outcome == "not_paid" and not doubtful:
            end = {"outcome": "not_paid"}
        elif outcome in ("for_a_person", "for_finance"):
            # another report now holds it
            end = {"outcome": "reported_again", "other_reference": reference}
        if end and (
            not own_key or provider_reported(db, scope=scope, said_key=own_key) == ""
        ):
            close_provider_report(
                db,
                scope=scope,
                report_id=args.report_id,
                actor=args.actor,
                note=args.why,
                **end,
            )
    return {"outcome": outcome}


def _say_unsettled(
    db: Session, tenant_id: UUID, args: SettleArgs, why: str, account: UUID | None
) -> None:
    ask = provider_ask(
        db, scope=TenantScope(tenant_id), reference=args.intent_reference
    )
    if ask is None:
        return  # the money check lists it
    cash = get_confirmed_cash_v1(
        db,
        scope=TenantScope(tenant_id),
        query=GetConfirmedCashV1(args.confirmation_id),
    )
    kind = "not_applied" if account is not None else "settle_failed"
    _say(
        db,
        tenant_id,
        key=f"{kind}:{args.confirmation_id}",
        kind=kind,
        provider=ask.provider,
        reference=args.intent_reference,
        amount=cash.confirmed.amount,
        code=cash.confirmed.currency.code,
        account=account,
        other=str(args.confirmation_id),
    )


on_unsettled(_say_unsettled)


def _say_untold(db: Session, tenant_id: UUID, args: TellOrderArgs) -> None:
    if args.confirmation_id is None or args.intent_reference is None:
        # a taking back, or money taken by hand: no settling to try again
        booking = args.booking_id or args.what
        _say(
            db,
            tenant_id,
            key=f"order_not_told:{args.order_id}:{args.settlement_id}:{booking}",
            kind="order_not_told",
            provider="ORDER",
            reference=f"{ORDER_TARGET}{args.order_id}",
            amount=Decimal(args.amount),
            code=args.currency_code,
        )
        return
    given = SettleArgs(
        confirmation_id=args.confirmation_id,
        intent_reference=args.intent_reference,
    )
    _say_unsettled(db, tenant_id, given, "order_not_told", None)


UNTOLD[:] = [_say_untold]


def _list_unread(db: Session, tenant_id: UUID, since: datetime) -> bool:
    """A provider connection whose list wasn't read to the end since then."""
    on = connections_of(db, tenant_id, LISTED.code)
    read = read_connections(db, tenant_id, LISTED.code, since, to_the_end=True)
    return bool(on - read)


LIST_UNREAD[:] = [_list_unread]


def _take_refund(
    db: Session,
    tenant_id: UUID,
    notice: PaymentNotice,
    payload: Mapping[str, Any],
    provider: str,
    connection_id: UUID | None = None,
) -> None:
    failed = notice.kind == "refund_failed"
    if not failed and not notice.settled:
        return  # not yet paid back; the provider says again when it is
    theirs = payload.get("provider_refund_reference")
    stored = str(theirs or notice.key)[:160]
    scope = TenantScope(tenant_id)
    of_word = {
        "reference": notice.reference,
        "provider": provider,
        "connection_id": connection_id,
    }
    theirs_too = _accounts_with(db, tenant_id, provider, connection_id)
    account = bool(theirs_too)
    ordered: bool | None = False
    doubt: str | None = None
    if account:
        ordered = take_provider_refund(
            db,
            scope=scope,
            failed=failed,
            amount=notice.amount,
            currency_code=notice.currency,
            outcome_reference=stored,
            refund_reference=payload.get("refund_reference"),
            paired=bool(theirs),
            **of_word,
        )
        if ordered is None:
            return  # an old word said again; the newer one stands
        doubt = refund_in_doubt(
            db,
            scope=scope,
            currency_code=notice.currency,
            outcome_reference=stored,
            paired=bool(theirs),
            **of_word,
        )
    # "processed" and "failed" of one refund prove nothing by their order of
    # arrival: a person checks, and nothing reads as refunded (D-1451). "failed"
    # after "processed" of the same one says that already.
    check = doubt == "alike" or (doubt == "same" and not failed)
    ordered = ordered and not check
    kind = "refund_to_check" if check else notice.kind
    words = ("refund", "refund_failed", "refund_to_check")
    reference = notice.reference or notice.key
    name = stored
    if not account:
        # not the account: its own names, so it hides nothing of ours
        name = f"{connection_id}:{stored}"
    elif theirs:
        kept = [
            f"{one}:{stored}"
            for one in theirs_too
            if any(
                _reported(db, tenant_id, f"{each}:{one}:{stored}") is not None
                for each in words
            )
        ]
        if kept:
            name = kept[0]
        elif any(
            _reported(db, tenant_id, f"{each}:{stored}") is not None
            and not reported_of(
                db,
                scope=scope,
                said_key=f"{each}:{stored}",
                connection_id=connection_id,
                reference=reference,
            )
            for each in words
        ):
            # another payment's report holds the bare id
            name = f"{connection_id}:{stored}"
    key = f"{kind}:{name}"
    # the list's open report of this payment, also one kept under an old key
    listed = (
        tuple(_listed_refund_key(notice.reference, one) for one in (*theirs_too, None))
        if account
        else (_listed_refund_key(notice.reference, connection_id),)
    )
    if check and failed:
        # which "processed" it answers isn't said: none of that amount stands
        end_reports_like(
            db,
            scope=scope,
            reference=notice.reference,
            kind="refund",
            amount=notice.amount,
            outcome="reported_again",
            # the list's speaks of the payment, not of one refund: it stays
            but=listed,
            provider=provider,
            connection_id=connection_id,
            currency=notice.currency,
        )
    if _reported(db, tenant_id, key) is None:
        # never two open reports about one refund that say the opposite
        end_report(
            db,
            scope=scope,
            said_key=f"{'refund' if failed else 'refund_failed'}:{name}",
            outcome="reported_again",
        )
    if not failed and not check:
        # one refund, one open report: the list's gives way to the call, where
        # it speaks of the same amount; a part leaves it open
        for each in listed:
            end_report(
                db,
                scope=scope,
                said_key=each,
                outcome="done" if ordered else "reported_again",
                amount=notice.amount,
            )
    if ordered:
        return
    # not the refund ordered here, done as ordered: a person looks, and is told
    # when the money is on an account
    ask = provider_ask(db, scope=scope, reference=notice.reference)
    # another merchant account's payment names no account here
    on_account = account and ask is not None and ask.status.upper() == "CONFIRMED"
    word = (
        refund_word(
            db,
            scope=scope,
            currency_code=notice.currency,
            outcome_reference=stored,
            paired=bool(theirs),
            failed=failed,
            **of_word,
        )
        if account
        else None
    )
    _say(
        db,
        tenant_id,
        key=key,
        kind=kind,
        provider=provider,
        reference=notice.reference or notice.key,
        amount=notice.amount,
        code=notice.currency,
        account=_account_of(db, tenant_id, ask) if on_account and ask else None,
        connection_id=connection_id,
        outcome_id=None if word is None else word.outcome_id,
        provider_ref=None if word is None else word.provider_ref,
    )


def _note_state(db: Session, record: Any, notice: PaymentNotice) -> None:
    """Where the payment stands by the provider's word: what holds reminders."""
    scope = TenantScope(record.tenant_id)
    ask = provider_ask(db, scope=scope, reference=notice.reference)
    if ask is None or (
        ask.connection_id not in (None, record.installation_id)
        # another connection of the one merchant account says it as well
        and merchant_account(db, record.tenant_id, record.installation_id) != "same"
    ):
        return
    note_provider_state(
        db,
        scope=scope,
        reference=notice.reference,
        state=later_state(ask.provider_state, notice.state),
    )


def apply_notice(db: Any, record: Any) -> None:
    """The provider's signed call, in the save that marks it done."""
    notice = payment_notice(record)
    if notice is None:
        return
    if notice.state and notice.reference:
        _note_state(db, record, notice)
    if notice.kind in ("payment_failed", "payment_pending"):
        return  # the ask stays open; a later word or attempt may pay it
    provider, _ = connection_facts(
        db, tenant_id=record.tenant_id, connection_id=record.installation_id
    )
    if notice.kind in ("refund", "refund_failed"):
        _take_refund(
            db,
            record.tenant_id,
            notice,
            record.payload,
            provider,
            record.installation_id,
        )
    elif notice.kind in ("dispute", "dispute_ended") or not notice.reference:
        kind = notice.kind if notice.kind.startswith("dispute") else "no_reference"
        said = record.payload.get("provider_dispute_reference")
        theirs = _accounts_with(db, record.tenant_id, provider, record.installation_id)
        whose = provider if theirs else record.installation_id
        dispute = f"dispute:{whose}:{said}" if said else None
        _say(
            db,
            record.tenant_id,
            key=notice.key,
            kind=kind,
            provider=provider,
            reference=notice.reference or notice.key,
            amount=notice.amount,
            code=notice.currency,
            other=str(record.payload.get("provider_status", "")) or None,
            connection_id=record.installation_id,
            provider_ref=dispute,
        )
        if kind == "dispute_ended" and dispute:
            # the ended one says it all: the opened one of this id waits no more
            end_dispute_reports(
                db,
                scope=TenantScope(record.tenant_id),
                provider_ref=dispute,
                also=[f"dispute:{one}:{said}" for one in theirs],
                outcome="reported_again",
            )
    elif notice.settled:
        from dotmac_durable_timers import enqueue_task

        enqueue_task(
            db,
            tenant_id=record.tenant_id,
            task=ASK_TASK,
            args=AskArgs(
                reference=notice.reference,
                said_amount=notice.amount,
                said_currency=notice.currency,
                said_provider=provider,
                connection_id=record.installation_id,
            ),
            dedupe_key=f"money_flows.ask:{notice.key}",
        )


def _listed_refund_key(reference: str, connection_id: UUID | None) -> str:
    """The list's report of a payment: the one account's by the reference
    alone, another connection's under its own name."""
    if connection_id is None:
        return f"refund:listed:{reference}"
    return f"refund:listed:{connection_id}:{reference}"


def apply_listed(db: Any, record: Any) -> None:
    """A line of the provider's own list only ever leads to the question we ask
    by reference: nothing is booked or refused from the list itself. An
    unfinished or abandoned line does nothing: it can still be paid."""
    notice = payment_notice(record)
    if notice is None or notice.kind != "payment" or not notice.reference:
        return
    tenant_id = record.tenant_id
    scope = TenantScope(tenant_id)
    provider, live = connection_facts(
        db, tenant_id=tenant_id, connection_id=record.installation_id
    )
    # test money, or a connection that doesn't say: nothing
    if live is None or not (live or _test_money_allowed()):
        return
    status = str(record.payload.get("provider_status", "")).casefold()
    if status == "reversed":
        _listed_reversed(db, tenant_id, notice, provider, record.installation_id)
    elif notice.settled and (
        not held_from(db, scope=scope, provider=provider, reference=notice.reference)
        or held_elsewhere(
            db,
            scope=scope,
            provider=provider,
            reference=notice.reference,
            connection_id=record.installation_id,
        )
    ):
        apply_notice(db, record)


def _listed_reversed(
    db: Session,
    tenant_id: UUID,
    notice: PaymentNotice,
    provider: str,
    connection_id: UUID,
) -> None:
    """Money the provider's list says it took back: a person books it. Told
    also before the payment is known here, so it is never passed without a
    trace; only what is recorded as taken back in full needs nobody."""
    scope = TenantScope(tenant_id)
    reference = notice.reference
    theirs = _accounts_with(db, tenant_id, provider, connection_id)
    if theirs and taken_back_in_full(
        db, scope=scope, provider=provider, reference=reference
    ):
        return
    keys = [_listed_refund_key(reference, one) for one in (*theirs, None)]
    if not theirs:
        keys = [_listed_refund_key(reference, connection_id)]
    # told once, under whichever name it was kept
    if any(_reported(db, tenant_id, each) is not None for each in keys):
        return
    ask = provider_ask(db, scope=scope, reference=reference) if theirs else None
    _say(
        db,
        tenant_id,
        key=_listed_refund_key(reference, None if theirs else connection_id),
        kind="refund",
        provider=provider,
        reference=reference,
        amount=notice.amount,
        code=notice.currency,
        # an account is named only where the money is here
        account=_account_of(db, tenant_id, ask)
        if ask is not None
        and held_from(db, scope=scope, provider=provider, reference=reference)
        else None,
        connection_id=connection_id,
    )


def _never_answered(
    db: Session, tenant_id: UUID, reference: str, now: datetime, why: str = ""
) -> None:
    """On the last day it is asked about: say if the latest try failed, and why."""
    ask = provider_ask(db, scope=TenantScope(tenant_id), reference=reference)
    if ask is None:
        return
    stands = timedelta(days=int(resolve(db, ASK_FOR, tenant_id=tenant_id)))
    if now - _aware(ask.opened_at, now) < stands - timedelta(days=1):
        return
    _say(
        db,
        tenant_id,
        key=f"never_answered:{reference}",
        kind="never_answered",
        provider=ask.provider,
        reference=reference,
        amount=ask.requested.amount,
        code=ask.requested.currency.code,
        other=why or None,
    )


#: Of the money that waited for an answer, how much one run takes.
WAITING_A_RUN: Final = 200


def _take_waiting(
    sessions: Any, tenant_id: UUID, counted: dict[str, int], codes: set[str]
) -> None:
    """What waited for a connection that is said to be the account by now."""
    with sessions.transaction() as db:
        said: dict[UUID, bool] = {
            each: merchant_account(db, tenant_id, each) == "same"
            for each, *_ in payment_connections(db, tenant_id=tenant_id)
        }
        waiting = [
            (reference, connection_id)
            for reference, connection_id in waiting_for_account(
                db, scope=TenantScope(tenant_id)
            )
            if said.get(connection_id)
        ]
    for reference, connection_id in waiting[:WAITING_A_RUN]:
        try:
            outcome = take_payment(
                sessions,
                tenant_id,
                AskArgs(reference=reference, connection_id=connection_id),
            )
        except Exception as error:  # still listed; the next run asks again
            counted["failed"] += 1
            codes.add(type(error).__name__)
        else:
            counted["asked"] += 1
            counted["booked"] += outcome in ("paid", "unused")


def ask_unreported(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """Ask about payments the provider never told us of."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise RuntimeError("this run is started by the job runner only")
    tenant = TenantScope(tenant_id)
    now = job_time(context)
    with sessions.transaction() as db:
        if outside_paused(db):  # nothing asked, noted or expired (D-1558)
            return JobOutcome(detail="outside_paused", counters={})
    with sessions.transaction() as db:
        _note_accounts(db, tenant_id)
    counted = {"asked": 0, "booked": 0, "failed": 0}
    codes: set[str] = set()
    _take_waiting(sessions, tenant_id, counted, codes)
    with sessions.transaction() as db:
        references = asks_to_check(
            db,
            scope=tenant,
            opened_before=now
            - timedelta(minutes=int(resolve(db, ASK_AFTER, tenant_id=tenant_id))),
            opened_after=now
            - timedelta(days=int(resolve(db, ASK_FOR, tenant_id=tenant_id))),
        )
    for reference in references:
        with sessions.transaction() as db:
            _note_unknown(db, tenant_id, reference)
        try:
            outcome = take_payment(sessions, tenant_id, AskArgs(reference=reference))
        except Exception as error:  # listed; the next run asks again
            counted["failed"] += 1
            codes.add(type(error).__name__)
            with sessions.transaction() as db:
                note_asked(db, scope=tenant, reference=reference, answered=False)
                _never_answered(db, tenant_id, reference, now, type(error).__name__)
        else:
            counted["asked"] += 1
            counted["booked"] += outcome in ("paid", "unused")
    # what is no longer asked about has ended
    with sessions.transaction() as db:
        stands = timedelta(days=int(resolve(db, ASK_FOR, tenant_id=tenant_id)))
        counted["ended"] = expire_old_asks(
            db, scope=tenant, opened_before=now - stands, now=now
        )
    return JobOutcome(detail=" ".join(sorted(codes)) or None, counters=counted)


INCOMING = CallbackSpec(
    code="money_flows_provider_payments",
    # from whichever provider is connected
    connector_key="",
    capability_id=NOTICE_CAPABILITY,
    apply=apply_notice,
    while_paused=True,
)

#: Money the provider took that nobody here started, and calls that never came.
LISTED: Final = FlowSpec(
    code="provider_payments",
    label=LocalizedText("money_flows.flow.listed", "Payments the provider lists"),
    connector_key="",
    capability_id=NOTICE_CAPABILITY,
    resource="transactions",
    source_application="",
    apply=apply_listed,
    record_kinds=(),
    # only a connection that can be asked about a reference itself
    needs=(REFERENCE_STATUS,),
    first_interval=3600,
)

_SETTINGS: Final = "money_flows.settings.manage"


def _word(code: str, english: str) -> LocalizedText:
    return LocalizedText(f"money_flows.settings.{code}", english)


_SHOWN_SETTINGS = (
    ("provider_ask_after_minutes", "number"),
    ("provider_ask_for_days", "number"),
    ("provider_not_there_hours", "number"),
    ("provider_unknown_ask_days", "number"),
    ("provider_unknown_contact", "text"),
    ("provider_differing_amount", "choice"),
    ("close_waiting_payments", "choice"),
    ("close_unused_money", "choice"),
    ("close_unpaid_invoices", "choice"),
    ("close_unused_goodwill", "choice"),
    ("customers_pay_in_portal", "switch"),
    ("customers_add_money", "switch"),
    ("add_money_least", "number"),
    ("add_money_most", "number"),
)


class _PaymentsStarted:
    """A payment a customer started for the account or one of its invoices and
    the provider hasn't answered: its money would still land on the account."""

    def holds(
        self, db: Session, tenant_id: UUID, billing_account_id: UUID
    ) -> tuple[str, ...]:
        return ()  # nothing here keeps an account from being closed

    def tied(
        self, db: Session, tenant_id: UUID, billing_account_id: UUID
    ) -> tuple[str, ...]:
        invoices = invoices_of_account(db, tenant_id, billing_account_id)
        scope = TenantScope(tenant_id)
        asked = [(f"{ACCOUNT_TARGET}{billing_account_id}", None)]
        asked += [(f"{INVOICE_TARGET}{each}", each) for each in invoices]
        for target, invoice in asked:
            if open_asks(db, scope=scope, target_reference=target, document_id=invoice):
                return ("a payment was started and is not answered yet",)
        return ()


#: The acts each of these settings checks (`SettingsField.checks`); ``()``: a
#: working choice. A key not named here has not been judged, and is reported.
_SETTING_CHECKS: dict[str, tuple[tuple[str, ...], ...]] = {
    "provider_ask_after_minutes": (),
    "provider_ask_for_days": (),
    "provider_not_there_hours": (),
    "provider_unknown_ask_days": (),
    "provider_unknown_contact": (),
    "provider_differing_amount": (),
    "close_waiting_payments": (("customers.manage",),),
    "close_unused_money": (("customers.manage",),),
    "close_unpaid_invoices": (("customers.manage",),),
    "close_unused_goodwill": (("customers.manage",),),
    "customers_pay_in_portal": (),
    "customers_add_money": (),
    "add_money_least": (),
    "add_money_most": (),
}

module_with_providers = replace(
    module,
    dependencies=tuple(
        dict.fromkeys((*module.dependencies, "integration", "durable_timers"))
    ),
    works_with=(*module.works_with, "customers"),
    permissions=(
        *module.permissions,
        PermissionSpec(
            _SETTINGS,
            "Change how payments are asked and arranged.",
            held_by_nobody=True,
        ),
    ),
    # what this page shows needs no reason for having none
    settings_exempt=tuple(
        entry
        for entry in module.settings_exempt
        if entry.key not in {key for key, _ in _SHOWN_SETTINGS}
    ),
    settings_pages=(
        *module.settings_pages,
        SettingsPageSpec(
            code="money_flows.payments",
            title=_word("title", "Payments"),
            group="billing",
            fields=tuple(
                SettingsField(
                    "money_flows",
                    key,
                    widget,
                    section="money",
                    checks=_SETTING_CHECKS.get(key),
                )
                for key, widget in _SHOWN_SETTINGS
            ),
            sections=(SettingsSection("money", _word("section", "Payments")),),
            read=_SETTINGS,
            manage=_SETTINGS,
        ),
    ),
    contributions=(
        *module.contributions,
        Contribution(CALLBACK_POINT, INCOMING),
        Contribution(FLOW_POINT, LISTED),
        Contribution(
            "billing.account_holds",
            Partner("money_flows_payments", _PaymentsStarted()),
        ),
        *(
            Contribution("customers.still_stands", Partner(code, target))
            for code, target in (
                ("money_flows.unused_money", _UNUSED),
                ("money_flows.unused_goodwill", _Goodwill()),
                ("money_flows.unpaid_invoices", _UNPAID),
                ("money_flows.waiting", _Waiting()),
            )
        ),
        Contribution("payments.money", Partner("money_flows", Ledger())),
    ),
    jobs=(
        *module.jobs,
        JobSpec(
            code="ask_unreported_payments",
            pausable=False,  # moves money: its time is fixed until it names hours
            handler="dotmac_money_flows.provider_money:ask_unreported",
            plane=ModulePlane.TENANT,
            interval_seconds=900,
            mode="own_session",
            hard_limit_seconds=900,
            permissions=("billing.payment.receive",),
            description="Ask the provider about payments it has not told us of.",
        ),
    ),
    tasks=(
        *module.tasks,
        TaskSpec(
            code="provider_payment",
            reaches_outside=True,
            handler="dotmac_money_flows.provider_money:provider_payment",
            args_model=AskArgs,
            mode="own_session",
            lane="outside",
            max_attempts=12,
            retry_on=(ProviderNotAnswering,),
            safe_to_repeat=True,  # one confirmation for one reference
            on_failed="ask_failed",
            permissions=("billing.payment.receive",),
            description="Ask the provider about one payment and book its answer.",
        ),
        TaskSpec(
            code="ask_failed",
            handler="dotmac_money_flows.provider_money:ask_failed",
            args_model=RunFailed,
            retry_on=(Exception,),
            max_attempts=12,
            cancel="owner",
            safe_to_repeat=True,  # one report for one reference
            description="Keep that the provider could not be asked.",
        ),
        TaskSpec(
            code="ask_again",
            reaches_outside=True,
            handler="dotmac_money_flows.provider_money:ask_again",
            args_model=AgainArgs,
            mode="own_session",
            lane="outside",
            max_attempts=12,
            retry_on=(ProviderNotAnswering,),
            safe_to_repeat=True,  # a closed report is not asked again
            permissions=("billing.payment.receive",),
            description="Ask the provider again about a report's reference.",
        ),
        TaskSpec(
            code="book_report",
            reaches_outside=True,
            handler="dotmac_money_flows.provider_money:book_report",
            args_model=PlaceArgs,
            mode="own_session",
            lane="outside",
            max_attempts=12,
            retry_on=(ProviderNotAnswering,),
            safe_to_repeat=True,  # one settlement for one reference
            permissions=("billing.payment.receive",),
            description="Book a provider report's money on a named account.",
        ),
    ),
)
