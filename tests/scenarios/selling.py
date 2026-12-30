"""A prepaid customer buys a plan and pays: the steps several journeys start with.

Each by the page a person uses, except the charge: nothing in the product
charges a subscription while charging is shut (``charging_switch.PROVEN``).
No VAT rule is set: the tax category is a made-up code, unless a walk names its
own.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid4

from dotmac_billing.models import BillingAccount, ConfirmedSettlement
from dotmac_billing.money_commands import BillingPorts, billing_commands
from dotmac_customers import points
from dotmac_customers.contracts import CustomerCategory
from dotmac_customers.lists import LIST_SPEC
from dotmac_customers.models import CustomerAccount
from dotmac_kernel.commands import Key, run_command
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import Currency, Money
from dotmac_subscriptions.charges import charge_account
from dotmac_subscriptions.models import OfferVersion, OfferVersionPrice
from dotmac_subscriptions.money import charge_state
from sqlalchemy import select

from tests.scenarios import roles
from tests.scenarios.journey import Held, Step, act, carry_out, kind, make
from tests.test_billing_isolation import NUMBERING

PRICE = "100.00"
PORTS = BillingPorts(
    numbering=NUMBERING,
    confirmation_evidence=frozenset({"provider_settled"}),
)


def money(amount: str = PRICE) -> Money:
    return Money.of(amount, Currency("NGN", 2))


def billing(ctx: ListContext, name: str, value: object, key: str) -> UUID:
    command = billing_commands(PORTS)[name]
    return run_command(ctx, command, value, Key("message", key)).record_id


def _terms(ctx: ListContext, held: Held, key: str) -> None:
    """ "Set default terms" on the terms list."""
    run_action(
        ctx,
        kind("default_terms").kind.declared.spec,
        "set",
        "",
        {
            "customers_pay": held.ids.get("contract_type", "prepaid"),
            "billed_each": "monthly",
            "invoiced_at": held.ids.get("invoiced_at", "period_end"),
            "days_of_grace": "3",
            "days_to_pay": "",
            "why": "scenario",
        },
        None,
        key=key,
    )


def _customer(
    ctx: ListContext, held: Held, key: str, area: str = "", email: str = ""
) -> None:
    """The list's "New customer"; with ``area``, its address with it."""
    values = {
        "kind": "company",
        "category": next(iter(CustomerCategory)).value,
        "name": f"Made-up Customer {held.run[:8]}",
        # ticked, as a person does when told the name is like another
        "confirmed_new": "on",
    }
    if email:
        values["email"] = email
    if area:
        values |= _address_given(area)
    # a journey's own context names the person without the sign-in's object
    if ctx.actor is None:
        ctx = replace(ctx, actor=SimpleNamespace(id=UUID(ctx.actor_id)))
    made = run_action(ctx, LIST_SPEC, "create", "", values, None, key=key)
    held.ids["customer"] = str(made.record_id)


def _address_given(area: str) -> dict[str, str]:
    return {
        "address_use": sorted(points.by_code(points.ADDRESS_USES_POINT))[0],
        "address_area": area,
        "address_street": "2 Made-up Road",
    }


def party_of(ctx: ListContext, account_id: str) -> str:
    """The person or company behind a customer's account: what a box that asks
    for "customer" as a party is given."""
    account = ctx.db.get(CustomerAccount, UUID(account_id))
    return str(account.party_id)


def _customer_at(ctx: ListContext, held: Held, key: str) -> None:
    """``_customer`` with its address in the area the walk made: without one an
    invoice only waits."""
    _customer(ctx, held, key, area=held.ids["area"])


def new_customer(
    ctx: ListContext,
    first: str = "",
    last: str = "",
    *,
    company: str = "",
    email: str = "",
    area: str = "",
) -> SimpleNamespace:
    """A person, or with ``company`` a business, by the list's "New customer".
    ``account`` is the customer made."""
    values = {
        "kind": "company" if company else "person",
        "category": next(iter(CustomerCategory)).value,
        "name": company,
        "first_name": first,
        "last_name": last,
        "email": email,
        "confirmed_new": "on",
    }
    if area:
        values |= _address_given(area)
    if ctx.actor is None:
        ctx = replace(ctx, actor=SimpleNamespace(id=UUID(ctx.actor_id)))
    made = run_action(
        ctx, LIST_SPEC, "create", "", values, None, key=f"walk:{uuid4().hex}"
    )
    account = ctx.db.get(CustomerAccount, UUID(str(made.record_id)))
    return SimpleNamespace(account=account)


