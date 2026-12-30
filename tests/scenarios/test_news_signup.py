"""News sign-up, from the public form to a mailing and a stop: somebody types an
address, gets one message, presses the yes on its page, is sent a mailing,
stops it, and signing up again brings nothing. A second address says it was not
them. The pages are the application's own; the mail server is made up, and the
mailing is sent by a hired commercial manager. Written new, not run.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from dotmac_campaigns import news, news_link, sending, unsubscribe
from dotmac_campaigns.marketing_models import NewsSignup
from dotmac_campaigns.models import (
    Campaign,
    CampaignDeliveryIntent,
    CampaignRecipient,
)
from dotmac_forms import service as forms
from dotmac_forms.contracts import (
    FieldDefinition,
    FieldType,
    FormDefinition,
    SectionDefinition,
)
from dotmac_kernel.branding import reset_brand_cache
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_party import directory
from dotmac_party.models import PartyContactPoint
from dotmac_template_studio import service as templates
from sqlalchemy import select

from tests.scenarios.browser import Browser, browsers, said
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.outgoing_mail import MailServer, mail_server
from tests.scenarios.people import Cast

#: Hired: the sender's rights are asked again when the mail goes.
SENDER = ("campaigner", "commercial_manager")
OPENER = frozenset({"forms.public.open"})


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _switch_on(cast: Cast) -> None:
    with cast.staff("setup", frozenset()) as ctx:
        upsert_by_key(
            ctx.db,
            SettingDomain("campaigns"),
            "news_signup",
            True,
            tenant_id=ctx.tenant_id,
        )


def _open_form(cast: Cast, held: Held) -> str:
    """A form with a name and an e-mail address, opened as a news sign-up."""
    with cast.staff("desk", OPENER) as ctx:
        form = forms.create_form(
            ctx.db,
            tenant_id=ctx.tenant_id,
            definition=FormDefinition(
                name=f"News {held.run[:8]}",
                description="",
                form_type="public",
                owner_ref="walk",
            ),
            created_at=ctx.now,
        )
        version = forms.create_draft_version(
            ctx.db, tenant_id=ctx.tenant_id, form_id=form.id, created_at=ctx.now
        )
        section = forms.add_section(
            ctx.db,
            tenant_id=ctx.tenant_id,
            version_id=version.id,
            definition=SectionDefinition("you", "You", "", 0),
        )
        for position, (key, label, type_) in enumerate(
            (("name", "Name", FieldType.TEXT), ("email", "E-mail", FieldType.TEXT))
        ):
            forms.add_field(
                ctx.db,
                tenant_id=ctx.tenant_id,
                version_id=version.id,
                definition=FieldDefinition(
                    section_id=section.id,
                    key=key,
                    label=label,
                    field_type=type_,
                    required=key == "email",
                    help_text="",
                    position=position,
                ),
            )
        forms.publish_version(
            ctx.db,
            tenant_id=ctx.tenant_id,
            version_id=version.id,
            published_at=ctx.now,
        )
        return make(
            ctx,
            held,
            f"walk:{held.run}:form",
            "form",
            "form_opening",
            given={"form": str(form.id), "target": "news", "consent_text": "News."},
        )


def _sign_up(browser: Browser, opening: str, email: str) -> str:
    path = f"/public-form/{opening}"
    page = browser.open(path)
    found = re.search(r'name="submission_key" value="([^"]+)"', page.text)
    assert found, "the form has no key"
    told = browser.send(
        page, path, submission_key=found.group(1), name="Walk Reader", email=email
    )
    assert told.status_code == 200
    return str(told.text)


def _job(cast: Cast) -> None:
    """The form only keeps what was typed: the job asks."""
    with cast.staff("job", frozenset()) as ctx:
        news.ask_waiting(ctx.db, ctx.tenant_id, news_link._send)


def _token(mail: MailServer, email: str) -> str:
    letters = [one for one in mail.deliver() if one.address == email]
    assert len(letters) == 1, letters
    assert "Walk Reader" not in letters[0].text, "typed words went out"
    found = re.search(
        r"https://walk\.example\.org/link/show#([\w.-]+)", letters[0].text
    )
    assert found, letters[0].text
    return found.group(1)


def _opened(browser: Browser, token: str) -> Any:
    return browser.send(browser.open("/link/show"), "/link/show", token=token)


def _row(cast: Cast, email: str) -> list[NewsSignup]:
    with cast.staff("reader", frozenset()) as ctx:
        return list(
            ctx.db.scalars(
                select(NewsSignup)
                .where(NewsSignup.email == email)
                .order_by(NewsSignup.created_at)
            )
        )


def _mailing(cast: Cast, held: Held, mail: MailServer, name: str, slug: str) -> UUID:
    with cast.acting(*SENDER) as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:{name}",
            name,
            "campaign",
            given={
                "code": f"{name}-{held.run[:8]}",
                "name": "Walk news",
                "purpose": "marketing",
                "message_channel": str(mail.connection),
                "template": slug,
            },
        )
    return UUID(held.ids[name])


def _press(cast: Cast, held: Held, record: UUID, action: str) -> None:
    with cast.acting(*SENDER) as ctx:
        carry_out(
            ctx, Campaign, action, record, key=f"walk:{held.run}:{record}:{action}"
        )


def test_sign_up_press_mailing_stop_and_sign_up_again(
    cast: Cast, database: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BRAND_APP_URL", "https://walk.example.org")
    reset_brand_cache()
    held = Held()
    email = f"news-{held.run[:8]}@example.com"
    other = f"not-me-{held.run[:8]}@example.com"
    with mail_server(cast, database) as mail, browsers(cast) as another:
        _switch_on(cast)  # only with the address set and a sender connected
        opening = _open_form(cast, held)
        visitor, reader = another(), another()
        first = _sign_up(visitor, opening, email)
        _job(cast)
        token = _token(mail, email)

        # opening is not enough
        page = _opened(reader, token)
        assert said(page, "all our offers") and not said(page, email)
        assert [r.outcome for r in _row(cast, email)] == ["asked"]
        with cast.staff("reader", frozenset()) as ctx:
            assert not directory.receives_offers(ctx.db, ctx.tenant_id, "email", email)

        done = reader.send(
            page, "/link/act", token=token, pressing=news.CONFIRM.label.default
        )
        assert said(done, "You are signed up.")
        (row,) = _row(cast, email)
        assert row.outcome == "confirmed" and row.new_party_id == row.party_id
        with cast.staff("reader", frozenset()) as ctx:
            (point,) = ctx.db.scalars(
                select(PartyContactPoint).where(
                    PartyContactPoint.normalized_value == email
                )
            ).all()
            # a yes to offers, and no address "confirmed by the person"
            assert point.verification_status == directory.CLAIMED
            assert point.verification_source == directory.BY_OFFERS

        slug = f"news-{held.run[:8]}"
        with cast.acting(*SENDER) as ctx:
            text = templates.create_template(
                ctx.db,
                ctx.tenant_id,
                slug=slug,
                channel="email",
                context=sending.MESSAGES["email"].code,
                name="Walk news",
            )
            version = templates.create_version(
                ctx.db, ctx.tenant_id, text.id, subject="News", body="Made-up news"
            )
            templates.publish_version(ctx.db, ctx.tenant_id, text.id, version.version)
        mailing = _mailing(cast, held, mail, "first", slug)
        _press(cast, held, mailing, "choose")
        _press(cast, held, mailing, "send_now")
        with cast.staff("job", frozenset()) as ctx:
            sending.send_due(
                ctx.db, ctx.tenant_id, datetime.now(UTC) + timedelta(minutes=1)
            )
        with cast.acting(*SENDER) as ctx:
            recipient = ctx.db.scalars(
                select(CampaignRecipient).where(
                    CampaignRecipient.campaign_id == mailing,
                    CampaignRecipient.address == email,
                )
            ).one()
            assert ctx.db.scalars(
                select(CampaignDeliveryIntent).where(
                    CampaignDeliveryIntent.tenant_id == ctx.tenant_id
                )
            ).all(), "nothing handed to the messages road"
            code = unsubscribe.link(ctx.db, ctx.tenant_id, recipient.id).split("#")[1]

        # stopped on the mailing's own page
        asked = reader.send(
            reader.open("/campaign-mail"), "/campaign-mail/open", code=code
        )
        stopped = reader.send(asked, "/campaign-mail/stop", code=code)
        assert said(stopped, "You will not get these any more.")
        with pytest.raises(ActionRefused):
            second = _mailing(cast, held, mail, "second", slug)
            _press(cast, held, second, "choose")

        # signing up again: the same page, and nothing sent
        mail.deliver()
        again = _sign_up(visitor, opening, email)
        assert said_text(again) == said_text(first), "the answer tells"
        _job(cast)
        assert not [one for one in mail.deliver() if one.address == email]
        assert _row(cast, email)[-1].why == "said_no"

        # somebody else's address
        _sign_up(visitor, opening, other)
        _job(cast)
        token = _token(mail, other)
        page = _opened(reader, token)
        told = reader.send(page, "/link/act", token=token, answer="other")
        assert said(told, "We won't ask this address again.")
        _sign_up(visitor, opening, other)
        _job(cast)
        assert not [one for one in mail.deliver() if one.address == other]
        assert [r.outcome for r in _row(cast, other)] == ["not_me", "not_asked"]
    reset_brand_cache()


def said_text(page: str) -> str:
    """The page without what differs from one request to the next."""
    return re.sub(r'value="[^"]*"', "", page)
