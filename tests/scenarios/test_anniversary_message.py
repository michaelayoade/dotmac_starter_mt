"""A message on each person's own date: who became a customer and said yes to
our offers is written to a year later, by the mailing planned for that date.

The year is passed by running the daily job with a later moment. The sender is a
hired commercial manager, whose right the product asks again; no mail leaves.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from dotmac_campaigns import repeating, sending
from dotmac_campaigns.models import Campaign, CampaignDeliveryIntent
from dotmac_kernel.testing.kind_conformance import World
from dotmac_sales.public_intake import LEAD_HAND_IN
from dotmac_template_studio import service as templates
from sqlalchemy import select

from tests.scenarios import ad_to_sale
from tests.scenarios.ad_to_sale import fresh, lead_of, to_money
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast
from tests.scenarios.roles import ENQUIRIES

#: Hired: the sender's rights are asked again when the mail goes.
SENDER = ("campaigner", "commercial_manager")


@pytest.fixture(scope="module")
def company(
    shared_world: World, database: dict[str, str]
) -> Iterator[tuple[Cast, Held]]:
    with ad_to_sale.company(shared_world, database) as made:
        yield made


def _a_year_on(moment: datetime) -> datetime:
    try:
        return moment.replace(year=moment.year + 1)
    except ValueError:  # 29 February
        return moment.replace(year=moment.year + 1, day=28)


@pytest.mark.journey("P9", part=True)
def test_a_customer_is_written_to_a_year_on(
    company: tuple[Cast, Held], database: dict[str, str]
) -> None:
    cast, setup = company
    held = fresh(setup)
    submission = UUID(int=int(held.run, 16))
    with cast.staff("form", frozenset()) as ctx:
        LEAD_HAND_IN.take(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor=UUID(ctx.actor_id),
            submission_id=submission,
            form_name="contact",
            answers={
                "name": "Walk Yearly",
                "email": f"yearly-{held.run[:8]}@example.com",
                "message": "Internet",
            },
            consent="Yes, write to me",
            received_at=ctx.now,
        )
    held.ids["enquiry"] = str(submission)
    with cast.staff("sales", ENQUIRIES) as ctx:
        lead_of(ctx, held)
    to_money(cast, held)

    # the channel chosen is a connection that is set up, never a typed list
    with mail_server(cast, database) as mail:
        slug = f"year-{held.run[:8]}"
        with cast.acting(*SENDER) as ctx:
            text = templates.create_template(
                ctx.db,
                ctx.tenant_id,
                slug=slug,
                channel="email",
                context=sending.MESSAGES["email"].code,
                name="A year with us",
            )
            version = templates.create_version(
                ctx.db, ctx.tenant_id, text.id, subject="A year", body="Made-up thanks"
            )
            templates.publish_version(ctx.db, ctx.tenant_id, text.id, version.version)
            make(
                ctx,
                held,
                f"walk:{held.run}:mailing",
                "mailing",
                "campaign",
                given={
                    "code": slug,
                    "name": "A year with us",
                    "purpose": "marketing",
                    "message_channel": str(mail.connection),
                    "template": slug,
                    "date_of": "customer_since",
                    "send_clock": "00:00",
                    "zone": "UTC",
                },
            )
        mailing = UUID(held.ids["mailing"])

        later = _a_year_on(datetime.now(UTC)) + timedelta(minutes=1)
        with cast.acting(*SENDER) as ctx:
            carry_out(ctx, Campaign, "plan", mailing, key=f"{uuid4()}")
        with cast.staff("job", frozenset()) as ctx:
            assert repeating.repeat_due(ctx.db, ctx.tenant_id, later) >= 1
            sending.send_due(ctx.db, ctx.tenant_id, later + timedelta(minutes=1))

        with cast.acting(*SENDER) as ctx:
            made = ctx.db.scalars(
                select(Campaign.id).where(Campaign.repeated_from == mailing)
            ).one()
            bodies = ctx.db.scalars(
                select(CampaignDeliveryIntent.rendered_body).where(
                    CampaignDeliveryIntent.tenant_id == ctx.tenant_id,
                    CampaignDeliveryIntent.campaign_id == made,
                )
            ).all()
        assert bodies == [
            "Made-up thanks"
        ], "the person was not written to on their date"