def _account(ctx: ListContext, held: Held, key: str) -> None:
    """The New billing account form."""
    held.ids["account_of_customer"] = make(
        ctx,
        held,
        key,
        f"account_of_customer:{key}",
        "billing_account",
        given={
            "customer_id": held.ids["customer"],
            "contract_type": held.ids.get("contract_type", "prepaid"),
        },
    )


def _plan(ctx: ListContext, held: Held, key: str) -> None:
    given = {
        "name": f"Made-up plan {held.run[:8]}",
        "code": f"plan-{held.run[:8]}",
        "price_is": "catalog_price",
        "amount": held.ids.get("price", PRICE),
        "currency": "NGN",
        "down_kbps": "20000",
        "up_kbps": "10000",
        "on_sale_from": ctx.now.date().isoformat(),
    }
    make(ctx, held, key, "plan", "plan", given=given)


def _price_of(ctx: ListContext, held: Held) -> str:
    return str(
        ctx.db.scalar(
            select(OfferVersionPrice.id)
            .join(OfferVersion, OfferVersion.id == OfferVersionPrice.offer_version_id)
            .where(
                OfferVersionPrice.tenant_id == ctx.tenant_id,
                OfferVersion.offer_id == UUID(held.ids["plan"]),
            )
        )
    )


def an_area(ctx: ListContext, held: Held, key: str) -> str:
    """An area and the three levels above it, each by the New place form."""
    above = ""
    for name, level in (
        ("country", "country"),
        ("state", "state"),
        ("district", "local_government"),
        ("area", "area"),
    ):
        above = make(
            ctx,
            held,
            f"{key}:{name}",
            name,
            "place",
            given={
                "name": f"Made-up {name} {held.run[:6]}",
                "level": level,
                "parent": above,
                "official_code": "NG" if level == "country" else "",
                "region_id": "",
            },
        )
    return above


def tax_code_for(
    ctx: ListContext,
    held: Held,
    key: str,
    authority: str,
    code: str,
    said: str,
    country: str,
) -> tuple[str, str]:
    """An authority, its jurisdiction and one tax code, each by its New form.
    Gives the jurisdiction and the code."""
    make(
        ctx,
        held,
        f"{key}:authority",
        f"authority:{key}",
        "tax_authority",
        given={"code": authority, "name": "Made up", "authority_level_code": ""},
    )
    place = make(
        ctx,
        held,
        f"{key}:jurisdiction",
        f"jurisdiction:{key}",
        "tax_jurisdiction",
        given={
            "authority_id": held.ids[f"authority:{key}"],
            "code": authority,
            "name": "Made up",
            "country_code": country,
            "currency_code": "NGN",
            "subdivision_code": "",
        },
    )
    made = make(
        ctx,
        held,
        f"{key}:code",
        f"code:{key}",
        "tax_code",
        given={
            "jurisdiction_id": place,
            "code": code,
            "name": said,
            "tax_kind_code": "vat",
            "description": "",
            "ends_on": "",
        },
    )
    return place, made


def _tax_code(ctx: ListContext, held: Held, key: str) -> None:
    tax_code_for(ctx, held, key, "made", "none", "No tax", "ZZ")


def _tax(
    ctx: ListContext, held: Held, key: str, since: str = "", *, inclusive: bool = False
) -> None:
    """VAT of 7.5% on a sale, for the category "std", each by its New form.
    ``since``: the day the rate and the category start; today unless said.
    ``inclusive``: the price typed already holds the VAT."""
    place, code = tax_code_for(ctx, held, f"{key}:tax", "vat", "std", "Standard", "NG")
    starts = since or ctx.now.date().isoformat()
    make(
        ctx,
        held,
        f"{key}:rate",
        f"rate:{key}",
        "tax_rule",
        given={
            "tax_code_id": code,
            "version": "1",
            "effective_from": starts,
            "effective_to": "",
            "priority": "1",
            "fact_kind": "sale",
            "recognition_basis_code": "invoice",
            "transaction_side": "output",
            "calculation_method": "percentage",
            "rate": str(Decimal("0.075")),
            "fixed_amount": "",
            "inclusive": "true" if inclusive else "false",
            "recoverable_rate": "0",
            "party_category": "",
            "supply_category": "",
            "place_code": "",
            "treatment_code": "standard_rated",
            "calculation_sequence": "100",
            "calculation_base_code": "source_amount",
        },
    )
    make(
        ctx,
        held,
        f"{key}:category",
        f"category:{key}",
        "tax_category_code",
        given={"category": "std", "starts_on": starts, "tax_code_id": code},
    )
    held.ids["jurisdiction"], held.ids["tax_code"] = place, code


