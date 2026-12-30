"""A second step somebody sets up for themselves: only who has none and is not
required to have one, and has a password to show. Written new, not run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_staff_workspace.access import account
from dotmac_staff_workspace.signin import web


@pytest.mark.parametrize(
    ("password", "enrolled", "required", "open_"),
    [
        (True, False, False, True),
        (False, False, False, False),
        (True, True, False, False),
        (True, False, True, False),  # enrols at sign-in, with an enrolment code
    ],
)
def test_who_may_set_one_up(
    monkeypatch: pytest.MonkeyPatch,
    password: bool,
    enrolled: bool,
    required: bool,
    open_: bool,
) -> None:
    monkeypatch.setattr(
        account,
        "_credential",
        stand_in(account._credential, lambda *_: object() if password else None),
    )
    monkeypatch.setattr(
        account,
        "second_factor",
        SimpleNamespace(
            enrolled=lambda *_, **__: enrolled, required=lambda *_, **__: required
        ),
    )
    one = SimpleNamespace(id=uuid4())
    assert account._may_set_up(None, one, one) is open_


def test_it_asks_an_enrolment_code(monkeypatch: pytest.MonkeyPatch) -> None:
    kinds: list[object] = []
    monkeypatch.setattr(web, "_context", lambda _: SimpleNamespace(login_path="/in"))
    monkeypatch.setattr(web, "_set_path_cookie", lambda *_: None)
    monkeypatch.setattr(
        web.second_factor,
        "issue_ticket",
        lambda db, **how: kinds.append(how["kind"]) or "value",
    )
    mailed: list[object] = []
    monkeypatch.setattr(
        web.second_factor, "mail_code", lambda db, **how: mailed.append(how)
    )
    web.set_up_second_step(None, None, SimpleNamespace(id=uuid4()), uuid4())
    assert kinds == [web.second_factor.Ticket.ENROL]
    assert len(mailed) == 1  # the other proof, beside the administrator's
