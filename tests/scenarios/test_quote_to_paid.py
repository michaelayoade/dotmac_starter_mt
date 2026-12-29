"""From a quote to a paid order: made, sent, accepted by the customer's own
one-time link, the order, the money, the invoice, and the order says it is paid.
And two links that are dead: the quote was changed after sending, or ran out.
The people hold the roles of the standard pack, so the walk shows who may.

The walk from the advert to the quote ends where this one starts. The money
comes before the invoice: an order waits for it and is only then confirmed.
The pages are not driven over HTTP: each step is what its page calls.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_billing.models import BillingAccount, BillingDocument
from dotmac_kernel import access_links, record_actions
from dotmac_kernel.branding import reset_brand_cache
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.doctype_resource import save
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_party.directory import record_own_confirmation
from dotmac_sales import billed
from dotmac_sales.models import Lead, Quote, QuoteLine, SalesOrder
from sqlalchemy import select, text, update

from tests.scenarios import ad_to_sale
from tests.scenarios.ad_to_sale import arrives, fresh
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.people import Cast, balance, sees
from tests.scenarios.selling import PRICE

_BROWSER = "walk-browser"
_CLIENT = "walk-client"


@pytest.fixture(scope="module")
def company(
    shared_world: World, database: dict[str, str]
) -> Iterator[tuple[Cast, Held]]:
    with ad_to_sale.company(shared_world, database) as made:
        yield made


@pytest.fixture
def app_address(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("BRAND_APP_URL", "https://app.example.test")
    reset_brand_cache()
    yield
    monkeypatch.undo()
    reset_brand_cache()


def _sales(cast: Cast) -> AbstractContextManager[ListContext]:
    return cast.acting("sales person", "sales")


def _accountant(cast: Cast) -> AbstractContextManager[ListContext]:
    return cast.acting("accountant", "accountant")


def _clerk(cast: Cast) -> AbstractContextManager[ListContext]:
    return cast.acting("receivables clerk", "receivables_clerk")


def _a_day_after_confirming(cast: Cast, party: UUID, email: str) -> None:
    """The customer confirmed their address, and a day has passed: a link with a
    code goes to no younger one."""
    with _sales(cast) as ctx:
        record_own_confirmation(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            party_id=party,
            channel="email",
            value=email,
        )
    with cast.admin.begin() as connection:
        connection.execute(
            text(
                "UPDATE party_contact_points"
                " SET verified_at = verified_at - interval '2 days'"
                " WHERE party_id = :party"
            ),
            {"party": party},
        )


def _sent_with_a_link(cast: Cast, held: Held) -> str:
    """A lead, a quote made and sent by sales, and the token of its link."""
    key = f"walk:{held.run}"
    email = f"walk-{held.run[:8]}@example.com"
    _, party = arrives(cast, held, email=email)
    with _sales(cast) as ctx:
        lead = UUID(held.ids["lead"])
        carry_out(ctx, Lead, "take", lead, key=f"{key}:take")
        carry_out(ctx, Lead, "contacted", lead, key=f"{key}:contacted")
    with _sales(cast) as ctx:
        make(
            ctx,
            held,
            f"{key}:quote",
            "quote",
            "quote",
            given={"lead_id": held.ids["lead"], "customer_id": "", "currency": "NGN"},
            lines={
                "quote_line": [
                    {
                        "description": "Made-up plan",
                        "quantity": "1",
                        "unit_price": PRICE,
                    }
                ]
            },
        )
    with _sales(cast) as ctx:
        carry_out(ctx, Quote, "send", UUID(held.ids["quote"]), key=f"{key}:send")
    _a_day_after_confirming(cast, party, email)
    with _sales(cast) as ctx:
        with record_actions.taking() as shown:
            act(ctx, held, f"{key}:link", "quote", "quote", "accept_link")
    return shown[0].value.split("#", 1)[1]


def _opens(cast: Cast, token: str, monkeypatch: pytest.MonkeyPatch) -> str | None:
    """Nobody is signed in: the link and the code from the e-mail. The visit, or
    None where the link gives nothing."""
    monkeypatch.setattr(access_links.secrets, "randbelow", lambda _: 123456)
    with tenant_session(cast.engine, cast.organisation) as db:
        access_links.send_code(
            db,
            tenant_id=cast.organisation,
            token=token,
            browser=_BROWSER,
            client=_CLIENT,
        )
    with tenant_session(cast.engine, cast.organisation) as db:
        return access_links.take_code(
            db,
            tenant_id=cast.organisation,
            token=token,
            browser=_BROWSER,
            code="123456",
            fact="",
            client=_CLIENT,
        )


def _customer_accepts(cast: Cast, token: str, monkeypatch: pytest.MonkeyPatch) -> None:
    visit = _opens(cast, token, monkeypatch)
    assert visit, "the code did not open the link"
    with tenant_session(cast.engine, cast.organisation) as db:
        done = access_links.act_on(
            db,
            tenant_id=cast.organisation,
            value=visit,
            visit=True,
            given={"name": "Walk Customer"},
            client=_CLIENT,
        )
    assert done is not None, "the link no longer offers the acceptance"


def _version(ctx: ListContext, item, record_id: str) -> str | None:  # type: ignore[no-untyped-def]
    """The version the record was read at, as its page sends it back."""
    said = item.kind.declared.spec.version
    return None if said is None or said.read is None else said.read(ctx, record_id)


def _order_of(ctx, held: Held) -> SalesOrder:  # type: ignore[no-untyped-def]
    return ctx.db.scalars(
        select(SalesOrder).where(SalesOrder.quote_id == UUID(held.ids["quote"]))
    ).one()


def _money(held: Held, step: str, **more: str) -> dict[str, str]:
    return {
        "order_id": held.ids["order"],
        "step": step,
        "amount": PRICE,
        "received_reference": "",
        "deposit_id": "",
        "refund_reason": "",
        "why_another": "",
        "why_after_bounce": "",
        **more,
    }


@pytest.mark.journey("J7", "P1")
def test_from_a_quote_to_a_paid_order(
    company: tuple[Cast, Held],
    app_address: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cast, setup = company
    held = fresh(setup)
    key = f"walk:{held.run}"
    with _accountant(cast) as ctx:
        cash = balance(ctx, held.ids["account:cash"])

    # made and sent by sales, accepted by the customer's link
    token = _sent_with_a_link(cast, held)
    _customer_accepts(cast, token, monkeypatch)

    # the order waits for its money, and the customer has an account
    with _sales(cast) as ctx:
        assert ctx.db.get(Quote, UUID(held.ids["quote"])).status == "accepted"
        order = _order_of(ctx, held)
        sees(ctx, "order", order.id)
        assert order.status == "waiting_payment"
        assert order.customer_ref is not None, "accepting opened no customer"
        held.ids["order"] = str(order.id)
        account = ctx.db.scalars(
            select(BillingAccount.id).where(
                BillingAccount.customer_id == UUID(str(order.customer_ref))
            )
        ).one()

    # the money, taken by hand by the receivables clerk, confirms the order
    with _clerk(cast) as ctx:
        make(
            ctx,
            held,
            f"{key}:deposit",
            "deposit",
            "order_payment",
            given=_money(held, "deposit", received_reference=f"R-{held.run[:8]}"),
        )
    cast.run_job("sales", "confirm_paid_orders")

    # invoiced by sales: the order's money pays the invoice by itself (D-604)
    with _sales(cast) as ctx:
        assert _order_of(ctx, held).status == "confirmed"
        carry_out(
            ctx, SalesOrder, "charge", UUID(held.ids["order"]), key=f"{key}:charge"
        )
    with _accountant(cast) as ctx:
        invoices = ctx.db.scalars(
            select(BillingDocument.id).where(
                BillingDocument.billing_account_id == account
            )
        ).all()
        assert len(invoices) == 1, "the order was not invoiced once"
    with _accountant(cast) as ctx:
        assert balance(ctx, held.ids["account:cash"]) - cash == Decimal(PRICE)
        assert billed._said(ctx.db, ctx.tenant_id, _order_of(ctx, held)) == "Paid"


@pytest.mark.journey("J7")
def test_a_quote_changed_after_sending_has_a_dead_link(
    company: tuple[Cast, Held],
    app_address: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cast, setup = company
    held = fresh(setup)
    key = f"walk:{held.run}"
    token = _sent_with_a_link(cast, held)
    quote = UUID(held.ids["quote"])

    with _sales(cast) as ctx:
        carry_out(ctx, Quote, "back_to_draft", quote, key=f"{key}:back")
    with _sales(cast) as ctx:
        line = str(
            ctx.db.scalars(
                select(QuoteLine.id).where(QuoteLine.quote_id == quote)
            ).one()
        )
        head = kind("quote")
        row = {
            "id": line,
            "version": _version(ctx, head.lines[0], line),
            "quantity": "2",
        }
        save(
            ctx,
            head,
            str(quote),
            {},
            {"quote_line": [row]},
            _version(ctx, head, str(quote)),
            key=f"{key}:changed",
        )
    with _sales(cast) as ctx:
        carry_out(ctx, Quote, "send", quote, key=f"{key}:send-again")

    assert _opens(cast, token, monkeypatch) is None, "the old link still opens"
    with _sales(cast) as ctx:
        assert ctx.db.get(Quote, quote).status == "sent"


@pytest.mark.journey("J7")
def test_a_quote_that_ran_out_is_not_accepted(
    company: tuple[Cast, Held],
    app_address: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cast, setup = company
    held = fresh(setup)
    token = _sent_with_a_link(cast, held)
    quote = UUID(held.ids["quote"])
    with cast.admin.begin() as connection:  # its last day has passed
        connection.execute(
            update(Quote)
            .where(Quote.id == quote)
            .values(expires_at=datetime.now(UTC) - timedelta(days=1))
        )

    visit = _opens(cast, token, monkeypatch)
    assert visit is None, "a quote past its last day still opens"
    cast.run_job("sales", "expire_quotes")
    with _sales(cast) as ctx:
        assert ctx.db.get(Quote, quote).status == "expired"
        assert not ctx.db.scalars(
            select(SalesOrder.id).where(SalesOrder.quote_id == quote)
        ).all(), "an order was made"