def _subscribe(ctx: ListContext, held: Held, key: str) -> None:
    given = {
        "customer_id": held.ids["customer"],
        "price": _price_of(ctx, held),
        "invoice_every": "month:1",
        "billed": "advance",
        "starts_on": ctx.now.date().isoformat(),
        "tax_category": held.ids.get("tax_category", "none"),
        "price_includes_tax": "false",
        # the plan's price: none is agreed
        "agreed_amount": "",
    }
    make(ctx, held, key, "subscription", "subscription", given=given)


def _activate(ctx: ListContext, held: Held, key: str) -> None:
    act(ctx, held, key, "subscription", "subscription", "activate")


def _pay(ctx: ListContext, held: Held, key: str) -> None:
    """ "Record a payment" on the billing account."""
    # one payment per step key: a second payment has its own
    reference = f"scenario:{key}"
    values = held.sent.setdefault(
        f"payment:{key}",
        {
            "amount": held.ids.get("pay_amount", PRICE),
            "paid_on": ctx.now.date().isoformat(),
            "reference": reference,
            "paid_into": "not known",
        },
    )
    carry_out(
        ctx,
        BillingAccount,
        "record_payment",
        UUID(held.ids["account_of_customer"]),
        key=key,
        values=values,
    )
    settlement = ctx.db.scalar(
        select(ConfirmedSettlement.id).where(
            ConfirmedSettlement.tenant_id == ctx.tenant_id,
            ConfirmedSettlement.source_settlement_key == reference,
        )
    )
    assert settlement, "the payment was not recorded"
    held.ids["settlement"] = str(settlement)


def _charge(ctx: ListContext, held: Held, key: str) -> None:
    account = UUID(held.ids["account_of_customer"])
    report = charge_account(ctx, account, ctx.now, date(2000, 1, 1))
    assert not report.unpriced and not report.too_old, "the period was not charged"
    # what this step asked for; done twice, it asks nothing the second time
    asked = [charge.key for _, charge in report.charges]
    if asked:
        held.sent[f"charged:{key}"] = asked
    asked = held.sent.get(f"charged:{key}", [])
    assert asked, "this step asked for no charge"
    # without the company's details or an address the charge only waits, and an
    # older invoice of the account says nothing about it
    for one in asked:
        now = charge_state(ctx.db, ctx.tenant_id, one)
        assert now and now.invoice_id, f"no invoice was made for this charge: {now}"


_SERVICE = ("subscription", "plan", "billing_account")


def buys_and_pays() -> list[Step]:
    return [
        Step("terms", ("billing_account",), _terms, rights=roles.TERMS),
        Step("area", ("place",), an_area, rights=roles.PLACES),
        Step("customer", (), _customer_at, rights=roles.OPEN_CUSTOMER),
        Step("account", ("billing_account",), _account, rights=roles.OPEN_ACCOUNT),
        Step("plan", ("plan",), _plan, rights=roles.PRICE_PLAN),
        Step(
            "tax code",
            ("tax_code", "tax_jurisdiction", "tax_authority"),
            _tax_code,
            rights=roles.TAX_SETUP,
        ),
        Step("subscribe", _SERVICE, _subscribe, rights=roles.SUBSCRIBE),
        Step("activate", _SERVICE, _activate, rights=roles.ACTIVATE),
        Step("pay", ("billing_account",), _pay, money=True, rights=roles.RECEIVE),
        Step("charge", _SERVICE, _charge, money=True, rights=roles.CHARGE),
    ]
