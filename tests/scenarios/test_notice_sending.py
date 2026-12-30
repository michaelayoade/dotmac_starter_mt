"""Sending a notice: the office writes it and tries it on their own address, a
mailing to who agreed waits for its sending hours, as does a later message that
falls due after they closed (the mailing's page counts it waiting), one the mail
server turns down is seen on the Messages page and sent again, and one each goes by text
message and by WhatsApp to whoever ticked that box on the public form and pressed
the link sent there. A question written back by WhatsApp becomes a lead from the
inbox, counted for the mailing's campaign. By text message nothing comes back:
the text connector only sends.

A yes the person wrote by WhatsApp is recorded by customer service on the
enquiry's page. That walk presses a form with hidden values: it needs the
browser that sends what a drawn form holds (`browser_forms`).

Pages: template and versions are pressed in a browser by somebody signed in with
the pack's administrator role; the mailing and its steps by the commercial
manager; "Send again" by the administrator.

Stand-ins, under the real connectors: the mail server (`outgoing_mail`), the text
provider and WhatsApp below. Assumed of WhatsApp: its templates are read as
"data" with name, language, status and components, and a message it takes is
answered 200 with "messages" and an id. Assumed of the text provider: a message
it takes is answered 201 with an identifier and "queued", as its interface
documents; no delivery report is read here, because the connector reads none.

Written new, not run.
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qsl
from uuid import UUID, uuid4

import httpx
import pytest
from dotmac_campaigns import sending
from dotmac_campaigns.models import Campaign, CampaignRecipient
from dotmac_connector_twilio.plugin import TwilioConnector
from dotmac_connector_whatsapp.plugin import WhatsAppConnector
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
from dotmac_inbox.screens.receive import receive
from dotmac_kernel.branding import reset_brand_cache
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.kind_conformance import World
from dotmac_sales.models import LeadEnquiry
from dotmac_sales.public_intake import LEAD_HAND_IN
from dotmac_sales.settings import ASK_TO_CONFIRM_YES
from dotmac_template_studio import service as templates
from dotmac_template_studio.lists import ALL_LIST, AllReader
from dotmac_template_studio.models import NoticeMessage
from dotmac_template_studio.template_list import LIST as TEMPLATES
from sqlalchemy import select

from tests.scenarios.browser import Browser, browsers, said
from tests.scenarios.connection_page import added_on_page, sends_everything
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast, reached_at, sees
from tests.scenarios.queued import run_queued
from tests.scenarios.staff_browser import signs_in

MARKETER = ("marketer", "commercial_manager")
_WORD = "made-up-" + "value"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture
def own_address(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("BRAND_APP_URL", "https://walk.example.org")
    reset_brand_cache()
    yield
    reset_brand_cache()


def _number(held: Held) -> str:
    """A phone number of this walk's own: the walks of this file share a
    company, and another's yes, stop or enquiry is not this one's."""
    return f"+23480{int(held.run[:8], 16) % 10**8:08d}"


def _agrees(cast: Cast, **reach: str) -> None:
    """Somebody asks through the public lead form and agrees to hear from us."""
    with cast.staff("form", frozenset()) as ctx:
        LEAD_HAND_IN.take(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor=UUID(ctx.actor_id),
            submission_id=uuid4(),
            form_name="contact",
            answers={"name": "Walk Reader", "message": "Hi", **reach},
            consent="Yes, write to me",
            received_at=ctx.now,
        )


def _lead_form(cast: Cast, held: Held) -> str:
    """A form with a name and a phone number, opened for leads, by a company that
    asks to confirm a yes. Returns its public address."""
    cast.switch_on(ASK_TO_CONFIRM_YES)
    with cast.staff("publisher", frozenset({"forms.public.open"})) as ctx:
        base = {"tenant_id": ctx.tenant_id}
        form = create_form(
            ctx.db,
            **base,
            definition=FormDefinition(
                name=f"Call me {held.run[:8]}", form_type="contact"
            ),
            created_at=ctx.now,
        )
        version = create_draft_version(
            ctx.db, **base, form_id=form.id, created_at=ctx.now
        )
        section = add_section(
            ctx.db,
            **base,
            version_id=version.id,
            definition=SectionDefinition(key="you", title="You", position=0),
        )
        for position, (key, label) in enumerate(
            (("name", "Name"), ("phone", "Phone number"))
        ):
            add_field(
                ctx.db,
                **base,
                version_id=version.id,
                definition=FieldDefinition(
                    section_id=section.id,
                    key=key,
                    label=label,
                    field_type=FieldType.TEXT,
                    position=position,
                ),
            )
        publish_version(ctx.db, **base, version_id=version.id, published_at=ctx.now)
        make(
            ctx,
            held,
            f"walk:{held.run}:opening",
            "opening",
            "form_opening",
            given={
                "form": str(form.id),
                "target": "lead",
                "consent_text": "Yes, send me offers",
            },
        )
    return f"/public-form/{held.ids['opening']}"


def _ticks_on_the_form(
    cast: Cast, path: str, channel: str, number: str, *, ticked: bool = True
) -> None:
    """A visitor fills in the form, which offers a box for ``channel``, and ticks
    it unless told not to."""
    with browsers(cast) as another:
        visitor = another()
        page = visitor.open(path)
        drawn = re.findall(r'name="_agree_(\w+)"', page.text)
        assert channel in drawn, f"boxes offered: {drawn}"
        assert not re.search(r'name="_agree_\w+"[^>]*checked', page.text)
        key = re.search(r'name="submission_key" value="([^"]+)"', page.text)
        assert key, "the form has no key"
        told = visitor.send(
            page,
            path,
            submission_key=key.group(1),
            name="Walk Reader",
            phone=number,
            **({f"_agree_{channel}": "true"} if ticked else {}),
        )
        assert said(told, "Thank you."), "the form was not taken"


def _presses_the_link(cast: Cast, message: str) -> None:
    """The owner of the number opens the link of the message and presses."""
    found = re.search(r"https://walk\.example\.org/link/show#([\w.-]+)", message)
    assert found, f"no link to confirm with: {message}"
    with browsers(cast) as another:
        reader = another()
        page = reader.send(
            reader.open("/link/show"), "/link/show", token=found.group(1)
        )
        done = reader.send(page, "/link/act", token=found.group(1))
        assert said(done, "Thank you. Your yes is noted."), "the yes was not taken"


def _chosen(cast: Cast, mailing: UUID) -> list[str]:
    with cast.acting(*MARKETER) as ctx:
        return list(
            ctx.db.scalars(
                select(CampaignRecipient.address).where(
                    CampaignRecipient.campaign_id == mailing
                )
            )
        )


def _not_chosen(cast: Cast, held: Held, mailing: UUID, number: str, key: str) -> None:
    """ "Choose" leaves this number out. Where nobody else of the company said
    yes to the channel, the press is refused for want of anybody."""
    try:
        with cast.acting(*MARKETER) as ctx:
            carry_out(ctx, Campaign, "choose", mailing, key=f"walk:{held.run}:{key}")
    except ActionRefused as refused:
        assert "campaigns.nobody" in str(refused), refused
    assert number not in _chosen(cast, mailing), "chosen without this yes"


@contextmanager
def _office(cast: Cast, held: Held) -> Iterator[tuple[str, Browser]]:
    """The administrator, signed in at a browser."""
    name = f"office {held.run[:8]}"
    with browsers(cast) as another:
        browser = another()
        signs_in(cast, held, browser, name, "admin")
        yield name, browser


def _written(
    cast: Cast,
    held: Held,
    office: tuple[str, Browser],
    channel: str,
    subject: str,
    body: str,
    which: str = "",
) -> tuple[str, str]:
    """A new template on the Templates page, a version of it saved and published
    on its own page. ``(code, the template's page)``."""
    name, browser = office
    code = f"walk-{channel}{which}-{held.run[:8]}"
    with cast.acting(name, "admin") as ctx:
        run_action(
            ctx,
            TEMPLATES,
            "new",
            "",
            {
                "context": sending.MESSAGES[channel].code,
                "code": code,
                "template_name": "Walk news",
                "channel": channel,
            },
            None,
            key=f"walk:{held.run}:template:{channel}{which}",
        )
        made = templates.get_by_slug(ctx.db, ctx.tenant_id, code, channel).id
    page = f"/admin/templates/{made}"
    saved = browser.send(
        browser.open(page),
        f"{page}/versions",
        subject=subject,
        body=body,
        html_body="",
        layout_slug="",
    )
    assert said(saved, "Saved version 1 as a draft."), "the version was not saved"
    asked = browser.open(f"{page}/versions/1/confirm")
    seen = re.search(r'name="seen" value="([^"]*)"', asked.text)
    assert seen, "nothing to compare before publishing"
    published = browser.send(
        asked,
        f"{page}/versions/1/publish",
        confirm="yes",
        seen=html.unescape(seen.group(1)),
    )
    assert published.status_code == 200, "not published"
    return code, page


def _mailing(cast: Cast, held: Held, name: str, **given: str) -> UUID:
    with cast.acting(*MARKETER) as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:{name}",
            name,
            "campaign",
            given={
                "code": f"{name}-{held.run[:8]}",
                "name": "Walk notice",
                "purpose": "marketing",
                **given,
            },
        )
    return UUID(held.ids[name])


