"""Untying a bank feed ends every live tie of the account and says so when
there is none. Written new, not run.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_banking import statement_feed
from dotmac_integration.mapping import MappingNotPermitted
from dotmac_kernel.exceptions import ConflictError


class _Db:
    def __init__(self, tied: list[Any]) -> None:
        self.tied = tied

    def execute(self, statement: Any) -> Any:
        found = SimpleNamespace(all=lambda: self.tied)
        return SimpleNamespace(scalars=lambda: found)

    def get(self, model: Any, key: Any) -> Any:
        return SimpleNamespace(id=key)


@pytest.fixture
def ended(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(statement_feed, "correct", lambda db, **kw: calls.append(kw))
    monkeypatch.setattr(statement_feed, "signed_in_person", lambda db: "a person")
    return calls


def _ctx(tied: list[Any]) -> Any:
    return SimpleNamespace(db=_Db(tied), tenant_id=uuid4())


def test_every_live_tie_of_the_account_ends(ended: list[dict[str, Any]]) -> None:
    first, second = uuid4(), uuid4()
    statement_feed.untie_account(_ctx([first, second]), "account")
    assert [(c["installation_id"], c["own_id"], c["other_id"]) for c in ended] == [
        (first, "account", None),
        (second, "account", None),
    ]


def test_an_account_tied_to_nothing_is_said(ended: list[dict[str, Any]]) -> None:
    with pytest.raises(ConflictError):
        statement_feed.untie_account(_ctx([]), "account")
    assert ended == []


def test_without_the_integrators_right_nothing_is_ended(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refuse(db: Any, **kw: Any) -> None:
        raise MappingNotPermitted("this person may not correct record links")

    monkeypatch.setattr(statement_feed, "correct", refuse)
    monkeypatch.setattr(statement_feed, "signed_in_person", lambda db: "a person")
    with pytest.raises(ConflictError):
        statement_feed.untie_account(_ctx([uuid4()]), "account")
