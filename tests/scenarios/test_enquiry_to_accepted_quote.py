"""The first half of the road from an advert to a customer: the enquiry, what
was said about how they heard of us, the lead, and the quote they accept.

From the accepted quote on (order, payment, signing, installation) is played by
the walks of the second half.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_party.directory import mark_claimed
from dotmac_referrals.models import Referral
from dotmac_sales import intake
from dotmac_sales.models import Lead, LeadEnquiry, Quote
from sqlalchemy import select

from tests.scenarios import ad_to_sale
from tests.scenarios.ad_to_sale import arrives, fresh, lead_of
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast, sees
from tests.scenarios.roles import ENQUIRIES, REFERRAL_DESK, SALES
from tests.scenarios.selling import PRICE

SOURCES = frozenset({"sales.lead_source.read", "sales.lead_source.change"})


@pytest.fixture(scope="module")
def company(
    shared_world: World, database: dict[str, str]
) -> Iterator[tuple[Cast, Held]]:
    with ad_to_sale.company(shared_world, database) as made:
        yield made


def _called(cast: Cast, held: Held, **said: str) -> tuple[UUID, UUID]:
    """Staff keep a phone enquiry: the lead and the person."""
    with cast.staff("sales", ENQUIRIES) as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:enquiry",
            "enquiry",
            "lead_enquiry",
            given={
                "name": "Walk Caller",
                "phone": f"0800{int(held.run[:6], 16):08d}"[:11],
                "email": f"call-{held.run[:8]}@example.com",
                "source_kind": "phone",
                "source_ref": "",
                "conversation_ref": "",
                **said,
            },
        )
        return lead_of(ctx, held)


def _accepted(cast: Cast, held: Held) -> None:
    key = f"walk:{held.run}"
    with cast.staff("enquiries", ENQUIRIES) as ctx:
        carry_out(
            ctx, Lead, "contacted", UUID(held.ids["lead"]), key=f"{key}:contacted"
        )
    with cast.staff("sales", SALES) as ctx:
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
    quote = UUID(held.ids["quote"])
    with cast.staff("sales", SALES) as ctx:
        carry_out(ctx, Quote, "send", quote, key=f"{key}:send")
    with cast.staff("sales", SALES) as ctx:
        carry_out(
            ctx,
            Quote,
            "accept",
            quote,
            key=f"{key}:accept",
            values={"how_agreed": "phone", "somebody_else": "true"},
        )
    with cast.staff("sales", SALES) as ctx:
        assert ctx.db.get(Quote, quote).status == "accepted"


def _referred(cast: Cast, person: UUID) -> list[str]:
    with cast.staff("referral desk", REFERRAL_DESK) as ctx:
        return [
            row.source_owner
            for row in ctx.db.scalars(
                select(Referral).where(Referral.referred_subject_ref == str(person))
            )
        ]


@pytest.mark.journey("J6", "J7", "P1")
@pytest.mark.journey("J9")
def test_a_caller_who_says_how_they_heard(company: tuple[Cast, Held]) -> None:
    cast, setup = company
    held = fresh(setup)
    key = f"walk:{held.run}"
    code = f"C{held.run[:8]}".upper()
    referrer = cast.person("referrer")
    with cast.staff("referral desk", REFERRAL_DESK) as ctx:
        make(
            ctx,
            held,
            f"{key}:programme",
            "programme",
            "referral_programme",
            given={"code": f"C-{held.run[:8]}", "name": "Walk programme"},
        )
    with cast.acting("administrator", "admin") as ctx:
        make(
            ctx,
            held,
            f"{key}:code",
            "code",
            "referral_code",
            given={
                "programme_id": held.ids["programme"],
                "referrer": str(referrer),
                "code": code,
                "expires_at": (ctx.now + timedelta(days=30)).isoformat(),
            },
        )
    with cast.staff("sales setup", SOURCES) as ctx:
        make(
            ctx,
            held,
            f"{key}:source",
            "source",
            "lead_source",
            given={"name": f"Radio {held.run[:8]}", "ends_on": ""},
        )
    lead, person = _called(
        cast, held, heard_source_id=held.ids["source"], referral_code=code
    )
    with cast.staff("sales", ENQUIRIES) as ctx:
        assert ctx.db.get(Lead, lead).source == f"Radio {held.run[:8]}"
    assert _referred(cast, person) == ["sales.public_form"]
    _accepted(cast, held)


@pytest.mark.journey("J9", "P1")
def test_a_code_nobody_has(company: tuple[Cast, Held]) -> None:
    cast, setup = company
    held = fresh(setup)
    _, person = _called(cast, held, referral_code=f"NO{held.run[:8]}")
    enquiry = UUID(held.ids["enquiry"])
    with cast.staff("sales", ENQUIRIES) as ctx:
        sees(ctx, "lead_enquiry", enquiry)
        scope = SimpleNamespace(tenant_id=ctx.tenant_id)
        said = intake._referral_note(ctx.db, scope, [enquiry], None)
        assert said == {enquiry: "Referral code not known"}
    assert _referred(cast, person) == []


@pytest.mark.journey("P1")
def test_a_claimed_address_joins_no_lead_by_itself(
    company: tuple[Cast, Held],
) -> None:
    cast, setup = company
    held = fresh(setup)
    first, claimant = arrives(cast, held, method="lead_form", source_kind="meta")
    with cast.staff("sales", ENQUIRIES) as ctx:
        mark_claimed(ctx.db, ctx.tenant_id, claimant)
    second, person = arrives(cast, held, method="lead_form", source_kind="meta")
    assert second != first and person != claimant, "joined on a claimed address"
    with cast.acting("seller", "sales") as ctx:
        row = ctx.db.get(LeadEnquiry, UUID(held.ids["enquiry"]))
        assert row.lead_id == second
        carry_out(
            ctx,
            Lead,
            "same_person",
            second,
            key=f"walk:{held.run}:same",
            values={"who": str(claimant)},
        )
    with cast.staff("sales", ENQUIRIES) as ctx:
        assert ctx.db.get(Lead, second).party_id == claimant
