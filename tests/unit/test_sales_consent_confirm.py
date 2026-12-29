"""A yes that doesn't count yet is asked to be confirmed, once, and counts only
by the press on the page."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_kernel import channels
from dotmac_kernel.access_links import LinkRefused
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_sales import consent_confirm, definitions, intake, public_intake, settings
from dotmac_sales.models import Lead

_ADDRESS = "made.up@example.test"


class _Db:
    def __init__(self, row: Any, asked_before: bool = False) -> None:
        self.row = row
        self.asked_before = asked_before
        self.lead = SimpleNamespace(party_id=uuid4())
        #: the contact rows of the company; None: the address is on the lead's
        #: person, in use, as typed
        self.ways: list[Any] | None = None

    def scalars(self, statement: Any) -> Any:
        """The contact rows the query's own person, channels and value name."""
        asked = statement.compile().params
        person = asked["party_id_1"]
        kinds, value = asked["channel_type_1"], asked["normalized_value_1"]
        ways = self.ways
        if ways is None:
            ways = [_way(person, kinds[0], value)]
        found = [
            one
            for one in ways
            if one.party_id == person
            and one.channel_type in kinds
            and one.normalized_value == value
        ]
        return SimpleNamespace(all=lambda: found)

    def get(self, model: Any, _key: Any) -> Any:
        return self.lead if model is Lead else self.row

    def execute(self, _statement: Any) -> None:
        return None

    def scalar(self, _statement: Any) -> Any:
        return None  # the day's count; "asked before" is address_asked's to say

    def begin_nested(self) -> Any:
        return nullcontext()

    def flush(self) -> None:
        return None


def _way(person: Any, kind: str, value: str, in_use: bool = True) -> Any:
    return SimpleNamespace(
        party_id=person,
        channel_type=kind,
        normalized_value=value,
        is_active=in_use,
    )


def _row(tenant_id: Any) -> Any:
    return SimpleNamespace(
        tenant_id=tenant_id,
        yes_asked_email=None,
        yes_asked_phone=None,
        yes_asked_channel=None,
        yes_asked_at=None,
        yes_waiting=None,
        yes_not_asked=None,
        lead_id=uuid4(),
        received_at=datetime(2026, 1, 2, tzinfo=UTC),
    )


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []

    class _Sender:
        def send(
            self, _db: Any, _tenant: Any, channel: str, _id: Any, link: str
        ) -> int:
            found.append((channel, link))
            return 1

    monkeypatch.setattr(consent_confirm, "SENDER", [_Sender()])
    monkeypatch.setattr(
        consent_confirm,
        "resolve",
        lambda _db, spec, **k: True if spec is settings.ASK_TO_CONFIRM_YES else 30,
    )
    monkeypatch.setattr(consent_confirm, "agreed_to_marketing", lambda *a: False)
    # the one count per address is party's: here the fake session answers it
    monkeypatch.setattr(
        consent_confirm,
        "address_asked",
        lambda db, *a, **k: not db.asked_before,
    )
    monkeypatch.setattr(
        consent_confirm,
        "make_link",
        stand_in(consent_confirm.make_link, lambda *a, **k: "/link/show#x"),
    )
    monkeypatch.setattr(
        consent_confirm,
        "outside_address",
        lambda _db, _tenant, path: f"https://example.test{path}",
    )
    return found


def test_one_message_to_the_address(sent: list[tuple[str, str]]) -> None:
    tenant_id = uuid4()
    row = _row(tenant_id)
    consent_confirm.ask(_Db(row), tenant_id, uuid4(), [("email", _ADDRESS)])  # type: ignore[arg-type]
    assert sent == [("email", "https://example.test/link/show#x")]
    assert row.yes_asked_email == _ADDRESS


def test_an_address_asked_lately_is_not_asked_again(
    sent: list[tuple[str, str]],
) -> None:
    tenant_id = uuid4()
    db = _Db(_row(tenant_id), asked_before=True)
    consent_confirm.ask(db, tenant_id, uuid4(), [("email", _ADDRESS)])  # type: ignore[arg-type]
    assert sent == []


