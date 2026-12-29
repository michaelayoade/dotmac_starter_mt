"""One walk per entrance (3a to 3e of starter-ad-to-sale.md) to money received.

The adverts and the platform's leads are read by a connection from a stand-in
of Meta. The referral walk goes on to the referrer's reward.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from dotmac_billing import goodwill_of_source
from dotmac_campaigns.marketing_models import MarketingCampaign
from dotmac_campaigns.marketing_results import results
from dotmac_inbox.screens.receive import receive
from dotmac_kernel import settings_crypto as sc
from dotmac_kernel.branding import reset_brand_cache
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import FIELD_ERROR_WORDS, FieldErrors
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_records import company_needs
from dotmac_referrals.models import Referral
from dotmac_referrals.settings import REWARD_AMOUNT
from dotmac_sales.models import LeadEnquiry
from dotmac_sales.public_intake import LEAD_HAND_IN
from sqlalchemy import select

from tests.scenarios import ad_to_sale
from tests.scenarios.ad_to_sale import fresh, lead_of, to_money
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.meta_provider import ADVERTS, LEADS, graph, meta_connection
from tests.scenarios.people import Cast, sees
from tests.scenarios.roles import (
    ENQUIRIES,
    OFFICE,
    OPEN_CUSTOMER,
    REFERRAL_DESK,
    SETUP,
)
from tests.scenarios.selling import _account, new_customer
from tests.test_integration_organisation_pg import _activate, _key

_MARKETER = frozenset(
    {
        "campaigns.marketing_campaign.read",
        "campaigns.marketing_campaign.change",
        "campaigns.marketing_campaign.money",
        "sales.order.read",
        "media_observations.advert.read",
        "media_observations.advert.spend",
    }
)


_REWARDER = REFERRAL_DESK | {
    "referrals.referral.qualify",
    "referrals.referral.reward",
    "billing.goodwill.give",
    "billing.account.read",
}


@pytest.fixture(scope="module")
def company(
    shared_world: World, database: dict[str, str]
) -> Iterator[tuple[Cast, Held]]:
    with ad_to_sale.company(shared_world, database) as made:
        yield made


@pytest.fixture
def app_key(database: dict[str, str]) -> Iterator[None]:
    """The key the connection's secrets are sealed with, made for this run."""
    key = _key("ak-walk-meta")
    sc.install_app_keys([key])
    _activate(database["super"], key.key_id)
    yield
    sc.clear_app_keys()


@pytest.fixture
def own_address(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("BRAND_APP_URL", "https://walk.example.org")
    reset_brand_cache()
    yield
    reset_brand_cache()


@pytest.mark.journey("J6", "J7", "P1")
@pytest.mark.journey("P4", part=True)
def test_from_a_public_form(
    company: tuple[Cast, Held], app_key: None, own_address: None
) -> None:
    cast, setup = company
    held = fresh(setup)
    submission = UUID(int=int(held.run, 16))
    code = f"ad-{held.run[:8]}"
    with cast.staff("marketer", _MARKETER) as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:campaign",
            "campaign",
            "marketing_campaign",
            given={"code": code, "name": "Walk advert"},
        )
    campaign = UUID(held.ids["campaign"])
    with cast.staff("marketer", _MARKETER) as ctx:
        carry_out(
            ctx, MarketingCampaign, "start", campaign, key=f"walk:{held.run}:start"
        )
    # the advert and one day of it, read from the network by the connection
    account = str(int(held.run[:8], 16))
    advert = f"3{account}"
    day = (datetime.now(UTC) - timedelta(days=1)).date().isoformat()
    row = {
        "campaign_id": f"1{account}",
        "campaign_name": "Walk rains",
        "adset_id": f"2{account}",
        "adset_name": "Walk set",
        "ad_id": advert,
        "ad_name": f"Walk advert {code}",
        "date_start": day,
        "impressions": "100",
        "clicks": "7",
        "spend": "10.00",
        "account_currency": "NGN",
    }
    with meta_connection(
        cast,
        held,
        flow=ADVERTS,
        account=account,
        answers=graph(adverts=(row,)),
    ) as read:
        read()
    with cast.staff("marketer", _MARKETER) as ctx:
        carry_out(
            ctx,
            MarketingCampaign,
            "adverts_by_code",
            campaign,
            key=f"walk:{held.run}:by-code",
        )
    with cast.staff("form", frozenset()) as ctx:
        LEAD_HAND_IN.take(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor=UUID(ctx.actor_id),
            submission_id=submission,
            form_name="contact",
            answers={
                "name": "Walk Form",
                "email": f"form-{held.run[:8]}@example.com",
                "message": "Internet",
                # what the link of the advert carried
                "campaign_code": code,
                "advert_ref": advert,
                "page_ref": "https://www.example.com/internet",
            },
            consent="Yes, write to me",
            received_at=ctx.now,
        )
    held.ids["enquiry"] = str(submission)
    with cast.staff("sales", ENQUIRIES) as ctx:
        lead_of(ctx, held)
        kept = ctx.db.get(LeadEnquiry, submission)
        assert kept.consent_how, "the consent words are not kept"
        assert (kept.campaign_code, kept.campaign_id, kept.advert_ref) == (
            code,
            campaign,
            advert,
        ), "the enquiry does not say where it came from"
        assert kept.page_ref, "the page it came from is not kept"
    to_money(cast, held)

    # the result of the campaign, as its page works it out
    with cast.staff("marketer", _MARKETER) as ctx:
        found = results(ctx.db, ctx.tenant_id, {campaign: code}, _MARKETER.__contains__)
        counted = results(
            ctx.db,
            ctx.tenant_id,
            {campaign: code},
            (_MARKETER - {"campaigns.marketing_campaign.money"}).__contains__,
        )
    row = found[campaign]
    assert [row[name] for name in ("enquiries", "leads", "quotes", "customers")] == [
        "1",
        "1",
        "1",
        "1",
    ], "the campaign does not count its own sale"
    assert row["won_value"].startswith("NGN"), "the value won is not said"
    assert (row["advert_seen"], row["advert_clicks"]) == ("100", "7")
    assert row["advert_spend"] == "NGN 10.00", "what was spent is not said"
    assert row["cost_per_lead"] == "NGN 10.00", "the cost of the lead is not said"
    assert counted[campaign]["won_value"] == "Not shown", "money without its right"


