"""What a signed-in customer does with their own money: pay an invoice or
several chosen ones, add money to their account, online or by a bank transfer
with its proof. A transfer is offered only where the company named an account
for customers. The proof stays on the record it was added on: the files road
moves a file only within one module, and the payment told is Payments'.

Whether the invoice or the account is theirs is the caller's to know first (the
portal shows a customer only their own). Nothing here books money: it is booked
when the provider confirms it, or a transfer is accepted against its bank line,
once. Added money is unused money of the account: no debt and no income.

``PARTNER`` answers billing's portal actions (``billing.portal_payments``)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import Final
from uuid import UUID

from dotmac_billing import offered_accounts
from dotmac_kernel.access_links import LinkDone, LinkRefused
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.display import company_zone
from dotmac_kernel.money import Money
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy.orm import Session

from dotmac_money_flows import pay_link
from dotmac_money_flows.chosen import CHECKING, INVOICE_TARGET, chosen_target
from dotmac_money_flows.period_port import NEXT_TARGET, bind_period_asking
from dotmac_money_flows.provider_money import (
    ACCOUNT_TARGET,
    ADD_LEAST,
    ADD_MOST,
    CUSTOMERS_ADD_MONEY,
    CUSTOMERS_PAY_IN_PORTAL,
    MoneyRefused,
    _exposure,
    transfer_for_invoice,
    transfer_to_account,
    usable_connection,
)


def _word(code: str, english: str) -> LocalizedText:
    return LocalizedText(f"money_flows.own_payments.{code}", english)


_OFF: Final = _word("off", "Adding money is not offered")
_AMOUNT: Final = _word("amount", "That amount is not possible here")
_DAY: Final = _word("day", "The day you paid can't be after today")
_NO_TRANSFER: Final = _word("no_transfer", "Paying by transfer is not offered")
_CHECKING: Final = _word(
    "checking",
    "We're checking this payment. Please don't pay again until we know.",
)
_UNDER_WAY: Final = _word("under_way", "A payment is under way. Try again later.")


@dataclass(frozen=True, slots=True)
class AddMoneyOfferV1:
    """``online``: a payment connection stands. ``by_transfer``: a transfer with
    its proof is taken, with or without one. 0 is no limit."""

    online: bool
    by_transfer: bool
    least: int
    most: int


@dataclass(frozen=True, slots=True)
class PortalOfferV1:
    """What billing's portal actions are offered (``PortalOfferV1`` there)."""

    online: bool = False
    by_transfer: bool = False
    add_online: bool = False
    add_by_transfer: bool = False
    use_unused: bool = False


def add_money_offer(
    db: Session, tenant_id: UUID, currency_code: str
) -> AddMoneyOfferV1:
    offered = bool(resolve(db, CUSTOMERS_ADD_MONEY, tenant_id=tenant_id))
    try:
        usable_connection(db, tenant_id)
        connected = True
    except MoneyRefused:
        connected = False
    return AddMoneyOfferV1(
        online=offered and connected,
        by_transfer=offered and bool(offered_accounts(db, tenant_id, currency_code)),
        least=int(resolve(db, ADD_LEAST, tenant_id=tenant_id)),
        most=int(resolve(db, ADD_MOST, tenant_id=tenant_id)),
    )


def _within(offer: AddMoneyOfferV1, amount: Money) -> None:
    def of(value: int) -> Money:
        return Money.of(value, amount.currency)

    if (
        not amount.is_positive
        or (offer.least and amount < of(offer.least))
        or (offer.most and amount > of(offer.most))
    ):
        raise LinkRefused(_AMOUNT)


def add_money(
    db: Session, tenant_id: UUID, account_id: UUID, amount: Money, address: str
) -> LinkDone:
    """Ask the provider for money for the account; ``address`` is the signed-in
    person's own. A second press gets the same payment back."""
    offer = add_money_offer(db, tenant_id, amount.currency.code)
    if not offer.online:
        raise LinkRefused(_OFF)
    _within(offer, amount)
    return pay_link._ask_payer(
        db,
        tenant_id,
        account_id=account_id,
        target=f"{ACCOUNT_TARGET}{account_id}",
        amount=amount,
        pays_document=False,
        address=address,
        theirs=(address,),
    )


