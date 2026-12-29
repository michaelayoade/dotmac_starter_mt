"""Saying who charges a service: off until turned on, a right nobody holds,
and what was said twice is done once.

Not run: testing is off."""

from __future__ import annotations

import tomllib
import uuid
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_subscriptions import declared, handover, pages
from dotmac_subscriptions.definitions import SAY_CHARGED_RIGHT
from dotmac_subscriptions.handover import Day, Said, digest, said_from
from dotmac_subscriptions.settings import HANDOVER_ALLOWED, HANDOVER_OWN_BY_ANOTHER

TENANT, SERVICE = uuid.uuid4(), uuid.uuid4()
_PACK = (
    Path(__file__).parents[2]
    / "packages/dotmac-staff-workspace/src/dotmac_staff_workspace/packs/standard.toml"
)
CTX = SimpleNamespace(db=None, tenant_id=TENANT)


def test_it_starts_off() -> None:
    assert HANDOVER_ALLOWED.default is False
    # and no second person is compulsory
    assert HANDOVER_OWN_BY_ANOTHER.default is False


def test_the_right_is_given_by_name_only() -> None:
    (said,) = (
        one for one in declared.base.permissions if one.code == SAY_CHARGED_RIGHT
    )
    pack = tomllib.loads(_PACK.read_text(encoding="utf-8"))
    by_name = {
        role["slug"]
        for role in pack["role"]
        if SAY_CHARGED_RIGHT in role.get("rights", ())
    }

    assert said.sensitive is True
    assert by_name == {"admin", "head_of_finance"}
    # and each sees what they move
    for role in pack["role"]:
        if role["slug"] in by_name:
            assert "subscriptions.subscription.read" in role["rights"]
    assert SAY_CHARGED_RIGHT not in pack["nobody"]


@pytest.mark.parametrize(
    ("here", "on", "word"),
    [(False, True, handover.NOBODY_CHARGES), (True, False, handover.OFF)],
    ids=["nobody charges", "off"],
)
def test_what_is_missing_is_said(monkeypatch, here, on, word) -> None:
    monkeypatch.setattr(handover, "charged_here", lambda: here)
    monkeypatch.setattr(
        handover, "_setting", stand_in(handover._setting, lambda *a: on)
    )

    found = handover.plan(CTX, SimpleNamespace(), Said("last_day", "seen"))

    assert found.problems == [word]
    assert not found.days


def test_why_and_who_dont_make_it_another_saying() -> None:
    day = Day(date(2027, 1, 14))

    assert digest(SERVICE, Said("last_day", "a", day=day)) == digest(
        SERVICE, Said("last_day", "b", day=day, reference="theirs")
    )


@pytest.mark.parametrize(
    "other",
    [
        Said("last_day", "a", day=Day(date(2027, 1, 15))),
        Said("last_day", "a", day=Day(date(2027, 1, 14), 1)),
        Said("last_day", "a", day=Day(date(2027, 1, 14)), one_time="here"),
        Said("last_day", "a", day=Day(date(2027, 1, 14)), pause_included=True),
        Said("elsewhere", "a"),
    ],
)
def test_other_content_is_another_saying(other: Said) -> None:
    first = Said("last_day", "a", day=Day(date(2027, 1, 14)))

    assert digest(SERVICE, first) != digest(SERVICE, other)


def test_the_form_and_a_line_of_its_own() -> None:
    line = uuid.uuid4()

    every = said_from({"answer": "last_day", "why": "w", "last_day": "2027-01-14"})
    one = said_from(
        {"answer": "last_day", "last_day": date(2027, 1, 14), "line": str(line)}
    )

    assert every.day == Day(date(2027, 1, 14)) and not every.lines
    assert one.day is None and one.lines == {line: Day(date(2027, 1, 14))}


def test_charged_here_since_a_said_day() -> None:
    said = SimpleNamespace(elsewhere_periods=0)
    asked = SimpleNamespace(elsewhere_periods=None)

    assert handover.charged_since([asked, said, asked]) is True
    assert handover.charged_since([asked, said, said]) is False
    assert handover.charged_since([asked]) is False


def test_a_repeat_writes_nothing(monkeypatch) -> None:
    said = Said("last_day", "seen", day=Day(date(2027, 1, 14)), reference="R-1")
    monkeypatch.setattr(
        handover, "take_turn", stand_in(handover.take_turn, lambda *a: None)
    )
    monkeypatch.setattr(
        handover,
        "_locked",
        stand_in(handover._locked, lambda *a: SimpleNamespace(charged_elsewhere=False)),
    )
    monkeypatch.setattr(
        handover,
        "by_reference",
        stand_in(
            handover.by_reference,
            lambda *a: SimpleNamespace(digest=digest(SERVICE, said)),
        ),
    )

    # no database behind the context: a write would fail
    assert handover.say(CTX, SERVICE, said) is False


