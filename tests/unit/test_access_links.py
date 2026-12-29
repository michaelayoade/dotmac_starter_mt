"""A link to one record for somebody without an account. Written, not run."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from dotmac_kernel import access_links
from dotmac_kernel.access_links import HeldAddress, LinkError, LinkPurpose
from dotmac_kernel.models import AccessLink, Tenant
from dotmac_kernel.security import hash_token
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select
from sqlalchemy.orm import Session

_HELD = {"address": "payer@example.test"}


def _purpose(**said: object) -> LinkPurpose:
    given: dict = {
        "code": "shop.receipt",
        "title": LocalizedText("shop.receipt", "Receipt"),
        "right": "shop.send",
        "kind": "receipt",
        "fields": ("number",),
        "show": lambda db, tenant_id, record_id: {"number": "R1", "note": "no"},
        "address_of": lambda db, tenant_id, record_id: HeldAddress(
            _HELD["address"], datetime.now(UTC) - timedelta(days=30)
        ),
    }
    # the link itself is under test here; its switch: test_outside_switches
    given["always_open"] = True
    return LinkPurpose(**{**given, **said})


@pytest.mark.parametrize(
    "said",
    [
        {"fields": ()},
        {"address_of": None},
        {"code_asked": False},
        {"code_asked": False, "address_of": None, "fact_of": lambda *_: "7"},
        {
            "code_asked": False,
            "address_of": None,
            "documents": {"pdf": (LocalizedText("shop.pdf", "PDF"), lambda *_: None)},
        },
    ],
)
def test_a_wrong_purpose_stops_the_start(said: dict) -> None:
    with pytest.raises(LinkError):
        _purpose(**said)


def _link(db: Session, tenant_id, token: str) -> AccessLink:
    link = AccessLink(
        tenant_id=tenant_id,
        purpose="shop.receipt",
        record_id=uuid4(),
        address=_HELD["address"],
        token_hash=hash_token(token),
        ends_at=datetime.now(UTC) + timedelta(days=1),
    )
    db.add(link)
    db.flush()
    return link


@pytest.fixture
def composed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(access_links._PURPOSES, "shop.receipt", _purpose())
    monkeypatch.setitem(_HELD, "address", "payer@example.test")
    monkeypatch.setattr(
        access_links, "_note", stand_in(access_links._note, lambda *_, **__: None)
    )


def _take(db, tenant_id, token: str, code: str, browser: str = "mine"):
    return access_links.take_code(
        db,
        tenant_id=tenant_id,
        token=token,
        browser=browser,
        code=code,
        fact="",
        client="",
    )


def test_the_code_opens_only_in_the_browser_that_asked(
    db: Session, tenant_row: Tenant, composed: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(access_links.secrets, "randbelow", lambda _: 123456)
    sent: list[str] = []
    monkeypatch.setattr(
        access_links,
        "_mail",
        stand_in(access_links._mail, lambda *_, **said: sent.append("x")),
    )
    _link(db, tenant_row.id, "t")
    access_links.send_code(
        db, tenant_id=tenant_row.id, token="t", browser="mine", client=""
    )
    assert sent == ["x"]
    assert _take(db, tenant_row.id, "t", "123456", browser="other") is None
    visit = _take(db, tenant_row.id, "t", "123456")
    assert visit is not None
    assert _take(db, tenant_row.id, "t", "123456") is None  # used
    opened = access_links.open_link(
        db, tenant_id=tenant_row.id, value=visit, visit=True, client=""
    )
    assert opened is not None and opened.values == {"number": "R1"}
    # the link alone never opens a coded purpose
    assert (
        access_links.open_link(
            db, tenant_id=tenant_row.id, value="t", visit=False, client=""
        )
        is None
    )


def test_a_sent_link_switched_off_is_no_longer_open(
    db: Session, tenant_row: Tenant, composed: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(access_links.secrets, "randbelow", lambda _: 123456)
    monkeypatch.setattr(
        access_links, "_mail", stand_in(access_links._mail, lambda *_, **__: None)
    )
    _link(db, tenant_row.id, "t")
    access_links.send_code(
        db, tenant_id=tenant_row.id, token="t", browser="mine", client=""
    )
    visit = _take(db, tenant_row.id, "t", "123456")
    assert visit is not None
    asked = {"tenant_id": tenant_row.id, "value": visit, "visit": True, "client": ""}
    monkeypatch.setattr(access_links, "link_open", lambda *_: False)
    assert access_links.open_link(db, **asked) is None
    # switching off ends no link: within its days it works again
    monkeypatch.setattr(access_links, "link_open", lambda *_: True)
    assert access_links.open_link(db, **asked) is not None


def test_wrong_tries_end_the_link(
    db: Session, tenant_row: Tenant, composed: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(access_links.secrets, "randbelow", lambda _: 123456)
    monkeypatch.setattr(
        access_links, "_mail", stand_in(access_links._mail, lambda *_, **__: None)
    )
    link = _link(db, tenant_row.id, "t")
    for _ in range(2):
        access_links.send_code(
            db, tenant_id=tenant_row.id, token="t", browser="mine", client=""
        )
        for _ in range(5):
            assert _take(db, tenant_row.id, "t", "000000") is None
    db.refresh(link)
    assert link.ended_reason == "wrong_tries"


def test_a_changed_address_ends_the_link(
    db: Session, tenant_row: Tenant, composed: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[str] = []
    monkeypatch.setattr(
        access_links,
        "_mail",
        stand_in(access_links._mail, lambda *_, **said: told.append(said["address"])),
    )
    _link(db, tenant_row.id, "t")
    monkeypatch.setitem(_HELD, "address", "somebody@example.test")
    access_links.send_code(
        db, tenant_id=tenant_row.id, token="t", browser="mine", client=""
    )
    assert told == ["payer@example.test"]  # the old address, and no code
    assert db.scalar(select(AccessLink.ended_reason)) == "address_changed"


def _asking_the_reference(monkeypatch: pytest.MonkeyPatch) -> None:
    """A purpose with no number on record: only the press's reference fits."""
    monkeypatch.setitem(
        access_links._PURPOSES,
        "shop.receipt",
        _purpose(fact_of=lambda *_: [], reference_fact=True),
    )
    monkeypatch.setattr(access_links.secrets, "randbelow", lambda _: 123456)
    monkeypatch.setattr(
        access_links, "_mail", stand_in(access_links._mail, lambda *_, **__: None)
    )