def _ask_for_next_period(
    db: Session,
    tenant_id: UUID,
    account_id: UUID,
    period_id: UUID,
    amount: Money,
    address: str,
) -> LinkDone:
    """Money for one period paid ahead, by the road money is added by."""
    offer = add_money_offer(db, tenant_id, amount.currency.code)
    if not offer.online:
        raise LinkRefused(_OFF)
    _within(offer, amount)
    try:
        return pay_link._ask_payer(
            db,
            tenant_id,
            account_id=account_id,
            target=f"{NEXT_TARGET}{period_id}",
            amount=amount,
            pays_document=False,
            address=address,
            theirs=(address,),
        )
    except ValueError as error:
        raise _held(error) from None


bind_period_asking(_ask_for_next_period)


def pay_invoice(
    db: Session, tenant_id: UUID, invoice_id: UUID, address: str
) -> LinkDone:
    """What is still open on their own invoice, read at the press; never typed."""
    found = pay_link._payable(db, tenant_id, invoice_id)
    if found is None or not found.collectible_receivable.is_positive:
        raise LinkRefused(pay_link._NOT_NOW)
    return pay_link._ask_payer(
        db,
        tenant_id,
        account_id=found.billing_account_id,
        target=f"{INVOICE_TARGET}{invoice_id}",
        amount=found.collectible_receivable,
        pays_document=True,
        address=address,
        theirs=(address,),
    )


def add_money_by_transfer(
    db: Session,
    tenant_id: UUID,
    account_id: UUID,
    amount: Money,
    bank_reference: str,
    proof: str,
    sent_on: date | None = None,
    sent_from: str = "",
) -> UUID:
    """Keep their proof of a transfer, added on the account; it waits for the
    bank line."""
    offer = add_money_offer(db, tenant_id, amount.currency.code)
    if not offer.by_transfer:
        raise LinkRefused(_NO_TRANSFER)
    _within(offer, amount)
    return transfer_to_account(
        db,
        tenant_id,
        account_id,
        amount,
        bank_reference,
        proof,
        sent_on=sent_on,
        sent_from=sent_from,
    )


def pay_invoice_by_transfer(
    db: Session,
    tenant_id: UUID,
    invoice_id: UUID,
    amount: Money,
    bank_reference: str,
    proof: str,
    sent_on: date | None = None,
    sent_from: str = "",
) -> UUID:
    """Keep their proof of a transfer for one invoice, added on the invoice."""
    _not_waiting(pay_link.invoice_standing(db, tenant_id, invoice_id))
    try:
        found = _exposure(db, tenant_id, invoice_id)
    except MoneyRefused:
        raise LinkRefused(pay_link._NOT_NOW) from None
    currency_code = found.collectible_receivable.currency.code
    if not offered_accounts(db, tenant_id, currency_code):
        raise LinkRefused(_NO_TRANSFER)
    try:
        return transfer_for_invoice(
            db,
            tenant_id,
            invoice_id,
            amount.amount,
            bank_reference,
            proof,
            sent_on=sent_on,
            sent_from=sent_from,
        )
    except MoneyRefused:
        raise LinkRefused(_AMOUNT) from None


def _not_waiting(said: str) -> None:
    """Nothing is told or asked a second time while the first is in doubt."""
    if said:
        raise LinkRefused(_CHECKING if said == CHECKING else _UNDER_WAY)


def _chosen(
    db: Session, tenant_id: UUID, account_id: UUID, invoice_ids: Sequence[UUID]
) -> tuple[tuple[UUID, ...], Money]:
    """The invoices, each of this account and open, and what is left on all of
    them; read at the press."""
    ids = tuple(dict.fromkeys(invoice_ids))
    total: Money | None = None
    for each in ids:
        try:
            found = _exposure(db, tenant_id, each)
        except MoneyRefused:
            raise LinkRefused(pay_link._NOT_NOW) from None
        left = found.collectible_receivable
        if found.billing_account_id != account_id or (
            total is not None and total.currency != left.currency
        ):
            raise LinkRefused(pay_link._NOT_NOW)
        total = left if total is None else total + left
    if total is None:
        raise LinkRefused(pay_link._NOT_NOW)
    return ids, total


