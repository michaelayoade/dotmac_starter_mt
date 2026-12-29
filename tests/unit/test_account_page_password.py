"""A password changed on one's own account page is told once; without an address
the tries are counted by the person's own id. Written new, not run."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from dotmac_staff_workspace.access import account
from dotmac_staff_workspace.signin.limits import Verdict

_NEW = "long enough pass"
_FORM = {"current": "old", "password": _NEW, "confirm": _NEW}


def _press(monkeypatch: pytest.MonkeyPatch, *, right: bool) -> list[str]:
    told: list[str] = []
    monkeypatch.setattr(account, "_page", lambda *a, **k: "page")
    monkeypatch.setattr(
        account,
        "count_attempt",
        lambda *a: SimpleNamespace(verdict=Verdict.GO_ON),
    )
    monkeypatch.setattr(account, "passed", lambda *a: None)
    monkeypatch.setattr(account, "verify_password", lambda *a: right)
    monkeypatch.setattr(account, "hash_password", lambda new: "hash")
    monkeypatch.setattr(account, "current_session_policy", MagicMock())
    monkeypatch.setattr(account.sessions, "own_sessions", lambda *a, **k: [])
    monkeypatch.setattr(account.second_factor, "end_devices", lambda *a, **k: None)
    monkeypatch.setattr(account, "write_audit_event", lambda *a, **k: None)
    monkeypatch.setattr(
        account.account_notices, "tell", lambda db, t, p, what: told.append(what)
    )
    who = SimpleNamespace(id=uuid4(), email="pat@example.com")
    account.change_password(MagicMock(), MagicMock(), who, who, _FORM)
    return told


@pytest.mark.parametrize(("right", "said"), [(True, ["password"]), (False, [])])
def test_a_changed_password_is_told(
    monkeypatch: pytest.MonkeyPatch, right: bool, said: list[str]
) -> None:
    assert _press(monkeypatch, right=right) == said


def test_two_without_an_address_do_not_share_their_tries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    counted: list[str] = []

    def count(request: object, db: object, tenant: object, name: str) -> object:
        counted.append(name)
        return SimpleNamespace(verdict=Verdict.WAIT)

    monkeypatch.setattr(account, "count_attempt", count)
    monkeypatch.setattr(account, "_page", lambda *a, **k: "page")
    two = [SimpleNamespace(id=uuid4(), email=None) for _ in range(2)]
    for who in two:
        account.change_password(None, None, who, who, _FORM)

    assert counted == [str(who.id) for who in two]
