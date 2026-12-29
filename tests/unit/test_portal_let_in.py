"""A portal access works only while somebody lets the person in, and shows
only what the company switched on. Not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import portal_auth
from dotmac_kernel.lists import SUPPLIERS_SEE


def test_a_person_nobody_lets_in_has_no_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = (object(), SimpleNamespace(id=uuid4()))
    db = SimpleNamespace(execute=lambda q: SimpleNamespace(first=lambda: row))
    monkeypatch.setitem(portal_auth._LETS_IN, "installer", lambda *a: False)
    assert portal_auth._access(db, uuid4(), "installer") is None
    monkeypatch.setitem(portal_auth._LETS_IN, "installer", lambda *a: True)
    assert portal_auth._access(db, uuid4(), "installer") == row


def test_a_switched_right_is_held_back_until_switched_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shown = frozenset({"procurement.order.installer", "work_orders.visit.installer"})
    monkeypatch.setattr(portal_auth, "audience_rights", lambda audience: shown)
    monkeypatch.setattr(
        portal_auth, "_SWITCHED", {("procurement", "installer"): SUPPLIERS_SEE}
    )
    admission = portal_auth.admission_right("installer")
    assert portal_auth.rights_of("installer") == {
        admission,
        "work_orders.visit.installer",
    }
    monkeypatch.setattr(portal_auth, "resolve", lambda *a, **k: True)
    assert portal_auth.rights_of("installer", object(), uuid4()) == shown | {admission}