def pay_chosen(
    db: Session,
    tenant_id: UUID,
    account_id: UUID,
    invoice_ids: Sequence[UUID],
    address: str,
) -> LinkDone:
    """One payment for what is open on the chosen invoices of one account. When
    it is confirmed they are paid whole, oldest due first; no other invoice."""
    ids, total = _chosen(db, tenant_id, account_id, invoice_ids)
    if len(ids) == 1:
        return pay_invoice(db, tenant_id, ids[0], address)
    return pay_link._ask_payer(
        db,
        tenant_id,
        account_id=account_id,
        target=chosen_target(account_id, ids),
        amount=total,
        pays_document=False,
        address=address,
        theirs=(address,),
        documents=ids,
    )


def transfer_chosen(
    db: Session,
    tenant_id: UUID,
    account_id: UUID,
    invoice_ids: Sequence[UUID],
    amount: Money,
    bank_reference: str,
    proof: str,
    sent_on: date | None = None,
    sent_from: str = "",
) -> UUID:
    """A transfer the customer says they made: for one invoice, for several
    chosen ones, or with none chosen to their account."""
    if not invoice_ids:
        _not_waiting(pay_link.standing(db, tenant_id, f"{ACCOUNT_TARGET}{account_id}"))
        return add_money_by_transfer(
            db,
            tenant_id,
            account_id,
            amount,
            bank_reference,
            proof,
            sent_on=sent_on,
            sent_from=sent_from,
        )
    ids, total = _chosen(db, tenant_id, account_id, invoice_ids)
    if amount.currency != total.currency:
        raise LinkRefused(_AMOUNT)
    if len(ids) == 1:
        return pay_invoice_by_transfer(
            db,
            tenant_id,
            ids[0],
            amount,
            bank_reference,
            proof,
            sent_on=sent_on,
            sent_from=sent_from,
        )
    for each in ids:
        _not_waiting(pay_link.invoice_standing(db, tenant_id, each))
    if not offered_accounts(db, tenant_id, total.currency.code):
        raise LinkRefused(_NO_TRANSFER)
    return transfer_to_account(
        db,
        tenant_id,
        account_id,
        amount,
        bank_reference,
        proof,
        target=chosen_target(account_id, ids),
        documents=ids,
        sent_on=sent_on,
        sent_from=sent_from,
    )


def _held(error: ValueError) -> Exception:
    """Another press holds one of the invoices: in the payer's words."""
    if getattr(error, "code", "") != "being_paid":
        return error
    return LinkRefused(pay_link._BEING_PAID)


