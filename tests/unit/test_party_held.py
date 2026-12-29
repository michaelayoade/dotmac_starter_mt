"""Who still holds a person or company: silence holds, a merge skips what moves."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_kernel import party_held
from dotmac_kernel.models import Base


def test_the_kernels_own_columns_are_real() -> None:
    real = {(t.name, c.name) for t in Base.metadata.tables.values() for c in t.columns}
    assert set(party_held._KERNEL) <= real


def _column(said: party_held.Says | None) -> party_held._Column:
    return party_held._Column("mod_made_up", "things", "person_id", False, said)


@pytest.mark.parametrize(
    ("said", "merging", "held"),
    [
        (None, True, True),
        (None, False, True),
        (party_held.ignored("history"), True, False),
        (party_held.moves("thing"), True, False),
        (party_held.moves("thing"), False, True),
        (party_held.by_hook("thing"), True, False),
        (party_held.holds("thing"), True, True),
    ],
)
def test_what_holds(monkeypatch, said, merging, held) -> None:
    monkeypatch.setattr(party_held, "_declared", lambda: [_column(said)])
    found = party_held.holding(
        _db(("mod_made_up", "things")),
        tenant_id=uuid4(),
        party_id=uuid4(),
        merging=merging,
    )
    assert found == (["thing (2)"] if said and held else found)
    assert bool(found) is held


def _db(*tables: tuple[str, str]) -> Any:
    rows = [(schema, table, "tenant_id", "uuid") for schema, table in tables]
    return SimpleNamespace(execute=lambda _query: rows, scalar=lambda _query: 2)


def test_a_loaded_class_without_a_table_is_not_read(monkeypatch) -> None:
    monkeypatch.setattr(party_held, "_declared", lambda: [_column(None)])
    assert not party_held.holding(_db(), tenant_id=uuid4(), party_id=uuid4())


def test_every_declared_link_to_a_person_is_seen() -> None:
    seen = {(c.schema, c.table, c.column) for c in party_held._declared()}
    for table in Base.metadata.tables.values():
        for name in party_held._linked(table):
            if "tenant_id" in table.c and not name.endswith(party_held._WHO_DID):
                assert (table.schema, table.name, name) in seen


@pytest.mark.parametrize(
    "name",
    [
        "current_assignee_id",
        "member_ref",
        "member_id",
        "lead_reference",
        "fallback_approver",
        "agent_reference",
        "to_agent_reference",
        "last_assigned_agent_reference",
        "assigned_to",
        "responsible_officer",
        "owner_id",
        "maker_id",
        "principal_ref",
        "requester_ref",
        "beneficiary_ref",
        "subject_opaque_id",
    ],
)
def test_a_person_column_with_another_name_is_seen(name: str) -> None:
    assert party_held._NAMED.search(name)


@pytest.mark.parametrize("name", ["assigned_team_id", "account_id", "actor_ref"])
def test_other_columns_are_not_taken_for_a_person(name: str) -> None:
    assert not party_held._NAMED.search(name)