def _press(cast: Cast, held: Held, record: UUID, action: str) -> None:
    with cast.acting(*MARKETER) as ctx:
        carry_out(
            ctx, Campaign, action, record, key=f"walk:{held.run}:{record}:{action}"
        )


def _due(cast: Cast, at: datetime) -> None:
    """The sending job, as it would run at ``at``."""
    with cast.staff("job", frozenset()) as ctx:
        sending.record_outcomes(ctx.db, ctx.tenant_id, at)
        sending.send_due(ctx.db, ctx.tenant_id, at)


@pytest.mark.journey("J57")
def test_a_notice_is_tried_waits_for_its_hours_and_is_sent_again(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    held = Held()
    reader = f"yes-{held.run[:8]}@example.com"
    _agrees(cast, email=reader)

    with mail_server(cast, database) as mail, _office(cast, held) as office:
        code, page = _written(cast, held, office, "email", "News", "Made-up news")

        # a test send goes to the person who presses it and nobody else
        name, browser = office
        told = browser.send(
            browser.open(f"{page}/versions/1"), f"{page}/versions/1/test-send"
        )
        assert said(told, "A test message was sent to your own address.")
        with cast.acting(name, "admin") as ctx:
            own = reached_at(ctx, cast.person(name))
        tried = [one for one in mail.deliver() if one.subject == "News"]
        assert [one.address for one in tried] == [own], "not to themselves only"

        # sending hours that are not now: it waits, then leaves when they open
        now = datetime.now(UTC)
        opens = now + timedelta(hours=2)
        first = _mailing(
            cast,
            held,
            "first",
            message_channel=str(mail.connection),
            template=code,
            zone="UTC",
            window_from=opens.strftime("%H:%M"),
            window_to=(now + timedelta(hours=3)).strftime("%H:%M"),
        )
        _press(cast, held, first, "choose")
        _press(cast, held, first, "send_now")
        _due(cast, datetime.now(UTC) + timedelta(minutes=1))
        waiting = [one for one in mail.deliver() if one.address == reader]
        assert not waiting, "sent outside its hours"

        mail.refuse(reader)
        _due(cast, opens + timedelta(minutes=2))
        refused = [one for one in mail.deliver(refused=1) if one.address == reader]
        assert not refused, "a refused message arrived"

        # the Messages page shows it as not reached, and it is sent again
        message, state = _the_message(cast, name, "email")
        assert state == "failed", f"not shown as not reached: {state}"
        with cast.acting(name, "admin") as ctx:
            run_action(
                ctx,
                ALL_LIST,
                "send_again",
                message,
                {},
                ALL_LIST.version.read(ctx, message),
                key=f"walk:{held.run}:again",
            )
        arrived = [one for one in mail.deliver() if one.address == reader]
        assert [one.subject for one in arrived] == ["News"], "not sent again once"
        assert _the_message(cast, name, "email")[1] != "failed"


def _the_message(cast: Cast, name: str, channel: str) -> tuple[str, str]:
    """The one campaign message on the Messages page: ``(id, state)``."""
    with cast.acting(name, "admin") as ctx:
        found = str(
            ctx.db.scalars(
                select(NoticeMessage.id).where(
                    NoticeMessage.tenant_id == ctx.tenant_id,
                    NoticeMessage.notice_code == sending.MESSAGES[channel].code,
                )
            ).one()
        )
        row = AllReader().records(ctx, [found])[found]
    return found, str(row["state_code"])


@pytest.mark.journey("J57")
def test_a_notice_goes_by_text_message(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    held = Held()
    number = _number(held)
    form = _lead_form(cast, held)
    taken: list[dict[str, str]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "api.twilio.com", request.url
        taken.append(dict(parse_qsl(request.content.decode())))
        return httpx.Response(201, json={"sid": "SM" + "0" * 32, "status": "queued"})

    texts = TwilioConnector(transport=httpx.MockTransport(answer))
    with (
        mail_server(cast, database, also=(texts,)) as mail,
        _office(cast, held) as office,
    ):
        connection = _texts_connected(cast, held, office[1])
        code, _ = _written(cast, held, office, "sms", "", "Made-up text")
        first = _mailing(
            cast, held, "first", message_channel=str(connection), template=code
        )

        # a number typed on the form is anybody's: one message asks its owner
        _ticks_on_the_form(cast, form, "sms", number)
        mail.deliver("sms")
        asked_of = [one["Body"] for one in taken if one["To"] == number]
        assert len(asked_of) == 1, "not asked once"
        early = _mailing(
            cast, held, "early", message_channel=str(connection), template=code
        )
        _not_chosen(cast, held, early, number, "early")
        _presses_the_link(cast, asked_of[0])

        _press(cast, held, first, "choose")
        assert number in _chosen(cast, first), "who agreed is not chosen"
        _press(cast, held, first, "send_now")
        taken.clear()
        _due(cast, datetime.now(UTC) + timedelta(minutes=1))
        mail.deliver("sms")
    texts_to = [one["Body"] for one in taken if one["To"] == number]
    assert len(texts_to) == 1, "not one text to who agreed"
    assert texts_to[0].startswith("Made-up text"), "not what was written"
    assert "/campaign-mail#" in texts_to[0], "no way to stop them"


@pytest.mark.journey("J57")
def test_a_notice_goes_by_whatsapp_until_the_word_stop_comes_back(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    held = Held()
    number = _number(held)
    form = _lead_form(cast, held)
    taken: list[str] = []

    whatsapp = _whatsapp(taken)
    with (
        mail_server(cast, database, also=(whatsapp,)) as mail,
        _office(cast, held) as office,
    ):
        connection = _whatsapp_connected(cast, held, office[1])
        code, _ = _written(cast, held, office, "whatsapp", "", "Made-up news")

        _ticks_on_the_form(cast, form, "whatsapp", number)
        mail.deliver("whatsapp")
        asked_of = _to(taken, number)
        assert len(asked_of) == 1, "not asked once"
        _presses_the_link(cast, asked_of[0])

        with cast.acting(*MARKETER) as ctx:
            make(
                ctx,
                held,
                f"walk:{held.run}:part_of",
                "part_of",
                "marketing_campaign",
                given={"code": f"news-{held.run[:8]}", "name": "Walk news"},
            )
        first = _mailing(
            cast,
            held,
            "first",
            message_channel=str(connection),
            template=code,
            marketing_campaign_id=held.ids["part_of"],
        )
        _press(cast, held, first, "choose")
        assert number in _chosen(cast, first), "who agreed is not chosen"
        _press(cast, held, first, "send_now")
        taken.clear()
        _due(cast, datetime.now(UTC) + timedelta(minutes=1))
        mail.deliver("whatsapp")
        news = _to(taken, number)
        assert len(news) == 1, "not one message to who agreed"
        assert "Made-up news" in news[0], "not what was written"
        assert "/campaign-mail#" in news[0], "no way to stop them"

        # they answer with a question: it is in the inbox, and the lead made
        # from it is counted for the mailing's campaign
        chat = _writes(
            cast,
            connection,
            number,
            f"{held.run}:asks",
            "How much is it?",
            timedelta(minutes=5),
        )
        with cast.acting("agent", "agent") as ctx:
            sees(ctx, "conversation", chat)
            make(
                ctx,
                held,
                f"walk:{held.run}:asked",
                "asked",
                "lead_enquiry",
                given={
                    "conversation_ref": str(chat),
                    "name": "Walk Reader",
                    "email": "",
                    "phone": number,
                },
            )
        with cast.acting("agent", "agent") as ctx:
            kept = ctx.db.get(LeadEnquiry, UUID(held.ids["asked"]))
            assert kept is not None and kept.conversation_ref == str(chat)
            assert str(kept.campaign_id) == held.ids["part_of"], "not counted"

        # they write the word back
        _writes(cast, connection, number, held.run, " Stop ")
        second = _mailing(
            cast, held, "second", message_channel=str(connection), template=code
        )
        _not_chosen(cast, held, second, number, "after_stop")


@pytest.mark.journey("J57")
def test_customer_service_records_a_yes_the_person_wrote(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    held = Held()
    number = _number(held)
    form = _lead_form(cast, held)
    taken: list[str] = []
    whatsapp = _whatsapp(taken)
    with (
        mail_server(cast, database, also=(whatsapp,)) as mail,
        _office(cast, held) as office,
    ):
        connection = _whatsapp_connected(cast, held, office[1])
        code, _ = _written(cast, held, office, "whatsapp", "", "Made-up news")

        # the number is left on the form with no box ticked
        _ticks_on_the_form(cast, form, "whatsapp", number, ticked=False)
        mail.deliver("whatsapp")
        assert not _to(taken, number), "written to without a yes"
        early = _mailing(
            cast, held, "early", message_channel=str(connection), template=code
        )
        _not_chosen(cast, held, early, number, "early")

        # the person's own yes, written from their number
        _writes(cast, connection, number, f"{held.run}:yes", "Yes, send me your offers")

        with cast.acting("agent", "agent") as ctx:
            enquiry = ctx.db.scalars(
                select(LeadEnquiry.id).where(
                    LeadEnquiry.tenant_id == ctx.tenant_id,
                    LeadEnquiry.phone == number,
                )
            ).one()
        with browsers(cast) as another:
            desk = another()
            signs_in(cast, held, desk, "agent screen", "agent")
            page = desk.open(f"/admin/records/lead_enquiry/{enquiry}")
            offered = re.search(
                r'href="([^"]*/form/agreed_to_offers/[^"]*)"', page.text
            )
            assert offered, "the page does not offer to record the yes"
            asked = desk.open(html.unescape(offered.group(1)))
            goes = re.search(
                r'action="([^"]*/form/agreed_to_offers/[^"]*)"', asked.text
            )
            assert goes, "no form to record the yes"
            done = desk.send(
                asked,
                html.unescape(goes.group(1)),
                by="whatsapp",
                how="They wrote yes by WhatsApp",
            )
            assert done.status_code == 303, "the yes was not recorded"

        first = _mailing(
            cast, held, "first", message_channel=str(connection), template=code
        )
        _press(cast, held, first, "choose")
        assert number in _chosen(cast, first), "who agreed is not chosen"
        _press(cast, held, first, "send_now")
        taken.clear()
        _due(cast, datetime.now(UTC) + timedelta(minutes=1))
        mail.deliver("whatsapp")
    news = _to(taken, number)
    assert len(news) == 1, "not one message to who agreed"
    assert "/campaign-mail#" in news[0], "no way to stop them"


@pytest.mark.journey("J57")
def test_a_yes_given_with_a_number_reaches_no_text_message(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    held = Held()
    number = _number(held)
    _agrees(cast, phone=number)

    def answer(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"nothing may be sent: {request.url}")

    texts = TwilioConnector(transport=httpx.MockTransport(answer))
    with (
        mail_server(cast, database, also=(texts,)),
        _office(cast, held) as office,
    ):
        connection = _texts_connected(cast, held, office[1])
        code, _ = _written(cast, held, office, "sms", "", "Made-up text")
        first = _mailing(
            cast, held, "first", message_channel=str(connection), template=code
        )
        # a yes is per channel: nobody was asked about text messages
        _not_chosen(cast, held, first, number, "choose")


@pytest.mark.journey("J57")
def test_a_later_message_follows_with_its_own_way_to_stop(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    held = Held()
    stays = f"stays-{held.run[:8]}@example.com"
    stops = f"stops-{held.run[:8]}@example.com"
    _agrees(cast, email=stays)
    _agrees(cast, email=stops)

    with mail_server(cast, database) as mail, _office(cast, held) as office:
        first_code, _ = _written(cast, held, office, "email", "First", "Made-up one")
        then_code, _ = _written(
            cast, held, office, "email", "Second", "Made-up two", "-then"
        )
        mailing = _mailing(
            cast,
            held,
            "series",
            message_channel=str(mail.connection),
            template=first_code,
        )
        with cast.acting(*MARKETER) as ctx:
            carry_out(
                ctx,
                Campaign,
                "add_later_message",
                mailing,
                key=f"walk:{held.run}:add_later",
                values={"template": then_code, "days": "2"},
            )
        _press(cast, held, mailing, "choose")
        _press(cast, held, mailing, "send_now")
        _due(cast, datetime.now(UTC) + timedelta(minutes=1))
        first = {
            one.address: one for one in mail.deliver() if one.address in (stays, stops)
        }
        assert set(first) == {stays, stops}, "the first did not reach both"
        assert {one.subject for one in first.values()} == {"First"}
        # the job hears the first was taken: the next falls two days after
        _due(cast, datetime.now(UTC) + timedelta(minutes=1))

        # one of them stops it on the public page of their own link
        stop = re.search(r"/campaign-mail#([^\s\"<]+)", first[stops].text)
        assert stop, "no way to stop in the first"
        with browsers(cast) as another:
            reader = another()
            page = reader.open("/campaign-mail")
            asking = reader.send(page, "/campaign-mail/open", code=stop.group(1))
            told = reader.send(asking, "/campaign-mail/stop", code=stop.group(1))
            assert said(told, "You will not get these any more."), "not stopped"

        _due(cast, datetime.now(UTC) + timedelta(days=1))
        early = [one for one in mail.deliver() if one.address in (stays, stops)]
        assert not early, "the second left before its day"
        _due(cast, datetime.now(UTC) + timedelta(days=3))
        second = [one for one in mail.deliver() if one.address in (stays, stops)]
    assert [(one.address, one.subject) for one in second] == [(stays, "Second")]
    assert "/campaign-mail#" in second[0].text, "the second has no way to stop"


@pytest.mark.journey("J57")
def test_a_later_message_due_out_of_hours_waits_for_the_next_opening(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    held = Held()
    reader = f"yes-{held.run[:8]}@example.com"
    _agrees(cast, email=reader)

    with mail_server(cast, database) as mail, _office(cast, held) as office:
        first_code, _ = _written(cast, held, office, "email", "First", "Made-up one")
        then_code, _ = _written(
            cast, held, office, "email", "Second", "Made-up two", "-then"
        )
        # sending hours that are open now, for an hour either side
        now = datetime.now(UTC)
        opened = (now - timedelta(hours=1)).replace(second=0, microsecond=0)
        mailing = _mailing(
            cast,
            held,
            "hours",
            message_channel=str(mail.connection),
            template=first_code,
            zone="UTC",
            window_from=opened.strftime("%H:%M"),
            window_to=(now + timedelta(hours=1)).strftime("%H:%M"),
        )
        with cast.acting(*MARKETER) as ctx:
            carry_out(
                ctx,
                Campaign,
                "add_later_message",
                mailing,
                key=f"walk:{held.run}:add_later",
                values={"template": then_code, "days": "2"},
            )
        _press(cast, held, mailing, "choose")
        _press(cast, held, mailing, "send_now")
        _due(cast, now + timedelta(minutes=1))
        first = [one.subject for one in mail.deliver() if one.address == reader]
        assert first == ["First"], "the first did not leave inside the hours"
        _due(cast, now + timedelta(minutes=1))

        # the second comes due an hour after the day's hours have closed
        _due(cast, now + timedelta(days=3, hours=2))
        early = [one for one in mail.deliver() if one.address == reader]
        assert not early, "sent outside its hours"
        assert _on_its_page(office[1], mailing) == ("1", "1"), "not shown waiting"

        next_opening = opened + timedelta(days=4)
        _due(cast, next_opening - timedelta(hours=1))
        early = [one for one in mail.deliver() if one.address == reader]
        assert not early, "sent before the next opening"
        _due(cast, next_opening + timedelta(minutes=1))
        second = [one.subject for one in mail.deliver() if one.address == reader]
        assert second == ["Second"], "not sent once the hours opened"
        _due(cast, next_opening + timedelta(minutes=2))
        assert _on_its_page(office[1], mailing) == ("2", "0"), "still shown waiting"


def _on_its_page(browser: Browser, mailing: UUID) -> tuple[str, str]:
    """``(Sent, Waiting)`` as the mailing's own page says them."""
    page = browser.open(f"/admin/records/campaign/{mailing}")
    found = []
    for label in ("Sent", "Waiting"):
        fact = re.search(rf">{label}</dt>\s*<dd[^>]*>(.*?)</dd>", page.text, re.DOTALL)
        assert fact, f"the page does not say {label}"
        found.append(re.sub(r"<[^>]+>", "", fact.group(1)).strip())
    return found[0], found[1]


def _whatsapp_connected(cast: Cast, held: Held, office: Browser) -> UUID:
    """WhatsApp added on the Connections page, chosen to send, and the approved
    template read from it and chosen there."""
    address = added_on_page(
        cast,
        held,
        office,
        "meta_whatsapp",
        reaches="real",
        c_phone_number_id="100",
        c_graph_api_version="v21.0",
        c_timeout_seconds="5",
        c_waba_id="200",
        p_access_token=_WORD,
        p_webhook_signing_secret=_WORD,
        p_webhook_verify_token=_WORD,
    )
    sends_everything(office, address)
    asked = office.send(office.open(address), f"{address}/templates/read")
    assert asked.status_code == 303, "the templates were not asked for"
    assert run_queued(cast, "integration:value_check", "%")
    page = office.open(address)
    seen = re.search(
        rf'action="{re.escape(address)}/templates"[\s\S]*?name="seen" value="([^"]*)"',
        page.text,
    )
    assert seen, "the page offers no template"
    saved = office.send(
        page,
        f"{address}/templates",
        seen=html.unescape(seen.group(1)),
        **{"template_*": "walk_text/en"},
    )
    assert saved.status_code == 303, "the template was not chosen"
    return UUID(address.rsplit("/", 1)[1])


def _whatsapp(taken: list[str]) -> WhatsAppConnector:
    """WhatsApp as it answers; ``taken`` gets each message it was given."""

    def answer(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "graph.facebook.com", request.url
        if request.method == "GET":
            assert request.url.path.endswith("/200/message_templates"), request.url
            template = {
                "name": "walk_text",
                "language": "en",
                "status": "APPROVED",
                "category": "MARKETING",
                "components": [{"type": "BODY", "text": "{{1}}"}],
            }
            return httpx.Response(200, json={"data": [template]})
        assert request.url.path.endswith("/100/messages"), request.url
        message = json.loads(request.content)
        taken.append(json.dumps(message))
        return httpx.Response(200, json={"messages": [{"id": f"wamid.{len(taken)}"}]})

    return WhatsAppConnector(transport=httpx.MockTransport(answer))


def _to(taken: list[str], number: str) -> list[str]:
    """What WhatsApp was given for this number."""
    return [one for one in taken if number.lstrip("+") in one]


def _writes(
    cast: Cast,
    connection: UUID,
    number: str,
    ref: str,
    body: str,
    later: timedelta = timedelta(0),
) -> UUID:
    """A message from ``number``, as WhatsApp names it, by the inbox's receiving
    entry. Returns the conversation."""
    with cast.staff("provider", frozenset()) as ctx:
        return receive(
            ctx.db,
            tenant_id=ctx.tenant_id,
            channel="whatsapp",
            account_scope="walk",
            contact=number.lstrip("+"),
            body=body,
            event_ref=ref,
            occurred_at=ctx.now + later,
            connection_id=connection,
        ).id


def _texts_connected(cast: Cast, held: Held, office: Browser) -> UUID:
    """The text provider added on the Connections page and chosen to send."""
    address = added_on_page(
        cast,
        held,
        office,
        "twilio",
        reaches="real",
        c_account_sid="AC" + "0" * 32,
        c_sender="+2348000000000",
        p_auth_token=_WORD,
    )
    sends_everything(office, address)
    return UUID(address.rsplit("/", 1)[1])
