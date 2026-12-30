"""Billing's pages: accounts, invoices, payments and drafts. An account may name
a customer of this app where the customers module is composed; what exists only
because there are customers is in ``customers_link``."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import fields, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.dataset_query import asc, computed
from dotmac_kernel.doctype import (
    Use,
)
from dotmac_kernel.doctype_resource import Paper, module_manifest, resource
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.lists import ActionField, FilterSpec, ListContext, SaidRefusal
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.modules import LinkRef, ModuleManifest
from dotmac_kernel.notice_road import NOTICE_DECLARATIONS_POINT
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.record_actions import Step, actions_of, carried_by
from dotmac_kernel.records import RecordButton, RecordRef
from dotmac_kernel.settings_pages import SettingsField
from dotmac_kernel.web_surfaces import CUSTOMER, LocalizedText
from dotmac_kernel.wording import audit_words

from dotmac_billing import (
    account_kind,  # noqa: F401  (billing_account)
    models,
    passing,
    typed_bank,
)
from dotmac_billing.account_gift import invoices_kept_from_customer
from dotmac_billing.account_holder import accounts_in_words, customers_matching
from dotmac_billing.account_terms import get_effective_account_terms
from dotmac_billing.accounts import open_customer_account, open_own_account
from dotmac_billing.dashboard import BILLING
from dotmac_billing.dashboard import SURFACE as DASHBOARD_SURFACE
from dotmac_billing.declared import core
from dotmac_billing.default_terms_page import DEFAULT_TERMS
from dotmac_billing.earmark_contracts import GetFundingAvailabilityV1
from dotmac_billing.earmarks import read_funding_availability
from dotmac_billing.engine import EffectLane
from dotmac_billing.errors import BillingError
from dotmac_billing.holds import held_total
from dotmac_billing.invoice_setup import (
    InvoicePayment,
)
from dotmac_billing.money_buttons import (
    CLOSE_ACCOUNT,
    CORRECT_HOLDER,
    GIVE_CUSTOMER,
    RECORD_PAYMENT,
    REOPEN_ACCOUNT,
    SHOW_FROM_GIFT,
    TAKE_BACK_CUSTOMER,
    pay_back_action,
)
from dotmac_billing.paper_buttons import (
    button,
    copy_of,
    period_of,
    statements_open,
)
from dotmac_billing.portal_payments import (
    PORTAL_COMMANDS,
    account_note,
    account_pay_to,
    add_money,
    pay_chosen,
    pay_invoice,
    shown_owed,
    transfer_account,
    transfer_invoice,
    use_unused,
    why_not_add_money,
    why_not_pay_chosen,
    why_not_pay_invoice,
    why_not_transfer,
    why_not_transfer_invoice,
    why_not_use_unused,
)

_SHOWN = Use.LIST | Use.PAGE | Use.FILE


def _word(code: str, english: str) -> LocalizedText:
    return LocalizedText(f"billing.account.{code}", english)


def _open(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID | None:
    """For a customer of this app, or under a name of its own; never both."""
    customer = values.get("customer_id")
    name = str(values.get("holder_name") or "").strip()
    address = str(values.get("holder_address") or "").strip()
    if bool(customer) == bool(name) or (customer and address):
        raise SaidRefusal("Name a customer, or give a name and address: not both.")
    terms = str(values["contract_type"])
    if customer:
        return open_customer_account(ctx, UUID(str(customer)), terms, str(record_id))
    return open_own_account(ctx, name, address or None, terms, str(record_id))


_DAYS = tuple(
    ActionField(name, _word(name, label), "date", required=True, value_type="date")
    for name, label in (("first_day", "First day"), ("last_day", "Last day"))
)


def _account_name(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    return accounts_in_words(db, scope.tenant_id, ids)


def _customer_numbers(db: Any, tenant_id: UUID, ids: Any) -> dict[Any, str]:
    """The customer number of each account: what a person knows it by and puts
    on a transfer. An account of no customer has none."""
    account = models.BillingAccount
    rows = db.execute(
        sa.select(account.id, account.customer_id).where(
            account.tenant_id == tenant_id, account.id.in_(ids)
        )
    )
    return {
        row_id: names[1]
        for row_id, customer_id in rows
        if customer_id
        and (names := customer_names(db, tenant_id, {customer_id}).get(customer_id))
    }


def _number(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    return _customer_numbers(db, scope.tenant_id, ids)


#: Where one page's readings are kept between its two columns.
_READ_MONEY: Final = "billing.money_here"


def _money_here(db: Any, scope: Any, account_id: UUID) -> Any:
    """What stands on the account and is not yet used, and what of it is held.

    The one reading the messages use, but never more than the account's two money
    lanes hold: after a payment that was used has bounced, the receipts alone
    read too high."""
    found = read_funding_availability(
        db, scope=scope, request=GetFundingAvailabilityV1(scope, account_id)
    )
    free, posted = found.unrestricted.amount, found.posted.amount
    effect = models.PostingEffect
    lanes = Decimal(
        db.scalar(
            sa.select(sa.func.coalesce(sa.func.sum(effect.amount_delta), 0)).where(
                effect.tenant_id == scope.tenant_id,
                effect.billing_account_id == account_id,
                effect.lane.in_(
                    (
                        EffectLane.AVAILABLE_CREDIT.value,
                        EffectLane.PREPAID_FUNDING.value,
                    )
                ),
            )
        )
    )
    lanes -= passing.unused_on_parts(db, scope, account_id)
    held = posted - free
    shown = max(min(posted, lanes) - held, Decimal(0))
    return shown.quantize(free), min(held, max(lanes, Decimal(0)))


def _on_account(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """The customer's own figure. Staff have the balances."""
    if viewer.audience != CUSTOMER:
        return {}
    read = {each: _money_here(db, scope, each) for each in ids}
    # "held" is asked for the same page next: each account is read once
    db.info[_READ_MONEY] = read
    return {each: f"{shown:,f}" for each, (shown, _) in read.items()}