@pytest.mark.journey("J6", "J7", "P1")
def test_from_a_lead_form_of_meta_or_linkedin(
    company: tuple[Cast, Held], app_key: None, own_address: None
) -> None:
    cast, setup = company
    held = fresh(setup)
    account = str(int(held.run[:8], 16))
    lead_id = f"9{account}"
    # what Meta answers for the page's form; the answers are made up
    said = {
        "id": lead_id,
        "created_time": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S+0000"),
        "ad_id": f"3{account}",
        "field_data": [
            {"name": "full_name", "values": ["Walk Lead"]},
            {"name": "email", "values": [f"lead-{held.run[:8]}@example.com"]},
        ],
    }
    with meta_connection(
        cast, held, flow=LEADS, account=account, answers=graph(leads=(said,))
    ) as read:
        read()
        read()  # the same lead again changes nothing
    with cast.staff("sales", ENQUIRIES) as ctx:
        kept = ctx.db.scalars(
            select(LeadEnquiry).where(LeadEnquiry.source_ref == lead_id)
        ).one()
        assert kept.advert_ref == f"3{account}", "the advert is not kept"
        assert not kept.consent_how, "a yes nobody gave"
        held.ids["enquiry"] = str(kept.id)
        lead_of(ctx, held)
    to_money(cast, held)


@pytest.mark.journey("J6", "J7", "P1")
@pytest.mark.journey("J4")
def test_from_a_chat_started_by_an_advert(company: tuple[Cast, Held]) -> None:
    cast, setup = company
    held = fresh(setup)
    advert = f"walk-advert-{held.run[:8]}"
    with cast.staff("provider", frozenset()) as ctx:
        chat = receive(
            ctx.db,
            tenant_id=ctx.tenant_id,
            channel="whatsapp",
            account_scope="walk",
            contact=f"walk-{held.run[:8]}",
            body="I saw your advert",
            event_ref=held.run,
            occurred_at=ctx.now,
            advert_ref=advert,
        )
        assert chat.advert_ref == advert
        held.ids["conversation"] = str(chat.id)
    # "Make a lead" on the conversation
    with cast.acting("agent", "agent") as ctx:
        sees(ctx, "conversation", held.ids["conversation"])
        make(
            ctx,
            held,
            f"walk:{held.run}:enquiry",
            "enquiry",
            "lead_enquiry",
            given={
                "conversation_ref": held.ids["conversation"],
                "name": "Walk Chat",
                "email": f"chat-{held.run[:8]}@example.com",
                "phone": "",
            },
        )
    with cast.staff("sales", ENQUIRIES) as ctx:
        lead_of(ctx, held)
        kept = ctx.db.get(LeadEnquiry, UUID(held.ids["enquiry"]))
        assert kept.conversation_ref == held.ids["conversation"]
        assert kept.advert_ref == advert, "the advert was not taken on"
    to_money(cast, held)