def _answer(db, tenant_id, fact: str):
    return access_links.take_code(
        db,
        tenant_id=tenant_id,
        token="t",
        browser="mine",
        code="123456",
        fact=fact,
        client="",
    )


def test_the_presss_reference_answers_and_a_wrong_one_does_not(
    db: Session, tenant_row: Tenant, composed: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _asking_the_reference(monkeypatch)
    link = _link(db, tenant_row.id, "t")
    reference = access_links.live_reference(
        db, tenant_id=tenant_row.id, purpose=link.purpose, record_id=link.record_id
    )
    assert reference == access_links.reference_of(link.id)
    assert len(reference) == 8
    access_links.send_code(
        db, tenant_id=tenant_row.id, token="t", browser="mine", client=""
    )
    assert _answer(db, tenant_row.id, "") is None
    wrong = "00000000" if reference != "00000000" else "11111111"
    assert _answer(db, tenant_row.id, wrong) is None
    assert _answer(db, tenant_row.id, reference.lower()) is not None


def test_a_question_taken_back_answers_like_no_link(
    db: Session, tenant_row: Tenant, composed: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _asking_the_reference(monkeypatch)
    link = _link(db, tenant_row.id, "t")
    access_links.send_code(
        db, tenant_id=tenant_row.id, token="t", browser="mine", client=""
    )
    assert access_links.take_back(
        db, tenant_id=tenant_row.id, link_id=link.id, by=uuid4(), asked=True
    )
    assert _answer(db, tenant_row.id, access_links.reference_of(link.id)) is None
    db.refresh(link)
    assert link.ended_reason == "taken_back"
    assert (
        access_links.open_link(
            db, tenant_id=tenant_row.id, value="t", visit=False, client=""
        )
        is None
    )
