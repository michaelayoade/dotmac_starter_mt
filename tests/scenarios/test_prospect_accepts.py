"""A prospect who has no sign-in accepts a quote by the link its e-mail carries,
at the address they typed themselves in the public form. A stranger gets
nowhere: not with a wrong code, not from another browser, and not by an address
that only staff typed. Written new, not run.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID

import pytest
from dotmac_kernel import access_links, page_addresses
from dotmac_kernel.outside_switches import link_switch
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_sales import accept_link
from dotmac_sales.models import Lead, Quote, SalesOrder
from dotmac_sales.public_intake import LEAD_HAND_IN
from sqlalchemy import select

from app.example import quote_link
from app.example.assembly import assembly
from tests.scenarios import ad_to_sale
from tests.scenarios.ad_to_sale import fresh, lead_of
from tests.scenarios.journey import Held, broken_off, carry_out, make
from tests.scenarios.outgoing_mail import MailServer, mail_server
from tests.scenarios.people import Cast, sees
from tests.scenarios.selling import PRICE

#: The application's own address, a stand-in: entered once per installation.
APP = "https://app.example.net"
_TOKEN = r"#([A-Za-z0-9_-]{20,})"


@pytest.fixture(scope="module")
def company(
    shared_world: World, database: dict[str, str]
) -> Iterator[tuple[Cast, Held]]:
    with ad_to_sale.company(shared_world, database) as made:
        yield made


def _quote_sent(cast: Cast, held: Held, database: dict[str, str]) -> list[str]:
    """The seller writes a quote on the lead and sends it with the link on; the
    texts of the letters that reached the lead's address."""
    key = f"walk:{held.run}"
    quote_link.install()
    access_links.check_link_purposes(assembly.modules)
    cast.switch_on(link_switch(accept_link.MAILED))
    with cast.acting("the seller", "sales") as ctx:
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
    with (
        planted(page_addresses, "typed_address", lambda db: APP),
        mail_server(cast, database) as mail,
    ):
        mail.deliver()  # what earlier steps queued
        with cast.acting("the seller", "sales") as ctx:
            carry_out(ctx, Quote, "send", UUID(held.ids["quote"]), key=f"{key}:send")
        return _letters(mail, held.ids["address"])


def _letters(mail: MailServer, address: str) -> list[str]:
    return [one.text for one in mail.deliver() if one.address == address]


def _visitor(cast: Cast) -> dict[str, object]:
    return {"tenant_id": cast.organisation, "client": "walk"}


@pytest.mark.journey("E13")
def test_a_prospect_accepts_with_no_sign_in(
    company: tuple[Cast, Held], database: dict[str, str]
) -> None:
    cast, setup = company
    held = fresh(setup)
    held.ids["address"] = f"walk-{held.run[:8]}@example.com"
    with cast.staff("form", frozenset()) as ctx:
        LEAD_HAND_IN.take(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor=uuid.uuid4(),
            submission_id=uuid.uuid4(),
            form_name="contact",
            answers={
                "name": "Walk Prospect",
                "email": held.ids["address"],
                "message": "Internet",
            },
            consent="",
            received_at=datetime.now(UTC),
        )
    with cast.acting("the seller", "sales") as ctx:
        lead = ctx.db.scalars(
            select(Lead)
            .where(Lead.tenant_id == ctx.tenant_id)
            .order_by(Lead.created_at.desc())
            .limit(1)
        ).one()
        held.ids["lead"] = str(lead.id)

    sent = _quote_sent(cast, held, database)
    tokens = [found[1] for text in sent if (found := re.search(_TOKEN, text))]
    assert len(tokens) == 1, "their own address got no link"
    token = tokens[0]

    with mail_server(cast, database) as mail:
        with tenant_session(cast.engine, cast.organisation) as db:
            access_links.send_code(db, token=token, browser="theirs", **_visitor(cast))
        codes = [
            found[1]
            for text in _letters(mail, held.ids["address"])
            if (found := re.search(r"Your code: ([0-9]{6})", text))
        ]
    assert len(codes) == 1, "no code came to their address"
    code = codes[0]
    wrong = f"{(int(code) + 1) % 10**6:06d}"
    for browser, typed in (("theirs", wrong), ("a stranger's", code)):
        with tenant_session(cast.engine, cast.organisation) as db:
            seen = access_links.take_code(
                db,
                token=token,
                browser=browser,
                code=typed,
                fact="",
                **_visitor(cast),
            )
        assert seen is None, f"opened from {browser} browser"
    with cast.acting("the seller", "sales") as ctx:
        assert ctx.db.get(Quote, UUID(held.ids["quote"])).status == "sent"

    with tenant_session(cast.engine, cast.organisation) as db:
        seen = access_links.take_code(
            db, token=token, browser="theirs", code=code, fact="", **_visitor(cast)
        )
    assert seen, "the right code does not open the quote"
    # no name typed: refused in words, and the quote stays open
    with (
        pytest.raises(access_links.LinkRefused),
        tenant_session(cast.engine, cast.organisation) as db,
    ):
        access_links.act_on(
            db, value=seen, visit=True, given={"name": " "}, **_visitor(cast)
        )
    with cast.acting("the seller", "sales") as ctx:
        assert ctx.db.get(Quote, UUID(held.ids["quote"])).status == "sent"
    # broken off after every write, the acceptance leaves nothing
    with (
        broken_off(
            access_links,
            "act_on",
            lambda args, kwargs: True,
            on=lambda args, kwargs: (args[0], kwargs["tenant_id"]),
        ),
        tenant_session(cast.engine, cast.organisation) as db,
    ):
        done = access_links.act_on(
            db,
            value=seen,
            visit=True,
            given={"name": "Walk Prospect"},
            **_visitor(cast),
        )
    assert done is not None, "the quote could not be accepted"
    # the same page sent again: the link is over, and below is still one order
    with tenant_session(cast.engine, cast.organisation) as db:
        again = access_links.act_on(
            db,
            value=seen,
            visit=True,
            given={"name": "Walk Prospect"},
            **_visitor(cast),
        )
    assert again is None, "the used link accepted once more"

    with cast.acting("the seller", "sales") as ctx:
        quote = ctx.db.get(Quote, UUID(held.ids["quote"]))
        assert quote.status == "accepted"
        assert quote.accepted_typed_name == "Walk Prospect"
        order = ctx.db.scalars(
            select(SalesOrder).where(
                SalesOrder.tenant_id == ctx.tenant_id,
                SalesOrder.quote_id == quote.id,
            )
        ).one()
        assert order.customer_ref is not None, "accepting opened no customer"
        sees(ctx, "order", order.id)


@pytest.mark.journey("E13")
def test_an_address_only_staff_typed_gets_no_link(
    company: tuple[Cast, Held], database: dict[str, str]
) -> None:
    """A telephone enquiry: the address was typed for them, so nothing shows it
    is theirs, and the quote's e-mail goes without a link."""
    cast, setup = company
    held = fresh(setup)
    held.ids["address"] = f"call-{held.run[:8]}@example.com"
    with cast.acting("the seller", "sales") as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:enquiry",
            "enquiry",
            "lead_enquiry",
            given={
                "name": "Walk Caller",
                "phone": f"0800{int(held.run[:6], 16):08d}"[:11],
                "email": held.ids["address"],
                "source_kind": "phone",
                "source_ref": "",
                "conversation_ref": "",
            },
        )
        held.ids["lead"] = str(lead_of(ctx, held)[0])

    sent = _quote_sent(cast, held, database)
    assert sent, "the quote did not go out"
    assert not any(re.search(_TOKEN, text) for text in sent), "a link was mailed"
