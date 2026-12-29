"""How they heard of us: a list on the public form only where switched on, no
referrer in it, needed where the company's rule says so."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_kernel.needs import must
from dotmac_sales import intake, lead_forms, public_intake, settings


@pytest.fixture(autouse=True)
def _company_days(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(public_intake, "company_day", lambda db, tenant, at: at.date())


def test_the_company_s_choice_starts_off() -> None:
    assert settings.PUBLIC_ASKS_HEARD.default is False


def test_switched_off_nothing_is_offered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(public_intake, "resolve", lambda *a, **k: False)
    assert public_intake._heard_options(None, uuid4()) == ()  # type: ignore[arg-type]


def test_sources_and_running_campaigns_only(monkeypatch: pytest.MonkeyPatch) -> None:
    source, campaign = uuid4(), uuid4()
    monkeypatch.setattr(public_intake, "resolve", lambda *a, **k: True)
    asked = SimpleNamespace(target=lambda *a: [(campaign, "Spring")])
    monkeypatch.setattr(
        intake,
        "active_contributions",
        lambda point: (asked,) if point == intake.RUNNING_CAMPAIGNS_POINT else (),
    )
    db: Any = SimpleNamespace(
        execute=lambda _query: SimpleNamespace(all=lambda: [(source, "Radio")])
    )
    assert public_intake._heard_options(db, uuid4()) == (
        (f"source:{source}", "Radio"),
        (f"campaign:{campaign}", "Spring"),
    )


def test_nobody_gives_campaigns_so_only_the_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = uuid4()
    monkeypatch.setattr(public_intake, "resolve", lambda *a, **k: True)
    monkeypatch.setattr(intake, "active_contributions", lambda _point: ())
    db: Any = SimpleNamespace(
        execute=lambda _query: SimpleNamespace(all=lambda: [(source, "Radio")])
    )
    assert public_intake._heard_options(db, uuid4()) == ((f"source:{source}", "Radio"),)


@pytest.mark.parametrize(
    ("needs", "needed"),
    [
        ((), False),
        ((must("heard_source_id", "heard_campaign_id"),), True),
        ((must("referral_code"),), False),
        ((must("message"),), False),
    ],
)
def test_needed_where_the_company_says_so(
    monkeypatch: pytest.MonkeyPatch, needs: Any, needed: bool
) -> None:
    monkeypatch.setattr(intake, "company_needs", lambda _ctx: {"lead_enquiry": needs})
    assert intake.heard_needed(None, uuid4()) is needed  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("good", "word"), [(False, "Referral code not known"), (True, None)]
)
def test_staff_are_told_of_a_code_that_is_not_good(
    monkeypatch: pytest.MonkeyPatch, good: bool, word: str | None
) -> None:
    enquiry = uuid4()
    asked = SimpleNamespace(target=lambda *a: good)
    monkeypatch.setattr(
        intake,
        "active_contributions",
        lambda point: (asked,) if point == intake.REFERRAL_GOOD_POINT else (),
    )
    db: Any = SimpleNamespace(execute=lambda _query: [(enquiry, "ABC", None)])
    said = intake._referral_note(
        db, SimpleNamespace(tenant_id=uuid4()), [enquiry], None
    )
    assert said.get(enquiry) == word


def test_nobody_keeps_referrals_so_nothing_is_said_or_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(intake, "active_contributions", lambda _point: ())
    monkeypatch.setattr(public_intake, "resolve", lambda *a, **k: False)
    monkeypatch.setattr(public_intake.public_address, "asks", lambda *a: ())
    assert public_intake._asks(None, uuid4()) == ()  # type: ignore[arg-type]
    said = intake._referral_note(None, SimpleNamespace(tenant_id=uuid4()), [], None)
    assert said == {}


def test_a_platform_answer_nobody_gave_asks_nothing() -> None:
    assert lead_forms._source_named(None, uuid4(), "") is None  # type: ignore[arg-type]


def test_the_question_cannot_go_on_with_nothing_marked() -> None:
    nothing: Any = SimpleNamespace(scalar=lambda _query: None)
    with pytest.raises(ValueError, match="mark a lead source"):
        settings._a_source_to_show(nothing, uuid4(), True)
    settings._a_source_to_show(nothing, uuid4(), False)
