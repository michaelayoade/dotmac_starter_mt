"""Which address a person is reached on (D-585)."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import access_holds, channels, consent
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_template_studio import notices

_TENANT, _PERSON = uuid4(), uuid4()


class _Db:
    """Answers the one question asked of the person: their sign-in address."""

    def __init__(
        self, sign_in: str | None, *, there: bool = True, on: bool = True
    ) -> None:
        self.row = (sign_in, on) if there else None

    def execute(self, _statement: object) -> _Db:
        return self

    def first(self) -> tuple[str | None, bool] | None:
        return self.row


@pytest.fixture
def holds(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        access_holds, "suspended", stand_in(access_holds.suspended, lambda *_: set())
    )

    def set_up(*held: channels.Held, stopped: tuple[str, ...] = ()) -> None:
        monkeypatch.setattr(channels, "person_addresses", lambda *_: list(held))
        # an application without the staff module: nobody is known as a leaver
        monkeypatch.setattr(notices, "has_left", lambda *_: False)
        monkeypatch.setattr(
            consent,
            "suppression_reason",
            lambda *_, address, **__: "bounce" if address in stopped else None,
        )

    return set_up


def _reach(db: _Db, **said: object) -> str | None:
    return notices.reach_address(db, _TENANT, _PERSON, **said)


def test_a_typed_address_reaches_somebody_without_a_sign_in(holds) -> None:
    holds(channels.Held("ada@example.com", main=True))
    assert _reach(_Db(None)) == "ada@example.com"


def test_the_sign_in_address_stays_theirs(holds) -> None:
    holds(channels.Held("home@example.com", main=True))
    assert _reach(_Db("work@example.com")) == "work@example.com"


def test_the_main_one_comes_before_a_confirmed_other(holds) -> None:
    holds(
        channels.Held("other@example.com", proved=True),
        channels.Held("main@example.com", main=True),
    )
    assert _reach(_Db(None)) == "main@example.com"


def test_private_data_goes_only_to_a_confirmed_one(holds) -> None:
    holds(channels.Held("typed@example.com", main=True))
    assert _reach(_Db(None), proved_only=True) is None


def test_one_that_bounced_for_good_is_passed_over(holds) -> None:
    holds(
        channels.Held("gone@example.com", main=True),
        channels.Held("next@example.com"),
        stopped=("gone@example.com",),
    )
    assert _reach(_Db(None)) == "next@example.com"


def test_marketing_only_where_they_said_yes(holds) -> None:
    holds(channels.Held("main@example.com", main=True))
    assert _reach(_Db("work@example.com"), category="marketing") is None


def test_nobody_who_is_switched_off(holds) -> None:
    holds(channels.Held("ada@example.com", main=True))
    assert _reach(_Db(None, there=False)) is None


def test_a_kind_nobody_knows_goes_only_to_a_confirmed_address(monkeypatch) -> None:
    asked: dict[str, object] = {}
    monkeypatch.setattr(
        notices,
        "reach_address",
        stand_in(notices.reach_address, lambda *a, **k: asked.update(k) or None),
    )
    channel = SimpleNamespace(code="email", address=notices.email_address)
    notices.address_for(None, None, None, channel, None)
    assert asked["proved_only"] is True


def test_somebody_suspended_is_reached_only_where_a_leaver_is(
    holds, monkeypatch: pytest.MonkeyPatch
) -> None:
    holds(channels.Held("ada@private.example", proved=True, by_person=True))
    monkeypatch.setattr(
        access_holds,
        "suspended",
        stand_in(access_holds.suspended, lambda *_: {_PERSON}),
    )
    monkeypatch.setattr(notices, "company_domains", lambda *_: {"work.example"})
    monkeypatch.setattr(notices, "staff_address", lambda *_: False)
    assert _reach(_Db("ada@work.example")) == "ada@private.example"
    assert _reach(_Db("ada@work.example"), customer=True) == "ada@work.example"


@pytest.mark.parametrize("category", ["notice", "marketing"])
def test_switched_off_the_sign_in_address_only_if_they_confirmed_it(
    holds, category
) -> None:
    # written by staff, or verified by a colleague, is not their own word
    for said in ({"noted": True}, {"proved": True}):
        holds(channels.Held("Work@example.com", agreed=True, **said))
        db = _Db("work@example.com", on=False)
        assert _reach(db, category=category) is None
    holds(channels.Held("work@example.com", proved=True, by_person=True, agreed=True))
    db = _Db("work@example.com", on=False)
    assert _reach(db, category=category) == "work@example.com"


def test_switched_off_another_noted_address_comes_first(holds) -> None:
    holds(
        channels.Held("work@example.com", proved=True, by_person=True, main=True),
        channels.Held("home@example.com", noted=True),
    )
    assert _reach(_Db("work@example.com", on=False)) == "home@example.com"
