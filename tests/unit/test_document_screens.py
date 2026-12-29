"""The issued-documents list: who sees which document, and a letter's text."""

from __future__ import annotations

from uuid import uuid4

from dotmac_document_rendering import screens
from sqlalchemy.dialects import postgresql


def _sql(condition) -> str:
    return str(condition.compile(dialect=postgresql.dialect()))


def test_a_kind_nobody_declared_is_shown_to_nobody(monkeypatch):
    monkeypatch.setattr(screens, "_declared", lambda: {})
    assert "false" in _sql(screens._may_see(None, uuid4(), uuid4(), lambda _: True))


def test_a_person_sees_only_the_kinds_they_may_open(monkeypatch):
    access = screens.IssuedAccess("claims.claim", "Claim", "claims.read")
    monkeypatch.setattr(screens, "_declared", lambda: {access.code: access})
    refused = screens._may_see(None, uuid4(), uuid4(), lambda _: False)
    allowed = screens._may_see(None, uuid4(), uuid4(), lambda _: True)
    assert "false" in _sql(refused) and "record_type" in _sql(allowed)


def test_what_is_typed_into_a_letter_is_never_markup():
    page = screens.letter_html("<b>", "<img src=http://example.com/x>\n\ntwo")
    assert "<img" not in page and "<b>" not in page and page.count("<p>") == 2