def test_without_the_app_s_address_nothing_is_sent(
    sent: list[tuple[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(consent_confirm, "outside_address", lambda _d, _t, path: path)
    tenant_id = uuid4()
    consent_confirm.ask(_Db(_row(tenant_id)), tenant_id, uuid4(), [("email", _ADDRESS)])  # type: ignore[arg-type]
    assert sent == []


def test_the_press_counts_the_yes_with_its_day_and_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant_id, enquiry_id = uuid4(), uuid4()
    row = _row(tenant_id)
    row.yes_asked_email = _ADDRESS
    said: dict[str, Any] = {}
    monkeypatch.setattr(consent_confirm, "said_no", lambda *a: set())
    # the yes counts only once it has been said
    monkeypatch.setattr(consent_confirm, "agreed_to_marketing", lambda *a: bool(said))
    monkeypatch.setattr(
        consent_confirm,
        "end_links",
        stand_in(consent_confirm.end_links, lambda *a, **k: None),
    )
    monkeypatch.setattr(
        consent_confirm,
        "say_yes",
        lambda *a, **k: said.update(k) or 1,
    )
    email = consent_confirm.PURPOSES[0]
    assert email.show(_Db(row), tenant_id, enquiry_id) == {"received_at": "2026-01-02"}  # type: ignore[arg-type]
    assert email.act is not None
    db = _Db(row)
    email.act.run(db, tenant_id, enquiry_id, {})  # type: ignore[arg-type]
    assert said["party_id"] == db.lead.party_id
    assert said["source"] == f"confirmed-link:{enquiry_id}"
    assert said["at"] is not None
    assert (said["channel"], said["shown"]) == ("email", True)


@pytest.mark.parametrize("channel", ["sms", "whatsapp"])
def test_a_number_is_asked_by_the_channel_ticked_and_answers_for_it_alone(
    sent: list[tuple[str, str]], monkeypatch: pytest.MonkeyPatch, channel: str
) -> None:
    tenant_id, enquiry_id = uuid4(), uuid4()
    row = _row(tenant_id)
    db = _Db(row)
    consent_confirm.ask(db, tenant_id, enquiry_id, [(channel, "+15550000000")])  # type: ignore[arg-type]
    assert [by for by, _ in sent] == [channel]
    assert (row.yes_asked_phone, row.yes_asked_channel) == ("+15550000000", channel)
    monkeypatch.setattr(consent_confirm, "said_no", lambda *a: set())
    shown = {
        purpose.code.rpartition("_")[2]: purpose.show(db, tenant_id, enquiry_id)  # type: ignore[arg-type]
        for purpose in consent_confirm.PURPOSES
    }
    assert [code for code, page in shown.items() if page] == [channel]


def test_each_channel_of_one_number_is_a_message_of_its_own(
    sent: list[tuple[str, str]],
) -> None:
    tenant_id = uuid4()
    row = _row(tenant_id)
    number = "+15550000000"
    consent_confirm.ask(
        _Db(row),  # type: ignore[arg-type]
        tenant_id,
        uuid4(),
        [("sms", number), ("whatsapp", number)],
    )
    assert [by for by, _ in sent] == ["sms", "whatsapp"]
    assert row.yes_asked_channel == "sms,whatsapp"


def test_an_earlier_no_is_never_lifted(monkeypatch: pytest.MonkeyPatch) -> None:
    tenant_id = uuid4()
    row = _row(tenant_id)
    row.yes_asked_email = _ADDRESS
    monkeypatch.setattr(consent_confirm, "said_no", lambda *a: {_ADDRESS})
    email = consent_confirm.PURPOSES[0]
    assert email.show(_Db(row), tenant_id, uuid4()) is None  # type: ignore[arg-type]
    assert email.act is not None
    with pytest.raises(LinkRefused):
        email.act.run(_Db(row), tenant_id, uuid4(), {})  # type: ignore[arg-type]


def test_the_page_names_nobody_and_opening_is_not_enough() -> None:
    for purpose in consent_confirm.PURPOSES:
        assert purpose.fields == ("received_at",)
        assert not purpose.code_asked and purpose.act is not None
        assert purpose.days == 7


def test_the_company_s_choices_start_as_today() -> None:
    assert settings.CONFIRM_EVERY_YES.default is False
    assert settings.ASK_TO_CONFIRM_YES.default is False
    assert settings.YES_ASK_DAYS.default == 30


def test_switched_off_nothing_is_asked(
    sent: list[tuple[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(consent_confirm, "resolve", lambda *a, **k: False)
    tenant_id = uuid4()
    consent_confirm.ask(_Db(_row(tenant_id)), tenant_id, uuid4(), [("email", _ADDRESS)])  # type: ignore[arg-type]
    assert sent == []


def test_a_stop_pressed_in_a_mailing_is_a_no(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    def stopped(_db: Any, _tenant: Any, **said: Any) -> str:
        asked.append(said["channel"])
        return "unsubscribe"

    monkeypatch.setattr(intake, "suppression_reason", stopped)
    db = SimpleNamespace(scalars=lambda _query: ())
    reach = [("email", _ADDRESS), ("phone", "+15550000000")]
    assert intake.said_no(db, uuid4(), reach) == {v for _, v in reach}  # type: ignore[arg-type]
    assert asked == ["email", "sms"]


def test_past_the_day_s_number_nothing_more_is_asked(
    sent: list[tuple[str, str]],
) -> None:
    tenant_id = uuid4()
    db = _Db(_row(tenant_id))
    db.scalar = lambda _query: 30  # type: ignore[method-assign]  # thirty today
    assert not consent_confirm.ask(db, tenant_id, uuid4(), [("email", _ADDRESS)])  # type: ignore[arg-type]
    assert sent == []
    assert (db.row.yes_waiting, db.row.yes_not_asked) == ("email", "day_limit")


def test_past_the_visitor_s_number_nothing_is_sent_now_or_later(
    sent: list[tuple[str, str]],
) -> None:
    tenant_id = uuid4()
    row = _row(tenant_id)
    consent_confirm.ask(
        _Db(row),  # type: ignore[arg-type]
        tenant_id,
        uuid4(),
        [("email", _ADDRESS)],
        may=False,
    )
    assert sent == []
    assert (row.yes_waiting, row.yes_not_asked) == (None, "visitor_limit")


def test_one_who_waited_is_asked_and_waits_no_more(
    sent: list[tuple[str, str]],
) -> None:
    tenant_id = uuid4()
    row = _row(tenant_id)
    row.yes_waiting, row.yes_not_asked = "email", "day_limit"
    assert consent_confirm.ask(_Db(row), tenant_id, uuid4(), [("email", _ADDRESS)])  # type: ignore[arg-type]
    assert len(sent) == 1
    assert (row.yes_waiting, row.yes_not_asked) == (None, None)


def test_a_visitor_starts_with_three_a_day() -> None:
    assert settings.YES_ASKS_A_VISITOR.default == 3


@pytest.mark.parametrize(("stopped", "word"), [(True, "withdrawn"), (False, None)])
def test_the_lead_says_withdrawn_after_a_stop_in_a_mailing(
    monkeypatch: pytest.MonkeyPatch, stopped: bool, word: str | None
) -> None:
    """The stop is on the list of stops, not on the contact: the word under the
    lead reads both."""
    lead_id, party_id = uuid4(), uuid4()
    rows = [_entry(lead_id, party_id, email=_ADDRESS)]
    ways = _Db(None)
    ways.ways = [_way(party_id, "email", _ADDRESS)]
    monkeypatch.setattr(definitions, "agreed_to_marketing", lambda *a: False)
    monkeypatch.setattr(definitions, "withdrew_marketing", lambda *a: False)
    db = SimpleNamespace(
        execute=lambda _query: rows,
        scalar=lambda _query: uuid4() if stopped else None,
        scalars=ways.scalars,
    )
    scope = SimpleNamespace(tenant_id=uuid4())
    said = definitions._said_yes(db, scope, [lead_id], None)
    assert said == {lead_id: word or "not confirmed"}


def test_a_number_channel_has_a_box_only_where_a_link_exists_for_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(intake, "YES_ASKED", [consent_confirm.ask])
    monkeypatch.setattr(public_intake, "resolve", lambda *a, **k: True)

    def boxed(code: str) -> bool:
        channel = channels.Channel(code, code, channels.PHONE, marketing=True)
        return public_intake._yes_per_channel(None, uuid4(), channel)  # type: ignore[arg-type]

    assert boxed("sms") and boxed("whatsapp")
    assert not boxed("later_channel")


@pytest.mark.parametrize(
    "since", ["corrected", "ended", "moved", "channel ended, phone row in use"]
)
def test_an_address_no_longer_theirs_is_not_brought_back(
    monkeypatch: pytest.MonkeyPatch, since: str
) -> None:
    tenant_id, enquiry_id = uuid4(), uuid4()
    row = _row(tenant_id)
    row.yes_asked_phone, row.yes_asked_channel = "+15550000000", "sms"
    db = _Db(row)
    theirs, number = db.lead.party_id, row.yes_asked_phone
    db.ways = {
        "corrected": [_way(theirs, "phone", "+15550000001")],
        "ended": [_way(theirs, "phone", number, in_use=False)],
        "moved": [
            _way(theirs, "phone", number, in_use=False),
            _way(uuid4(), "phone", number),
        ],
        "channel ended, phone row in use": [
            _way(theirs, "phone", number),
            _way(theirs, "sms", number, in_use=False),
        ],
    }[since]
    monkeypatch.setattr(consent_confirm, "said_no", lambda *a: set())
    monkeypatch.setattr(consent_confirm, "agreed_to_marketing", lambda *a: False)
    said: list[Any] = []
    monkeypatch.setattr(consent_confirm, "say_yes", lambda *a, **k: said.append(k))
    sms = next(one for one in consent_confirm.PURPOSES if one.code.endswith("_sms"))
    assert sms.show(db, tenant_id, enquiry_id) is None  # type: ignore[arg-type]
    assert consent_confirm.still_asked(db, tenant_id, enquiry_id, "sms") is None  # type: ignore[arg-type]
    assert sms.act is not None
    with pytest.raises(LinkRefused):
        sms.act.run(db, tenant_id, enquiry_id, {})  # type: ignore[arg-type]
    assert said == []


def test_a_number_whose_phone_row_stands_is_asked_about(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant_id, enquiry_id = uuid4(), uuid4()
    row = _row(tenant_id)
    row.yes_asked_phone, row.yes_asked_channel = "+15550000000", "sms"
    db = _Db(row)
    db.ways = [_way(db.lead.party_id, "phone", row.yes_asked_phone)]
    monkeypatch.setattr(consent_confirm, "said_no", lambda *a: set())
    monkeypatch.setattr(consent_confirm, "agreed_to_marketing", lambda *a: False)
    found = consent_confirm.still_asked(db, tenant_id, enquiry_id, "sms")  # type: ignore[arg-type]
    assert found == "+15550000000"


def _entry(
    lead_id: Any,
    party_id: Any,
    *,
    email: str | None = None,
    phone: str | None = None,
    asked: str | None = None,
) -> tuple[Any, ...]:
    """A form's entry as the lead's word reads it."""
    at = datetime(2026, 1, 2, tzinfo=UTC)
    return (lead_id, party_id, email, phone, at, asked, None)


@pytest.mark.parametrize(
    ("since", "what"),
    [
        ("corrected", "the e-mail address"),
        ("never recorded", "the phone number"),
        ("channel ended", "the phone number"),
    ],
)
def test_the_lead_says_why_nobody_can_be_asked(
    monkeypatch: pytest.MonkeyPatch, since: str, what: str
) -> None:
    lead_id, party_id = uuid4(), uuid4()
    number = "+15550000000"
    ways = _Db(None)
    if since == "corrected":
        entry = _entry(lead_id, party_id, email=_ADDRESS)
        ways.ways = [_way(party_id, "email", f"not-{_ADDRESS}")]
    elif since == "never recorded":
        entry = _entry(lead_id, party_id, phone=number)
        ways.ways = []
    else:
        entry = _entry(lead_id, party_id, phone=number, asked="sms")
        ways.ways = [
            _way(party_id, "phone", number),
            _way(party_id, "sms", number, in_use=False),
        ]
    monkeypatch.setattr(definitions, "agreed_to_marketing", lambda *a: False)
    monkeypatch.setattr(definitions, "withdrew_marketing", lambda *a: False)
    db = SimpleNamespace(
        execute=lambda _query: [entry],
        scalar=lambda _query: None,
        scalars=ways.scalars,
    )
    said = definitions._said_yes(db, SimpleNamespace(tenant_id=uuid4()), [], None)
    assert said == {
        lead_id: f"Said yes on the form, 2026-01-02; not confirmed: {what} is not "
        "in use on this person's page"
    }


def test_a_waiting_address_no_longer_theirs_leaves_the_list_uncounted(
    sent: list[tuple[str, str]],
) -> None:
    tenant_id = uuid4()
    row = _row(tenant_id)
    row.yes_waiting, row.yes_not_asked = "email,sms", "day_limit"
    db = _Db(row)
    db.ways = [_way(db.lead.party_id, "phone", "+15550000000")]
    counted: list[Any] = []
    db.scalar = counted.append  # type: ignore[method-assign]
    pairs = [("email", _ADDRESS), ("sms", "+15550000000")]
    consent_confirm.ask(db, tenant_id, uuid4(), pairs)  # type: ignore[arg-type]
    assert [by for by, _ in sent] == ["sms"]
    assert len(counted) == 1, "the day's number was counted for the other one"
    assert (row.yes_waiting, row.yes_not_asked) == (None, None)