def _held(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """What is held and for what; nothing where nothing is."""
    if viewer.audience != CUSTOMER:
        return {}
    read = db.info.pop(_READ_MONEY, {})
    said: dict[Any, str] = {}
    for each in ids:
        held = (read.get(each) or _money_here(db, scope, each))[1]
        if held <= 0:
            continue
        charges = min(held_total(db, scope, each), held)
        parts = []
        if charges:
            parts.append(f"{charges:,f} for a charge already paid, until invoiced")
        if held - charges:
            parts.append(f"{held - charges:,f} set aside for something named")
        said[each] = "; ".join(parts)
    return said


def _by_words(tenant_id: UUID, words: str) -> Any:
    """Accounts by the holder's name, or their customer's number or name, asked
    of whoever names customers: what the account's name says."""
    account = models.BillingAccount
    matches = [account.holder_name.icontains(words, autoescape=True)]
    # customers' numbers and names, only where customers is composed
    if (customers := customers_matching(tenant_id, words)) is not None:
        matches.append(account.customer_id.in_(customers))
    return sa.or_(*matches)


def _find(ctx: ListContext, typed: str, limit: int) -> Sequence[RecordRef]:
    """Accounts by their reference, or their customer's number or name: a
    transfer quotes the customer number."""
    account, wanted = models.BillingAccount, typed.strip()
    if not wanted:
        return ()
    matches = [
        account.external_account_ref.icontains(wanted, autoescape=True),
        _by_words(ctx.tenant_id, wanted),
    ]
    rows = ctx.db.execute(
        sa.select(account.id)
        .where(account.tenant_id == ctx.tenant_id, sa.or_(*matches))
        .order_by(account.external_account_ref, account.currency, account.id)
        .limit(limit)
    ).all()
    words = accounts_in_words(ctx.db, ctx.tenant_id, [row.id for row in rows])
    return tuple(
        RecordRef("billing_account", str(row.id), words[row.id]) for row in rows
    )


def _balance(lane: EffectLane) -> Any:
    """One lane of each account on a page: the sum of what was posted to it."""

    def read(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
        effect, account = models.PostingEffect, models.BillingAccount
        rows = db.execute(
            sa.select(
                account.id,
                account.minor_units,
                sa.func.coalesce(sa.func.sum(effect.amount_delta), 0),
            )
            .outerjoin(
                effect,
                sa.and_(
                    effect.billing_account_id == account.id,
                    effect.lane == lane.value,
                ),
            )
            .where(account.tenant_id == scope.tenant_id, account.id.in_(ids))
            .group_by(account.id, account.minor_units)
        )
        return {
            row_id: f"{Decimal(total).quantize(Decimal(1).scaleb(-places)):,}"
            for row_id, places, total in rows
        }

    return read


class _PayerNames:
    """``(name, number)`` of an account's customer, for who judges a proof."""

    def names(self, db: Any, tenant_id: UUID, account_id: UUID) -> tuple[str, ...]:
        account = db.get(models.BillingAccount, account_id)
        if account is None or account.tenant_id != tenant_id:
            return ()
        if account.customer_id is None:
            return (account.holder_name,) if account.holder_name else ()
        found = customer_names(db, tenant_id, {account.customer_id})
        return found.get(account.customer_id, ())

    def invoices(
        self, db: Any, tenant_id: UUID, ids: Sequence[UUID]
    ) -> dict[UUID, str]:
        document = models.BillingDocument
        rows = db.execute(
            sa.select(document.id, document.document_number).where(
                document.tenant_id == tenant_id, document.id.in_(ids)
            )
        )
        return {row_id: str(number) for row_id, number in rows}


def _terms(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """Prepaid or postpaid, as it holds now."""
    said: dict[Any, str] = {}
    for account_id in ids:
        try:
            terms = get_effective_account_terms(
                db,
                scope=scope,
                account_id=account_id,
                at=datetime.now(UTC) + timedelta(seconds=2),
            )
        except BillingError:
            continue
        said[account_id] = terms.contract_type.value.capitalize()
    return said


def _owed(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """What is owed. A prepaid account with nothing owed says nothing. A customer
    of an account given without its earlier invoices is told what the invoices
    they see still ask, not what was owed before them."""
    said = _balance(EffectLane.RECEIVABLE)(db, scope, ids, viewer)
    if viewer.audience != CUSTOMER:
        return said
    for account_id in said:
        if invoices_kept_from_customer(db, scope.tenant_id, account_id):
            account = db.get(models.BillingAccount, account_id)
            owed = shown_owed(db, scope.tenant_id, account_id)
            said[account_id] = (
                f"{owed.quantize(Decimal(1).scaleb(-account.minor_units)):,}"
            )
    terms = _terms(db, scope, ids, viewer)
    return {
        key: value
        for key, value in said.items()
        if terms.get(key) != "Prepaid" or Decimal(value.replace(",", ""))
    }


ACCOUNT = resource(
    models.BillingAccount,
    create=_open,
    # the customer's page lists by this; left out where customers is not composed
    filter_words=(
        FilterSpec(
            "customer_id",
            LocalizedText("billing.account.filter.customer", "Customer"),
            common=False,
            record="customer",
        ),
    ),
    search=_find,
    changes=False,
    papers=(
        Paper(
            "statement_copy",
            _word("statement_copy", "Download statement"),
            "billing.invoice.issue",
            copy_of("statement"),
            audiences=(CUSTOMER,),
            when=statements_open,
            staff=False,
        ),
        Paper(
            "statement_period",
            _word("statement_period", "Make a statement"),
            "billing.invoice.issue",
            period_of("statement"),
            audiences=(CUSTOMER,),
            when=statements_open,
            staff=False,
            ask=_DAYS,
        ),
    ),
    # the customer's finance block: their accounts with what stands on each
    named_as="account_name",
    named_search=_by_words,
    order=(asc("currency"), asc("id")),
    computed=(
        computed("account_name", "Account", _account_name),
        computed("terms", "Terms", _terms),
        computed("owed", "Still owed", _owed),
        computed("number", "Customer number", _number),
        computed("on_account", "Money on your account", _on_account),
        computed("held", "Held", _held),
        computed(
            "unused",
            "Unused money",
            _balance(EffectLane.AVAILABLE_CREDIT),
        ),
        computed(
            "prepaid_balance",
            "Prepaid balance",
            _balance(EffectLane.PREPAID_FUNDING),
        ),
        computed("pay_to", "Transfer to", account_pay_to(_customer_numbers)),
        computed("payment_note", "Payment", account_note),
    ),
    actions=(
        RECORD_PAYMENT,
        pay_back_action(),
        CLOSE_ACCOUNT,
        REOPEN_ACCOUNT,
        GIVE_CUSTOMER,
        TAKE_BACK_CUSTOMER,
        SHOW_FROM_GIFT,
        CORRECT_HOLDER,
        button(
            "statement_pdf",
            "statement.pdf",
            "Make statement",
            confirm="Make the statement?",
            ask=_DAYS,
        ),
        button(
            "statement_send",
            "statement.send",
            "Send statement",
            confirm="Send the statement to the customer?",
            ask=_DAYS,
            shows_first=True,
        ),
        button(
            "closing",
            "closing.send",
            "Final bill and closing statement",
            confirm="Bill what is left and send the closing statement?",
            shows_first=True,
            first=True,
        ),
        button(
            "closing_list",
            "closing.list",
            "Bill what is left, no statement",
            confirm="Bill what is left and keep what can't be billed, for you to "
            "answer? No statement is sent.",
            shows_first=True,
            first=True,
        ),
    ),
    ask=(
        ActionField(
            "contract_type",
            _word("contract_type", "Terms"),
            "select",
            required=True,
            options=(
                ("prepaid", _word("prepaid", "Prepaid")),
                ("postpaid", _word("postpaid", "Postpaid")),
            ),
        ),
    ),
)

# It links to the account declared above.
# Lines, what was put on an invoice and money received link to both.
from dotmac_billing.customer_view import (  # noqa: E402
    INVOICE_LINE,
    PAYMENT,
    customer_names,
)
from dotmac_billing.invoice_draft import DRAFT, DRAFT_LINE  # noqa: E402
from dotmac_billing.invoice_page import INVOICE  # noqa: E402
from dotmac_billing.pay_for_others import (  # noqa: E402
    GIVEN_BACK_NOTICE,
    LEFT_OUT_NOTICE,
    LEFT_OUT_TEXTS,
    OTHERS,
    OTHERS_LINE,
    SHORT_NOTICE,
)

module: ModuleManifest = module_manifest(
    ACCOUNT,
    DEFAULT_TERMS,
    resource(
        InvoicePayment,
        changes=False,
        actions=typed_bank.actions(),
    ),
    INVOICE,
    INVOICE_LINE,
    PAYMENT,
    DRAFT,
    DRAFT_LINE,
    OTHERS,
    OTHERS_LINE,
    **{
        **{f.name: getattr(core, f.name) for f in fields(core) if f.init},
        # what a customer does in the portal: each runs as a command of its own,
        # under the customer's own right
        "commands": (*core.commands, *PORTAL_COMMANDS),
        "audit_actions": (*core.audit_actions, *PORTAL_COMMANDS),
        "jobs": (
            *core.jobs,
            JobSpec(
                code="pay_for_others",
                handler="dotmac_billing.pay_for_others:pay_for_others_job",
                plane=ModulePlane.TENANT,
                interval_seconds=300,
                mode="own_session",
                hard_limit_seconds=3000,
                permissions=(
                    "billing.payment.pass_on",
                    "billing.payment.give_part_back",
                    "billing.funding.release",
                    "billing.payment_for_others.finish",
                ),
                description="Pay the lines of payments made for other customers.",
            ),
        ),
        "words": (*core.words, *audit_words(PORTAL_COMMANDS)),
        "web_surfaces": (*core.web_surfaces, DASHBOARD_SURFACE),
        "column_catalogues": (*core.column_catalogues, BILLING.catalogue),
        # an account may name a customer; a credit note the ticket it came from
        "works_with": (
            *core.works_with,
            "customers",
            "ticketing",
            "payments",
            "template_studio",
        ),
        "links": (
            *core.links,
            LinkRef("dotmac_billing.customers_link:module", ("billing", "customers")),
        ),
        # who a transfer proof is from, for staff who judge it
        "contributions": (
            *core.contributions,
            Contribution("payments.payer_names", Partner("billing", _PayerNames())),
            Contribution(NOTICE_DECLARATIONS_POINT, LEFT_OUT_NOTICE),
            *(Contribution(MESSAGE_TEXTS_POINT, text) for text in LEFT_OUT_TEXTS),
            Contribution(NOTICE_DECLARATIONS_POINT, GIVEN_BACK_NOTICE),
            Contribution(
                MESSAGE_TEXTS_POINT,
                MessageText(
                    GIVEN_BACK_NOTICE.code,
                    "{amount} paid for another is yours again",
                    "A payment for others: {amount} paid towards invoice {invoice} "
                    "is not needed there and is unused money on the payer's account "
                    "again.",
                ),
            ),
            Contribution(NOTICE_DECLARATIONS_POINT, typed_bank.NOTICE),
            *(Contribution(MESSAGE_TEXTS_POINT, text) for text in typed_bank.TEXTS),
            Contribution(NOTICE_DECLARATIONS_POINT, SHORT_NOTICE),
            Contribution(
                MESSAGE_TEXTS_POINT,
                MessageText(
                    SHORT_NOTICE.code,
                    "Invoice {invoice} was paid with less than chosen",
                    "A payment for others: {amount} was chosen for invoice "
                    "{invoice} and {paid} was paid, because that was all that was "
                    "still open or all the money that was free. The rest was not "
                    "used and stays with whoever is paying.",
                ),
            ),
        ),
        # on the customer's page; left out where customers is not composed
        "record_buttons": (
            *core.record_buttons,
            RecordButton(
                "open_billing_account",
                LocalizedText("billing.account.open", "Open billing account"),
                of="customer",
                list_code="billing.account",
                action="create",
                filter="customer_id",
            ),
        ),
        "settings_pages": tuple(
            replace(
                page,
                fields=(
                    *page.fields,
                    SettingsField(
                        "billing",
                        "several_accounts_per_customer",
                        "switch",
                        section="money",
                        checks=(),
                    ),
                    SettingsField(
                        "billing",
                        "payment_for_others_days",
                        "number",
                        section="money",
                        checks=(),
                    ),
                    SettingsField(
                        "billing",
                        "given_account_shows_earlier",
                        "switch",
                        section="money",
                        checks=(),
                    ),
                ),
            )
            if page.code == "billing.money"
            else page
            for page in core.settings_pages
        ),
    },
)


def _account_of_invoice(
    db: Any, tenant_id: UUID, invoice_id: UUID
) -> dict[type, list[UUID]]:
    """The account is locked before anything of its money, so two presses about
    one account take their turn."""
    document = models.BillingDocument
    return {
        models.BillingAccount: list(
            db.scalars(
                sa.select(document.billing_account_id).where(
                    document.tenant_id == tenant_id, document.id == invoice_id
                )
            )
        )
    }


actions_of(
    models.BillingDocument,
    module=module,
    steps={
        "pay": Step(also=_account_of_invoice),
        "pay_by_transfer": Step(also=_account_of_invoice),
    },
)
actions_of(models.BillingAccount, module=module)
for _model, _code, _run, _why_not in (
    (models.BillingDocument, "pay", pay_invoice, why_not_pay_invoice),
    (
        models.BillingDocument,
        "pay_by_transfer",
        transfer_invoice,
        why_not_transfer_invoice,
    ),
    (models.BillingAccount, "pay", pay_chosen, why_not_pay_chosen),
    (models.BillingAccount, "add_money", add_money, why_not_add_money),
    (models.BillingAccount, "use_unused", use_unused, why_not_use_unused),
    (models.BillingAccount, "pay_by_transfer", transfer_account, why_not_transfer),
):
    carried_by(_model, _code, _run, why_not=_why_not, audiences=(CUSTOMER,))
