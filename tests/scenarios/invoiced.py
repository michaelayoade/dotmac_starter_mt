"""A customer with a real invoice carrying 7.5% VAT: company details, a customer
with an address, the tax rule, and the invoice. Every step by the page a person
uses, pressed by somebody hired with a role of the pack.

A postpaid customer whose journey needs no service gets an invoice typed by hand
and issued, left owing. One who needs the service (``service``, and every
prepaid one) buys a plan and is charged: **that charge has no page and the job
that would make it charges nothing** while charging is not switched on (it is
shut in code, ``charging_switch.PROVEN``), so it is made straight and such a walk
is not honest. With ``by_run`` charging is switched on, as a test installation
may, and the charge is the run's.
The company's details are the Organisation page's, by the first administrator
signed in at a browser.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from decimal import Decimal

from dotmac_brand_profiles.pages import TENANT_LEVEL
from dotmac_brand_profiles.service import legal_values
from dotmac_customers import points
from dotmac_customers.pages import ADDRESSES
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import ListContext

from tests.scenarios.books import (
    ACCOUNTANT,
    HEAD,
    book_sale_vat,
    open_account,
    open_books_hired,
)
from tests.scenarios.browser import browsers
from tests.scenarios.charging_pressed import charged_by_run
from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import CHARGE, of
from tests.scenarios.second_step import signs_in_as
from tests.scenarios.selling import (
    PRICE,
    _account,
    _activate,
    _charge,
    _customer,
    _pay,
    _plan,
    _subscribe,
    _terms,
    an_area,
    tax_code_for,
)

#: The plan's price with its VAT.
TOTAL = "107.50"

_CLERK = ("money clerk", "receivables_clerk")
_DESK = ("care", "agent")
#: What of ``Held.ids`` is one customer's; the rest is the company's.
_CUSTOMERS_OWN = (
    "customer",
    "account_of_customer",
    "invoiced_draft:",
    "subscription",
    "settlement",
    "contract_type",
)


def invoiced(
    cast: Cast,
    held: Held,
    key: str,
    contract: str = "prepaid",
    before_charge: Callable[[], None] | None = None,
    charged: bool = True,
    service: bool = False,
    beside: Held | None = None,
    email: str = "",
    by_run: bool = False,
) -> None:
    """``held`` keeps the customer, account, jurisdiction and tax, and with a
    service the subscription. ``before_charge`` runs once the tax code exists
    and nothing is booked. ``charged`` False: the service runs and nothing was
    ever billed or paid. ``service``: the journey is about the service.
    ``beside``: a second customer of the company that ``Held`` set up.
    ``by_run``: a service is charged by the run; the walk asks for
    ``reaches_nobody``."""
    held.ids["contract_type"] = contract
    typed = contract == "postpaid" and not service
    if beside is None:
        _the_company(cast, held, key, contract, typed, before_charge)
    else:
        held.ids.update(
            (name, value)
            for name, value in beside.ids.items()
            if not name.startswith(_CUSTOMERS_OWN)
        )
    with cast.acting(*_DESK) as ctx:
        _customer(ctx, held, f"{key}:_customer", area=held.ids["area"], email=email)
    with cast.acting(*_CLERK) as ctx:
        _account(ctx, held, f"{key}:_account")
    if typed:
        if charged:
            _typed_invoice(cast, held, key)
        return
    for step in (_subscribe, _activate):
        with cast.acting(*_DESK) as ctx:
            step(ctx, held, f"{key}:{step.__name__}")
    if charged:
        if contract == "prepaid":
            with cast.acting(*_CLERK) as ctx:
                _pay(ctx, held, f"{key}:_pay")
        if by_run:
            charged_by_run(cast, held, key)
            return
        # beside every page: see above
        with cast.staff("desk", of(CHARGE)) as ctx:
            _charge(ctx, held, f"{key}:_charge")


def _the_company(
    cast: Cast,
    held: Held,
    key: str,
    contract: str,
    typed: bool,
    before_charge: Callable[[], None] | None,
) -> None:
    """What a company sets up once: books, its details, places, terms, the plan
    and the tax. A second customer takes it (``beside``)."""
    open_books_hired(cast, held, f"{key}:books")
    company_details(cast)
    with cast.acting("administrator", "admin") as ctx:
        an_area(ctx, held, key)
    with cast.acting(*HEAD) as ctx:
        _terms(ctx, held, f"{key}:_terms")
    if not typed:
        with cast.acting("products", "commercial_manager") as ctx:
            _plan(ctx, held, f"{key}:_plan")
    with cast.acting(*HEAD) as ctx:
        if contract == "postpaid":
            make(
                ctx,
                held,
                f"{key}:way_to_pay",
                "way_to_pay",
                "invoice_payment",
                given={"currency_code": "NGN"},
            )
            _in_cash(ctx, held, key)
        _tax(ctx, held, key)
    with cast.acting(*ACCOUNTANT) as ctx:
        open_account(ctx, held, "vat_due", "owed")
    with cast.acting(*HEAD) as ctx:
        book_sale_vat(ctx, held, "std", key)
    held.ids["tax_category"], held.ids["pay_amount"] = "std", TOTAL
    if before_charge is not None:
        before_charge()


def _in_cash(ctx: ListContext, held: Held, key: str) -> None:
    """A way to pay an invoice can name with no provider connected."""
    act(
        ctx,
        held,
        f"{key}:in_cash",
        "way_to_pay",
        "invoice_payment",
        "pay_in_cash",
        values={"why": "Customers pay at the desk"},
    )


def company_details(cast: Cast) -> None:
    """The Organisation page, by the first administrator, signed in at a browser:
    a version saved and published. A company that has these details already is
    left as it is."""

    def in_force() -> tuple[str, dict[str, str], str] | None:
        with cast.staff("setup", frozenset()) as ctx:
            found = legal_values(
                ctx.db, tenant_id=ctx.tenant_id, scope_type=TENANT_LEVEL
            )
        if found is None:
            return None
        return found.legal_name, dict(found.legal_address), found.tax_number

    wanted = ("Made-up Company", {"line1": "1 Made-up Road"}, "TAX-000")
    if in_force() == wanted:
        return
    record = f"/admin/settings/brand/of/{cast.organisation}"
    with browsers(cast) as another:
        mine = another()
        signs_in_as(cast, mine, ("first administrator", "staff"))
        saved = mine.send(
            mine.open("/admin/settings/brand/organisation"),
            f"{record}/versions",
            display_name=wanted[0],
            legal_name=wanted[0],
            legal_address=wanted[1]["line1"],
            tax_number=wanted[2],
            reason="Moving in",
        )
        number = re.search(r"Saved version (\d+) as a draft", saved.text)
        assert number, "the company's details were not saved"
        one = f"{record}/versions/{number.group(1)}"
        mine.send(mine.open(f"{one}/confirm"), f"{one}/publish")
    assert in_force() == wanted, "the company's details are not in force"


def company_and_area(cast: Cast, held: Held, key: str) -> None:
    """What an invoice needs beside the books, by the pages: the company's
    details, an area for the customer's address (held as "area") and, for a
    postpaid customer, how invoices are paid."""
    company_details(cast)
    if "area" not in held.ids:
        with cast.acting("administrator", "admin") as ctx:
            an_area(ctx, held, key)
    if held.ids.get("contract_type") == "postpaid":
        with cast.acting(*HEAD) as ctx:
            make(
                ctx,
                held,
                f"{key}:way_to_pay",
                "way_to_pay",
                "invoice_payment",
                given={"currency_code": "NGN"},
            )
            _in_cash(ctx, held, key)


def an_address(cast: Cast, held: Held, key: str) -> None:
    """The New address form, for a customer that a sale or a request opened."""
    with cast.acting(*_DESK) as ctx:
        run_action(
            ctx,
            ADDRESSES.declared.spec,
            "create",
            "",
            {
                "customer": held.ids["customer"],
                "use": sorted(points.by_code(points.ADDRESS_USES_POINT))[0],
                "place": held.ids["area"],
                "road": "2 Made-up Road",
                "number_on_road": "",
                "called": "",
                "how_to_find": "",
                "post_code": "",
            },
            None,
            key=key,
        )


def _tax(
    ctx, held: Held, key: str, since: str = "", *, inclusive: bool = False
) -> None:  # type: ignore[no-untyped-def]
    """VAT of 7.5% on a sale, for the category "std", each by its New form.
    ``since``: the day the rule starts; today unless said. ``inclusive``: the
    price typed already holds the VAT."""
    place, code = tax_code_for(ctx, held, f"{key}:tax", "vat", "std", "Standard", "NG")
    today = ctx.now.date().isoformat()
    make(
        ctx,
        held,
        f"{key}:rate",
        f"rate:{key}",
        "tax_rule",
        given={
            "tax_code_id": code,
            "version": "1",
            "effective_from": since or today,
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
        given={"category": "std", "starts_on": today, "tax_code_id": code},
    )
    held.ids["jurisdiction"], held.ids["tax_code"] = place, code


def _typed_invoice(cast: Cast, held: Held, key: str) -> None:
    """The invoice a receivables clerk types and issues: 100.00 and its VAT."""
    with cast.acting(*_CLERK) as ctx:
        make(
            ctx,
            held,
            f"{key}:typed",
            f"invoiced_draft:{key}",
            "invoice_draft",
            given={
                "billing_account_id": held.ids["account_of_customer"],
                "note": "",
                "invoice_date": "",
                "due_date": "",
                "series_code": "",
            },
            lines={
                "invoice_draft_line": [
                    {
                        "what_for": "service",
                        "description": "A month of service",
                        "quantity": "1",
                        "price": PRICE,
                        "price_includes_tax": "false",
                        "tax_category": "std",
                        "discount": "",
                        "period_from": "",
                        "period_to": "",
                    }
                ]
            },
        )
    with cast.acting(*_CLERK) as ctx:
        act(
            ctx,
            held,
            f"{key}:issue",
            f"invoiced_draft:{key}",
            "invoice_draft",
            "issue",
        )
