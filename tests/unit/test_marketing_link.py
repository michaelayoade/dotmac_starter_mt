"""The link a writer puts in a mailing's text."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_campaigns import mailing_link, sending

_PAGE = uuid4()


def _db(campaign: object) -> object:
    return SimpleNamespace(get=lambda model, key: campaign)


def _row(**more: object) -> SimpleNamespace:
    held = {"tenant_id": 1, "marketing_campaign_id": uuid4(), "link_page": None}
    return SimpleNamespace(**{**held, **more})


def _set(
    monkeypatch: pytest.MonkeyPatch, pages: list[tuple[object, ...]], base: str
) -> None:
    monkeypatch.setattr(mailing_link, "writes_link", lambda db, row: True)
    monkeypatch.setattr(mailing_link, "open_landings", lambda db, tenant: pages)
    monkeypatch.setattr(mailing_link, "app_address", lambda db, t: base)


def test_the_link_carries_the_campaigns_code_and_nothing_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set(monkeypatch, [(_PAGE, "Contact", "/f/contact", None)], "https://example.com")
    row = _row()
    db = _db(SimpleNamespace(tenant_id=1, code="drive"))
    assert mailing_link.link_of(db, row) == "https://example.com/f/contact?c=drive"
    assert mailing_link.missing(db, row) == ""


def test_a_link_that_cannot_be_filled_says_why(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = _db(SimpleNamespace(tenant_id=1, code="drive"))
    two = [(_PAGE, "One", "/1", None), (uuid4(), "Two", "/2", None)]
    _set(monkeypatch, two, "https://example.com")
    assert mailing_link.missing(db, _row()) == mailing_link.WHICH_PAGE
    assert mailing_link.missing(db, _row(link_page=str(_PAGE))) == ""
    assert (
        mailing_link.missing(db, _row(marketing_campaign_id=None))
        == mailing_link.NO_CAMPAIGN
    )
    _set(monkeypatch, [], "https://example.com")
    assert mailing_link.missing(db, _row()) == mailing_link.NO_PAGE
    _set(monkeypatch, two[:1], "")
    assert mailing_link.missing(db, _row()) == mailing_link.NO_ADDRESS


def test_a_campaigns_mailing_without_the_link_gets_a_remark_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mailing_link, "writes_link", lambda db, row: False)
    assert mailing_link.remark(None, _row()) == mailing_link.NOT_WRITTEN
    assert mailing_link.remark(None, _row(marketing_campaign_id=None)) == ""
    assert mailing_link.missing(None, _row()) == ""


def test_only_marketing_messages_offer_the_link() -> None:
    assert all("link" in one.variables for one in sending.MESSAGES.values())
    assert all("link" not in one.variables for one in sending.SERVICE_MESSAGES.values())
