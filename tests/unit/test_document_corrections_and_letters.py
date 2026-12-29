"""A correction points to the old document; a letter goes by the messages road."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

from dotmac_documents import letters


def test_a_letter_is_declared_by_documents_and_is_never_too_old():
    assert letters.LETTER.code.startswith("documents.")
    assert letters.LETTER.stale_after_hours == 0
    assert "template_studio" in letters.module_with_letters.dependencies


def test_a_letter_sends_the_issued_document(monkeypatch):
    seen = {}

    def raised(db, tenant_id, notice, **kw):
        seen.update(kw)
        return 1

    monkeypatch.setattr(letters, "raise_notice", raised)
    document = SimpleNamespace(id=uuid4(), number="LTR-7")
    letters.send_letter(
        None, uuid4(), document=document, filename="l.pdf", recipients=[uuid4()]
    )
    [attachment] = seen["attachments"]
    assert (attachment.kind, attachment.ref) == ("issued_document", str(document.id))
    assert seen["key"] == f"letter:{document.id}"
