"""A campaign from audience to result: two people ask through the form, one
agrees to hear from us; the campaign takes only that one, sends, they stop it by
their link, and the next campaign finds nobody. The mail provider says later
that the letter arrived, and the campaign hears it.

The company opens a public form, so the mailing's ``{link}`` leads somewhere,
and whoever comes back through it is counted for the campaign. The sender is a
person hired with the pack's commercial manager role, so the job asks the
database for their right. The channel is the e-mail connection, chosen as the
page's list offers it. The mail server is made up; the reader's stop is
pressed on the public page; their hand-in through the link is the form page's
command, given the code the link carried.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from dotmac_campaigns import sending
from dotmac_campaigns.marketing_results import results
from dotmac_campaigns.models import (
    Campaign,
    CampaignDeliveryIntent,
    CampaignRecipient,
    CampaignRecipientStep,
)
from dotmac_forms.contracts import (
    FieldDefinition,
    FieldType,
    FormDefinition,
    SectionDefinition,
)
from dotmac_forms.service import (
    add_field,
    add_section,
    create_draft_version,
    create_form,
    publish_version,
)
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.kind_conformance import World
from dotmac_sales.models import LeadEnquiry
from dotmac_sales.public_intake import LEAD_HAND_IN
from dotmac_template_studio import service as templates
from sqlalchemy import select

from tests.scenarios.ad_to_sale import lead_of
from tests.scenarios.browser import browsers, said
from tests.scenarios.journey import Held, Missing, carry_out, gap, make
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast
from tests.scenarios.roles import CAMPAIGNER, ENQUIRIES

_MARKETER = CAMPAIGNER | {
    "campaigns.marketing_campaign.read",
    "campaigns.marketing_campaign.change",
    "campaigns.marketing_campaign.money",
}


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J5")
@pytest.mark.journey("J58")
@pytest.mark.journey("P2", part=True)
def test_a_campaign_reaches_who_agreed_and_stops_when_asked(
    cast: Cast, database: dict[str, str]
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    agreed = f"yes-{held.run[:8]}@example.com"
    did_not = f"no-{held.run[:8]}@example.com"
    for address, consent in ((agreed, "Yes, write to me"), (did_not, "")):
        with cast.staff("form", frozenset()) as ctx:
            LEAD_HAND_IN.take(
                ctx.db,
                tenant_id=ctx.tenant_id,
                actor=UUID(ctx.actor_id),
                submission_id=uuid4(),
                form_name="contact",
                answers={"name": "Walk Reader", "email": address, "message": "Hi"},
                consent=consent,
                received_at=ctx.now,
            )

    with cast.staff("publisher", frozenset()) as ctx:
        _public_form(ctx, held)
    with cast.staff("publisher", frozenset({"forms.public.open"})) as ctx:
        make(
            ctx,
            held,
            f"{key}:opening",
            "opening",
            "form_opening",
            given={
                "form": held.ids["form"],
                "consent_text": "Yes, write to me",
                "target": "lead",
            },
        )

    slug = f"walk-{held.run[:8]}"
    with cast.staff("campaigner", CAMPAIGNER) as ctx:
        text = templates.create_template(
            ctx.db,
            ctx.tenant_id,
            slug=slug,
            channel="email",
            context=sending.MESSAGES["email"].code,
            name="Walk news",
        )
        version = templates.create_version(
            ctx.db, ctx.tenant_id, text.id, subject="News", body="Made-up news {link}"
        )
        templates.publish_version(ctx.db, ctx.tenant_id, text.id, version.version)

    # the campaign the first mailing is part of, with what it may cost
    with cast.staff("campaigner", _MARKETER) as ctx:
        make(
            ctx,
            held,
            f"{key}:over",
            "over",
            "marketing_campaign",
            given={
                "code": slug,
                "name": "Walk drive",
                "budget_currency": "NGN",
                "budget_amount": "1000",
            },
        )

    # the channel chosen is a connection that is set up, never a typed list
    with mail_server(cast, database, reports=True) as mail:

        def campaign(name: str, **more: str) -> UUID:
            with cast.staff("campaigner", _MARKETER) as ctx:
                make(
                    ctx,
                    held,
                    f"{key}:{name}",
                    name,
                    "campaign",
                    given={
                        "code": f"{name}-{held.run[:8]}",
                        "name": "Walk campaign",
                        "purpose": "marketing",
                        "message_channel": str(mail.connection),
                        "template": slug,
                        **more,
                    },
                )
            return UUID(held.ids[name])

        def press(record: UUID, action: str) -> None:
            with cast.acting("marketer", "commercial_manager") as ctx:
                carry_out(ctx, Campaign, action, record, key=f"{key}:{record}:{action}")

        # 1. audience: only who agreed
        first = campaign("first", marketing_campaign_id=held.ids["over"])
        press(first, "choose")
        with cast.staff("campaigner", CAMPAIGNER) as ctx:
            chosen = ctx.db.scalars(
                select(CampaignRecipient.address).where(
                    CampaignRecipient.campaign_id == first
                )
            ).all()
            assert chosen == [agreed], "the audience is not who agreed"

        # 2. sent, by the job, as the person who pressed send, and by e-mail
        press(first, "send_now")
        with cast.staff("job", frozenset()) as ctx:
            sending.send_due(
                ctx.db, ctx.tenant_id, datetime.now(UTC) + timedelta(minutes=1)
            )
        letters = [one for one in mail.deliver() if one.address == agreed]
        assert len(letters) == 1, "one letter to who agreed"

        # the step is done once the message is taken ...
        with cast.staff("job", frozenset()) as ctx:
            sending.record_outcomes(ctx.db, ctx.tenant_id, datetime.now(UTC))
        # ... and what the provider says later still reaches it
        mail.says("delivered", letters[0].reference)
        mail.heard()
        with cast.staff("job", frozenset()) as ctx:
            sending.record_outcomes(ctx.db, ctx.tenant_id, datetime.now(UTC))
            steps = ctx.db.scalars(
                select(CampaignRecipientStep.delivery_state).where(
                    CampaignRecipientStep.tenant_id == ctx.tenant_id
                )
            ).all()
            assert steps == ["delivered"], "the campaign never hears it arrived"

        stop = re.search(r"/campaign-mail#([^\s\"<]+)", letters[0].text)
        assert stop and f"?c={slug}" in letters[0].text, "no stop link or no own link"
        with cast.staff("campaigner", CAMPAIGNER) as ctx:
            handed = ctx.db.scalars(
                select(CampaignDeliveryIntent).where(
                    CampaignDeliveryIntent.tenant_id == ctx.tenant_id
                )
            ).all()
            assert len(handed) == 1, "one message"

        # 3. the reader comes back through the link and hands the form in
        hand_in = uuid4()
        with cast.staff("form", frozenset()) as ctx:
            LEAD_HAND_IN.take(
                ctx.db,
                tenant_id=ctx.tenant_id,
                actor=UUID(ctx.actor_id),
                submission_id=hand_in,
                form_name="contact",
                answers={
                    "name": "Walk Reader",
                    "email": agreed,
                    "message": "Tell me more",
                    "campaign_code": slug,
                },
                consent="Yes, write to me",
                received_at=ctx.now,
            )
        held.ids["enquiry"] = str(hand_in)
        with cast.staff("sales", ENQUIRIES) as ctx:
            lead_of(ctx, held)
            kept = ctx.db.get(LeadEnquiry, hand_in)
            assert str(kept.campaign_id) == held.ids["over"], "not counted for it"

        # 4. the reader stops it on the public page of their message's link
        with browsers(cast) as another:
            reader = another()
            page = reader.open("/campaign-mail")
            asking = reader.send(page, "/campaign-mail/open", code=stop.group(1))
            assert asking.status_code == 200, "the link finds nobody"
            told = reader.send(asking, "/campaign-mail/stop", code=stop.group(1))
            assert said(told, "You will not get these any more."), "not stopped"

        # the campaign over it counts what its mailing sent
        over = UUID(held.ids["over"])
        with cast.staff("campaigner", _MARKETER) as ctx:
            row = results(ctx.db, ctx.tenant_id, {over: slug}, _MARKETER.__contains__)
            assert row[over]["mailings_sent"] == "1", "the mailing is not counted"

        # at the end: the next campaign finds nobody to write to
        second = campaign("second")
        with pytest.raises(ActionRefused):
            press(second, "choose")

    raise Missing(
        "a campaign, not fully played:\n"
        + "\n".join(
            (
                gap(
                    "inbox",
                    "later: no e-mail reply comes in",
                ),
                gap(
                    "messaging",
                    "later: 'seen' is kept as delivered and a click per person is "
                    "not recorded; opens and clicks are not taken from the mail "
                    "provider",
                ),
                gap(
                    "campaigns",
                    "later: a provider's 'delivered' for a text or WhatsApp "
                    "mailing is not walked",
                ),
                gap(
                    "messaging",
                    "later: a reply by text message does not come in: the "
                    "text connector only sends",
                ),
            )
        )
    )


def _public_form(ctx, held: Held) -> None:  # type: ignore[no-untyped-def]
    """A published one-field form, by the forms commands."""
    base = {"tenant_id": ctx.tenant_id}
    form = create_form(
        ctx.db,
        **base,
        definition=FormDefinition(name=f"Contact {held.run[:8]}", form_type="contact"),
        created_at=ctx.now,
    )
    version = create_draft_version(ctx.db, **base, form_id=form.id, created_at=ctx.now)
    section = add_section(
        ctx.db,
        **base,
        version_id=version.id,
        definition=SectionDefinition(key="you", title="You", position=0),
    )
    add_field(
        ctx.db,
        **base,
        version_id=version.id,
        definition=FieldDefinition(
            section_id=section.id,
            key="email",
            label="E-mail",
            field_type=FieldType.EMAIL,
            position=0,
        ),
    )
    publish_version(ctx.db, **base, version_id=version.id, published_at=ctx.now)
    held.ids["form"] = str(form.id)
