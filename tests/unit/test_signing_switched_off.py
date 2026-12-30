"""With the signing link switched off, nothing is signed and copies stay
readable. Written, not run."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_commercial_agreements import web
from dotmac_kernel.exceptions import NotFoundError


def test_signing_is_refused_and_signed_copies_stay(monkeypatch) -> None:
    monkeypatch.setattr(web, "link_open", lambda *_: False)
    with pytest.raises(NotFoundError):
        web._signing_on(None, uuid4())

    copy = SimpleNamespace(id=uuid4(), order_ref="O1", withdrawn_at=None)
    waiting = SimpleNamespace(label="Order 2")
    monkeypatch.setattr(web.signature, "own", lambda *_, **__: [copy])
    monkeypatch.setattr(web, "_signable", lambda *_: {"O2": (waiting, object())})
    monkeypatch.setattr(web, "_words", lambda *_: {})
    monkeypatch.setattr(web, "surface_path", lambda _, name, **__: name)
    monkeypatch.setattr(web, "_render", lambda _, __, context: context)
    shown = web.agreements(
        None, SimpleNamespace(id=uuid4()), None, SimpleNamespace(id=uuid4())
    )
    assert shown["open"] == []
    assert shown["signed"] == [(copy, "O1", "agreement_copy")]
