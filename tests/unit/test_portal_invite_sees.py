"""Which of the persons with an address an inviter is told of (D-1579): who
may see every person sees them all; anybody else only those their rights open.
The address book and the rights are stubs. Written new, not run.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from dotmac_kernel import address_confirmation
from dotmac_kernel.errors import ConflictError
from dotmac_staff_workspace.access import people

_SEE_ALL = "party.see_all"


@dataclass
class _Db:
    def scalars(self, statement: Any) -> list[Any]:
        return []


def _ask(
    monkeypatch: pytest.MonkeyPatch,
    found: list[UUID],
    opened: set[UUID],
    holds: set[str],
    sees_all: str = _SEE_ALL,
) -> UUID:
    book = SimpleNamespace(
        with_address=lambda db, tenant_id, address: found,
        visible=lambda db, tenant_id, can: opened,
        sees_all=sees_all,
    )
    monkeypatch.setattr(address_confirmation, "book", lambda: book)
    monkeypatch.setattr(
        people, "authorize_party", lambda db, *, tenant, party, code: code in holds
    )
    tenant = SimpleNamespace(id=uuid4())
    actor = SimpleNamespace(id=uuid4())
    return people._person_with(_Db(), tenant, actor, "made-up@example.test", None)


def test_who_sees_everybody_finds_a_person_no_record_opens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    one = uuid4()
    assert _ask(monkeypatch, [one], set(), {_SEE_ALL}) == one


@pytest.mark.parametrize("sees_all", [_SEE_ALL, ""])
def test_without_the_right_the_person_stays_unseen(
    monkeypatch: pytest.MonkeyPatch, sees_all: str
) -> None:
    holds = {"users.manage"} if sees_all else {_SEE_ALL}
    with pytest.raises(ConflictError, match="Somebody you may not see"):
        _ask(monkeypatch, [uuid4()], set(), holds, sees_all)


def test_two_people_with_one_address_are_to_be_chosen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(people.SeveralPeople):
        _ask(monkeypatch, [uuid4(), uuid4()], set(), {_SEE_ALL})


def test_a_person_on_no_record_is_still_marked_as_a_second_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Who sees everybody changes nothing in the mark on Portal sign-ins."""
    there, again = uuid4(), uuid4()
    book = SimpleNamespace(
        with_address=lambda db, tenant_id, address: [there, again],
        visible=lambda db, tenant_id, can: {there},
        sees_all=_SEE_ALL,
    )
    monkeypatch.setattr(address_confirmation, "book", lambda: book)
    access = SimpleNamespace(id=uuid4(), email="made-up@example.test")
    monkeypatch.setattr(
        people,
        "portal_accesses",
        lambda db, tenant: [(access, SimpleNamespace(id=again))],
    )
    assert people.second_people(_Db(), SimpleNamespace(id=uuid4())) == {access.id}
