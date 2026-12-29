"""The preview of a merge counts what moves, what stays and what stops it, and
names no record; the kept one's page reaches the earlier record."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel import party_held
from dotmac_party import lists, manifest


@pytest.mark.parametrize(
    ("said", "counts", "expected"),
    [
        (party_held.moves("visit"), [3], [("moves", "visit", 3)]),
        (
            party_held.moves("visit to do", "open", in_merge="open"),
            [3, 1],
            [("moves", "visit to do", 1), ("stays", "", 2)],
        ),
        (party_held.holds("claim", "open"), [2, 2], [("stops", "claim", 2)]),
        (party_held.ignored("history"), [5], [("stays", "", 5)]),
        (party_held.by_hook("role"), [1], [("own rule", "role", 1)]),
        (party_held.holds("claim"), [0], []),
    ],
)
def test_what_is_foreseen(monkeypatch, said, counts, expected) -> None:
    column = party_held._Column("mod_made_up", "things", "person_id", False, said)
    monkeypatch.setattr(party_held, "_named_columns", lambda _db: [column])
    answers = iter(counts)
    db = SimpleNamespace(scalar=lambda _query: next(answers))
    found = party_held.foreseen(db, tenant_id=uuid4(), party_id=uuid4())
    assert sorted(found) == sorted(expected)


def test_the_earlier_record_is_a_related_list_of_the_people_list() -> None:
    (relation,) = manifest.module.relations
    assert (relation.of, relation.list_code) == ("party", "party.party")
    assert relation.filter in {f.key for f in lists.PEOPLE.declared.spec.filters}