@pytest.mark.journey("J6", "J7", "P1")
def test_from_a_phone_call_or_walk_in(company: tuple[Cast, Held]) -> None:
    cast, setup = company
    held = fresh(setup)
    with cast.staff("marketer", _MARKETER) as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:campaign",
            "campaign",
            "marketing_campaign",
            given={"code": f"radio-{held.run[:8]}", "name": "Walk radio"},
        )
    with cast.staff("marketer", _MARKETER) as ctx:
        carry_out(
            ctx,
            MarketingCampaign,
            "start",
            UUID(held.ids["campaign"]),
            key=f"walk:{held.run}:start",
        )
    # switched on in this walk: the company needs to know how they heard of it
    with cast.staff("sales", ENQUIRIES) as ctx:
        need = company_needs.add(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor_id=ctx.actor_id,
            holds=ctx.can,
            record_type="lead_enquiry",
            names="heard_campaign_id",
        ).id
    with (
        cast.acting("seller", "sales") as ctx,
        pytest.raises(FieldErrors) as said,
    ):
        make(
            ctx,
            held,
            f"walk:{held.run}:unsaid",
            "unsaid",
            "lead_enquiry",
            given={
                "name": "Walk Unsaid",
                "phone": "",
                "email": f"unsaid-{held.run[:8]}@example.com",
                "source_kind": "phone",
                "source_ref": "",
                "conversation_ref": "",
            },
        )
    assert said.value.errors["heard_campaign_id"].word == FIELD_ERROR_WORDS["needed"]
    with cast.acting("seller", "sales") as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:enquiry",
            "enquiry",
            "lead_enquiry",
            given={
                "heard_campaign_id": held.ids["campaign"],
                "name": "Walk Caller",
                "phone": f"0800{int(held.run[:6], 16):08d}"[:11],
                "email": f"call-{held.run[:8]}@example.com",
                "source_kind": "phone",
                "source_ref": "",
                "conversation_ref": "",
            },
        )
        lead_of(ctx, held)
        kept = ctx.db.get(LeadEnquiry, UUID(held.ids["enquiry"]))
        assert str(kept.heard_campaign_id) == held.ids["campaign"], "not kept"
    with cast.staff("sales", ENQUIRIES) as ctx:
        company_needs.switch(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor_id=ctx.actor_id,
            need_id=need,
            active=False,
        )
    to_money(cast, held)


@pytest.mark.journey("J6", "J7", "P1")
@pytest.mark.journey("J9")
def test_from_a_referral(company: tuple[Cast, Held]) -> None:
    cast, setup = company
    held = fresh(setup)
    key = f"walk:{held.run}"
    code = f"W{held.run[:8]}".upper()
    # the referrer is a customer who pays after use: a reward is money off their
    # later invoices, and nothing puts it on a prepaid account
    theirs = Held(ids={"contract_type": "postpaid"})
    theirs.run = held.run
    with cast.staff("office", OFFICE | set(OPEN_CUSTOMER)) as ctx:
        opened = new_customer(
            ctx,
            "Walk",
            f"Referrer {held.run[:8]}",
            email=f"referrer-{held.run[:8]}@example.com",
        )
        theirs.ids["customer"] = str(opened.account.id)
        referrer = opened.account.party_id
    with cast.staff("office", OFFICE) as ctx:
        _account(ctx, theirs, f"{key}:referrer-account")
    # what a referral is worth, switched on in the walk
    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            REWARD_AMOUNT.domain,
            REWARD_AMOUNT.key,
            "1000",
            tenant_id=ctx.tenant_id,
        )
    with cast.staff("referral desk", REFERRAL_DESK) as ctx:
        make(
            ctx,
            held,
            f"{key}:programme",
            "programme",
            "referral_programme",
            given={"code": f"P-{held.run[:8]}", "name": "Walk programme"},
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
    submission = UUID(int=int(held.run, 16))
    with cast.staff("form", frozenset()) as ctx:
        LEAD_HAND_IN.take(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor=UUID(ctx.actor_id),
            submission_id=submission,
            form_name="contact",
            answers={
                "name": "Walk Referred",
                "email": f"friend-{held.run[:8]}@example.com",
                "message": "A friend sent me",
                "sales_referral_code": code,
            },
            consent="Yes, write to me",
            received_at=ctx.now,
        )
    held.ids["enquiry"] = str(submission)
    with cast.staff("sales", ENQUIRIES) as ctx:
        _, person = lead_of(ctx, held)
    with cast.staff("referral desk", REFERRAL_DESK) as ctx:
        kept = ctx.db.scalars(
            select(Referral).where(Referral.referred_subject_ref == str(person))
        ).one()
        assert kept.source_owner == "sales.public_form", "not from the form"
    to_money(cast, held)
    with cast.staff("referral desk", _REWARDER) as ctx:
        referral = ctx.db.scalars(
            select(Referral.id).where(Referral.referred_subject_ref == str(person))
        ).one()
    for step in ("qualify", "approve_reward", "reward"):
        with cast.staff("referral desk", _REWARDER) as ctx:
            carry_out(ctx, Referral, step, referral, key=f"{key}:{step}")
    with cast.staff("referral desk", _REWARDER) as ctx:
        row = ctx.db.get(Referral, referral, populate_existing=True)
        assert str(row.status) == "rewarded", "the referral is not rewarded"
        given = goodwill_of_source(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            source_owner="referrals.reward",
            source_ref=f"referrals.reward:{referral}",
        )
        assert given is not None and given.unused == 1000, "no credit for them"