def test_a_reference_says_one_thing(monkeypatch) -> None:
    monkeypatch.setattr(
        handover, "take_turn", stand_in(handover.take_turn, lambda *a: None)
    )
    monkeypatch.setattr(
        handover, "_locked", stand_in(handover._locked, lambda *a: SimpleNamespace())
    )
    monkeypatch.setattr(
        handover,
        "by_reference",
        stand_in(handover.by_reference, lambda *a: SimpleNamespace(digest="other")),
    )

    with pytest.raises(handover.ActionRefused) as refused:
        handover.say(CTX, SERVICE, Said("elsewhere", "w", reference="R-1"))

    assert refused.value.word == handover.OTHER_CONTENT


def test_the_press_asks_that_right_alone() -> None:
    (press,) = (
        one
        for one in pages.SUBSCRIPTION.kind.declared.spec.actions
        if one.code == "charged_by"
    )

    assert press.permission == SAY_CHARGED_RIGHT


@pytest.mark.parametrize("prepaid", [True, False], ids=["paid ahead", "after use"])
@pytest.mark.parametrize(
    "billed", [None, date(2027, 2, 1)], ids=["never billed", "billed to 31 January"]
)
def test_nothing_was_charged_elsewhere_after_what_is_billed_here(
    monkeypatch, prepaid, billed
) -> None:
    key = uuid.uuid4()
    monkeypatch.setattr(
        handover, "_ever_said", stand_in(handover._ever_said, lambda *a: False)
    )
    monkeypatch.setattr(
        handover, "_prepaid", stand_in(handover._prepaid, lambda *a: prepaid)
    )
    monkeypatch.setattr(handover, "company_day", lambda *a: date(2027, 1, 10))
    monkeypatch.setattr(handover, "_asked", stand_in(handover._asked, lambda *a: []))
    monkeypatch.setattr(
        handover, "billed_to", stand_in(handover.billed_to, lambda *a: billed)
    )
    contract = SimpleNamespace(
        charged_elsewhere=True,
        started_on=date(2027, 1, 1),
        status="active",
        id=uuid.uuid4(),
    )
    found = handover.Plan()
    ctx = SimpleNamespace(db=None, tenant_id=TENANT, now=None)

    handover._plan_nothing(ctx, contract, Said("nothing", "w"), [], [key], found)

    # paid ahead: from today; after use: from the start; never inside billed days
    plain = date(2027, 1, 10) if prepaid else date(2027, 1, 1)
    assert found.days == {key: (billed or plain, 0)}


@pytest.mark.parametrize(
    ("first_open", "last"),
    [(None, None), (date(2027, 2, 1), date(2027, 1, 31))],
    ids=["never billed", "paid to 31 January"],
)
def test_what_is_billed_here_when_it_goes(monkeypatch, first_open, last) -> None:
    key = uuid.uuid4()
    monkeypatch.setattr(
        handover,
        "_versions_and_lines",
        stand_in(handover._versions_and_lines, lambda *a: ([], [key])),
    )
    monkeypatch.setattr(handover, "_asked", stand_in(handover._asked, lambda *a: []))
    monkeypatch.setattr(
        handover, "billed_to", stand_in(handover.billed_to, lambda *a: first_open)
    )

    assert handover.billed_up_to(None, TENANT, SERVICE) == {key: last}


@pytest.mark.parametrize(
    ("asked", "own", "others", "refused"),
    [
        (False, True, True, False),
        (True, True, True, True),
        (True, True, False, False),
        (True, False, True, False),
    ],
    ids=["off", "own, somebody else can", "own, nobody else can", "another's"],
)
def test_saying_it_of_your_own_service(
    monkeypatch, asked, own, others, refused
) -> None:
    actor = uuid.uuid4()
    monkeypatch.setattr(
        handover, "_setting", stand_in(handover._setting, lambda *a: asked)
    )
    monkeypatch.setattr(
        handover,
        "active_with",
        stand_in(
            handover.active_with,
            lambda *a: {actor, uuid.uuid4()} if others else {actor},
        ),
    )
    customer = actor if own else uuid.uuid4()
    ctx = SimpleNamespace(
        db=SimpleNamespace(scalar=lambda *a: customer),
        tenant_id=TENANT,
        actor_id=str(actor),
    )

    contract = SimpleNamespace(customer_id=uuid.uuid4())

    assert handover._own_service(ctx, contract) is refused
