"""A customer with no sign-in pays an invoice from the link sent to them: staff
send it, the visitor gives an address and is taken to the provider's page, and
the payment is booked as any online payment. The receipt is then sent.

The application's own address is a stand-in: it is entered once per
installation. By the role pack no role holds the right to make a pay link, so
the desk here holds it by itself. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from dotmac_billing.models import BillingDocument, ConfirmedSettlement
from dotmac_kernel import access_links
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_money_flows import pay_link
from dotmac_payments.models import PaymentAsk
from dotmac_template_studio.models import NoticeMessage
from sqlalchemy import func, select

from app.example.assembly import assembly
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast
from tests.scenarios.roles import FINANCE
from tests.scenarios.test_online_payment import PAGE, paid_online
from tests.scenarios.test_online_payment import cast as online_cast
from tests.scenarios.test_transfer_proof import invoice_of

#: The fixture of the online payment walk: it seals what the provider sends.
cast = online_cast

DESK = frozenset(
    {"billing.invoice.read", "billing.invoice.issue", "billing.pay_link.make"}
)
PAYER = "payer@example.com"


def _address(db: object, tenant_id: object, path: str) -> str:
    return "https://app.example.net" + path


def _by_link(
    cast: Cast, held: Held, key: str, send: Callable[[ListContext], None]
) -> str:
    made: list[str] = []
    keep = access_links.make_link

    def kept(db, **said):  # type: ignore[no-untyped-def]
        made.append(keep(db, **said))
        return made[-1]

    # making a link asks the person's own grant
    cast.hired("link desk", "receivables_clerk")
    with (
        planted(pay_link, "make_link", kept),
        cast.staff("link desk", DESK) as ctx,
    ):
        carry_out(
            ctx,
            BillingDocument,
            "pay_link",
            invoice_of(ctx, held),
            key=f"{key}:link",
        )
    token = made[-1].partition("#")[2]

    def press() -> object:
        with tenant_session(cast.engine, cast.organisation) as db:
            done = access_links.act_on(
                db,
                tenant_id=cast.organisation,
                value=token,
                visit=False,
                given={"email": PAYER},
                client="walk",
            )
        assert done is not None, "the link does not open"
        return done[1]

    assert press().again, "the payment is not being prepared"  # type: ignore[attr-defined]
    with cast.staff("finance", FINANCE) as ctx:
        send(ctx)
    assert press().go_to == PAGE  # type: ignore[attr-defined]
    with cast.staff("finance", FINANCE) as ctx:
        return str(ctx.db.scalars(select(PaymentAsk)).one().reference)


@pytest.mark.journey("J34")
def test_an_invoice_is_paid_from_its_link(cast: Cast) -> None:
    # what starting the application installs: the link purposes of its modules
    access_links.check_link_purposes(assembly.modules)
    with planted(pay_link, "outside_address", _address):
        paid_online(cast, _by_link)
    with cast.staff("desk", DESK | {"billing.payment.read"}) as ctx:
        settlement = ctx.db.scalars(select(ConfirmedSettlement.id)).one()
    for step in ("pdf", "send"):
        with cast.staff("desk", DESK | {"billing.payment.read"}) as ctx:
            carry_out(
                ctx,
                ConfirmedSettlement,
                step,
                settlement,
                key=f"walk:receipt:{step}",
            )
    with cast.staff("desk", DESK) as ctx:
        told = ctx.db.scalar(
            select(func.count())
            .select_from(NoticeMessage)
            .where(
                NoticeMessage.tenant_id == ctx.tenant_id,
                NoticeMessage.notice_code == "billing.receipt_sent",
            )
        )
        assert told == 1, "the receipt is not sent"