class _PortalPayments:
    """What billing's portal actions ask. The company's switch comes first:
    off, nothing is offered and nothing is done."""

    def shown(self, db: Session, tenant_id: UUID) -> bool:
        return bool(resolve(db, CUSTOMERS_PAY_IN_PORTAL, tenant_id=tenant_id))

    def offer(self, db: Session, tenant_id: UUID, code: str) -> PortalOfferV1:
        if not resolve(db, CUSTOMERS_PAY_IN_PORTAL, tenant_id=tenant_id):
            return PortalOfferV1()
        try:
            usable_connection(db, tenant_id)
            online = True
        except MoneyRefused:
            online = False
        adding = add_money_offer(db, tenant_id, code)
        return PortalOfferV1(
            online=online,
            by_transfer=bool(offered_accounts(db, tenant_id, code)),
            add_online=adding.online,
            add_by_transfer=adding.by_transfer,
            use_unused=True,
        )

    def _on(self, db: Session, tenant_id: UUID) -> None:
        if not resolve(db, CUSTOMERS_PAY_IN_PORTAL, tenant_id=tenant_id):
            raise LinkRefused(_OFF)

    def held(
        self, db: Session, tenant_id: UUID, invoice_ids: Sequence[UUID]
    ) -> Mapping[UUID, str]:
        return pay_link.invoice_standings(db, tenant_id, invoice_ids)

    def started(
        self, db: Session, tenant_id: UUID, invoice_ids: Sequence[UUID]
    ) -> frozenset[UUID]:
        return pay_link.started_lately(db, tenant_id, invoice_ids)

    def received(
        self, db: Session, tenant_id: UUID, invoice_ids: Sequence[UUID]
    ) -> Mapping[UUID, Sequence[tuple[Money, Money, tuple[UUID, ...]]]]:
        return pay_link.received_on_invoices(db, tenant_id, invoice_ids)

    def beside(self, db: Session, tenant_id: UUID, invoice_id: UUID) -> bool:
        return pay_link.came_beside(db, tenant_id, invoice_id)

    def note(
        self,
        db: Session,
        tenant_id: UUID,
        account_id: UUID,
        invoice_ids: Sequence[UUID],
    ) -> str:
        invoices = tuple((f"{INVOICE_TARGET}{each}", each) for each in invoice_ids)
        account = (f"{ACCOUNT_TARGET}{account_id}", None)
        said = pay_link.checking_note(db, tenant_id, (account, *invoices))
        if said is None:  # money added by transfer is no payment of an invoice
            said = pay_link.transfer_waiting_note(db, tenant_id, invoices or (account,))
        return "" if said is None else said.default

    def transfer_to(
        self,
        db: Session,
        tenant_id: UUID,
        account_id: UUID,
        invoice_ids: Sequence[UUID],
        code: str,
        reference: str,
    ) -> str:
        targets = [(f"{ACCOUNT_TARGET}{account_id}", None)]
        targets += [(f"{INVOICE_TARGET}{each}", each) for each in invoice_ids]
        for target, invoice_id in targets:
            if held := pay_link._held(db, tenant_id, target, invoice_id):
                return held
        banks = self.how_to_transfer(db, tenant_id, code)
        if not banks or not reference:
            return banks
        return f"{banks}. Use the reference {reference}."

    def how_to_transfer(self, db: Session, tenant_id: UUID, code: str) -> str:
        keys = ("bank_name", "account_name", "account_reference", "routing_code")
        return "; ".join(
            ", ".join(str(found[key]) for key in keys if found.get(key))
            for found in offered_accounts(db, tenant_id, code)
        )

    def pay(
        self,
        db: Session,
        tenant_id: UUID,
        account_id: UUID,
        invoice_ids: Sequence[UUID],
        address: str,
    ) -> LinkDone:
        self._on(db, tenant_id)
        try:
            return pay_chosen(db, tenant_id, account_id, invoice_ids, address)
        except ValueError as error:
            raise _held(error) from None

    def add_money(
        self,
        db: Session,
        tenant_id: UUID,
        account_id: UUID,
        amount: Money,
        address: str,
    ) -> LinkDone:
        self._on(db, tenant_id)
        try:
            return add_money(db, tenant_id, account_id, amount, address)
        except ValueError as error:
            raise _held(error) from None

    def transfer(
        self,
        db: Session,
        tenant_id: UUID,
        account_id: UUID,
        invoice_ids: Sequence[UUID],
        amount: Money,
        reference: str,
        proof: str,
        sent_on: date,
        sent_from: str,
    ) -> None:
        self._on(db, tenant_id)
        if sent_on > datetime.now(company_zone(db, tenant_id)).date():
            raise LinkRefused(_DAY)
        try:
            transfer_chosen(
                db,
                tenant_id,
                account_id,
                invoice_ids,
                amount,
                reference,
                proof,
                sent_on=sent_on,
                sent_from=sent_from,
            )
        except ValueError as error:
            raise _held(error) from None


PARTNER: Final = Partner("money_flows", _PortalPayments())

#: With the pay link, and the customer's payments in the portal. Compose it in
#: place of ``module_with_pay_link``.
module_with_portal: Final = replace(
    pay_link.module_with_pay_link,
    contributions=(
        *pay_link.module_with_pay_link.contributions,
        Contribution("billing.portal_payments", PARTNER),
    ),
)


__all__ = [
    "PARTNER",
    "AddMoneyOfferV1",
    "add_money",
    "add_money_by_transfer",
    "add_money_offer",
    "module_with_portal",
    "pay_chosen",
    "pay_invoice",
    "pay_invoice_by_transfer",
    "transfer_chosen",
]
