"""The address on a public lead form and what a stranger is told (not run)."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import point_calls
from dotmac_kernel.contributions import Partner
from dotmac_sales import coverage, public_address, settings
from dotmac_sales.public_intake import LEAD_HAND_IN
from dotmac_sales.settings import PUBLIC_ASKS_ADDRESS, PUBLIC_COVERAGE_SAID
from sqlalchemy.orm import Session


def test_strangers_are_not_told_about_coverage_until_switched_on() -> None:
    assert PUBLIC_COVERAGE_SAID.default is False
    assert PUBLIC_ASKS_ADDRESS.default is True


def test_the_lead_form_asks_answers_and_offers_to_tell() -> None:
    assert LEAD_HAND_IN.asks_point is public_address.asks_point
    assert LEAD_HAND_IN.answered is public_address.answered
    assert LEAD_HAND_IN.more is public_address.tell_me


@pytest.mark.parametrize(
    "switched_on,answer,said,button",
    [
        (False, "yes", "We will check", False),
        (False, "no", "We will check", False),
        (True, "yes", "We serve this place.", False),
        (True, "no", "We do not serve this place yet.", True),
        (True, "unknown", "We will check", False),
    ],
)
def test_what_is_said_never_gives_a_reason(
    monkeypatch: pytest.MonkeyPatch,
    switched_on: bool,
    answer: str,
    said: str,
    button: bool,
) -> None:
    monkeypatch.setattr(public_address, "resolve", lambda *a, **k: switched_on)
    monkeypatch.setattr(public_address, "_tellable", lambda *a: True)
    monkeypatch.setattr(
        public_address,
        "_said",
        lambda *a: SimpleNamespace(coverage_answer=answer),
    )
    told = public_address.answered(None, uuid4(), uuid4(), may_tell=True)
    assert told is not None and told.message.startswith(said)
    assert bool(told.button) is button


def test_no_address_given_says_nothing_more(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(public_address, "_said", lambda *a: None)
    assert public_address.answered(None, uuid4(), uuid4()) is None


@pytest.mark.parametrize(
    "latitude,longitude",
    [("", ""), ("91", "3"), ("6", "181"), ("NaN", "3"), ("x", "3")],
)
def test_a_point_no_browser_could_give_is_dropped(
    latitude: str, longitude: str
) -> None:
    given = {"here.latitude": latitude, "here.longitude": longitude}
    assert public_address._point(given) is None


def test_a_point_is_kept_to_six_places() -> None:
    given = {"here.latitude": "6.12345678", "here.longitude": "3.1"}
    assert public_address._point(given) == (
        Decimal("6.123457"),
        Decimal("3.100000"),
    )


def test_an_answerer_that_fails_answers_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dotmac_sales.manifest import module

    monkeypatch.setattr(point_calls, "_trace", lambda *args: None)
    point = next(
        p for p in module.extension_points if p.name == coverage.COVERAGE_POINT
    )

    class _Broken:
        def answer(self, *args: object) -> tuple[str, str]:
            raise RuntimeError("the network is away")

    broken = point_calls.wrapped(point, Partner("net", _Broken()))
    found = coverage._asked(Session(), broken.target, uuid4(), uuid4(), None)
    assert found is not None and found.reachable == coverage.UNKNOWN


def test_past_the_limit_the_real_answer_is_not_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(public_address, "resolve", lambda *a, **k: True)
    monkeypatch.setattr(
        public_address, "_said", lambda *a: SimpleNamespace(coverage_answer="no")
    )
    told = public_address.answered(None, uuid4(), uuid4(), may_tell=False)
    assert told is not None and told.message.startswith("We will check")
    assert not told.button


def test_the_real_answer_cannot_be_switched_on_without_a_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "resolve", lambda *a, **k: 0)
    check = settings.PUBLIC_COVERAGE_SAID.write_check
    assert check is not None
    with pytest.raises(ValueError):
        check(None, uuid4(), True)
    check(None, uuid4(), False)
