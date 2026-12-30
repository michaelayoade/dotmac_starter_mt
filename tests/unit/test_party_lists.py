"""Persons and companies on their lists, and where a merged one leads.
Written with the code; not yet run."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_party import directory, lists, openers
from dotmac_party.contracts import PartyInvariantError
from dotmac_people.party_link import STAFF_NAMES
from dotmac_procurement.manifest import SUPPLIER_NAMES


def test_nobody_sees_a_person_without_a_record() -> None:
    assert lists.PEOPLE_DATA.permission == "party.party.read"
    assert lists.DOUBLE_DATA.permission == "party.merge"
    assert lists.SEE_ALL == "party.see_all"


def test_an_earlier_record_is_seen_through_a_chain_of_merges() -> None:
    viewer = SimpleNamespace(holds=lambda _right: True, audience="staff")
    people = str(lists._people_seen(viewer).compile())  # type: ignore[arg-type]
    ways = str(lists._ways_seen(viewer).compile())  # type: ignore[arg-type]
    assert "merged_under" in people
    # phones and e-mails left on the earlier record stay hidden
    assert "merged_under" not in ways


def test_a_colleague_is_named_to_staff_and_nothing_more(monkeypatch) -> None:
    monkeypatch.setattr(openers, "loaded_names", lambda: (STAFF_NAMES,))
    staff = SimpleNamespace(holds=lambda _right: True, audience="staff")
    portal = SimpleNamespace(holds=lambda _right: True, audience="customer")

    def said(condition) -> str:
        return str(condition.compile())

    assert "mod_people.employees" in said(lists._people_seen(staff))
    assert "mod_people.employees" not in said(lists._people_seen(portal))
    # doubles, merges and phones go by records alone
    assert "mod_people.employees" not in said(lists._doubles_seen(staff))
    # a colleague's record stands there only to withhold a phone, never to open
    ways = said(lists._ways_seen(staff))
    assert "mod_people.employees" in ways
    assert "mod_people.employees" not in _without_withheld(ways, "mod_people.employees")


def _without_withheld(condition: str, table: str) -> str:
    """``condition`` less every ``NOT (EXISTS`` over ``table``."""
    opening = f"NOT (EXISTS (SELECT {table}."
    while (start := condition.find(opening)) >= 0:
        depth = 0
        for end in range(condition.index("(", start), len(condition)):
            depth += {"(": 1, ")": -1}.get(condition[end], 0)
            if not depth:
                break
        condition = condition[:start] + condition[end + 1 :]
    return condition


def test_a_name_is_not_an_opener() -> None:
    assert STAFF_NAMES.code not in openers.loaded_openers()
    assert set(STAFF_NAMES.ended) == {"DRAFT", "RESIGNED", "TERMINATED", "RETIRED"}


def test_a_contracted_supplier_is_named_and_loses_no_road(monkeypatch) -> None:
    monkeypatch.setattr(openers, "loaded_names", lambda: (SUPPLIER_NAMES,))
    staff = SimpleNamespace(holds=lambda _right: True, audience="staff")
    portal = SimpleNamespace(holds=lambda _right: True, audience="customer")
    table = "mod_procurement.supplier_contracts"

    def said(condition) -> str:
        return str(condition.compile())

    # by its status and both its days
    for column in ("status", "starts_on", "ends_on"):
        assert f"{table}.{column}" in said(lists._people_seen(staff))
    assert table not in said(lists._people_seen(portal))
    # a name only: phones and doubles don't hear of it
    assert table not in said(lists._ways_seen(staff))
    assert table not in said(lists._doubles_seen(staff))
    assert SUPPLIER_NAMES.code not in openers.loaded_openers()
    assert set(SUPPLIER_NAMES.ended) == {"draft", "completed", "ended"}


def test_a_contracts_right_opens_the_contacts_phone(monkeypatch) -> None:
    monkeypatch.setattr(openers, "loaded_names", lambda: (SUPPLIER_NAMES,))
    right = "procurement.supplier_contract.read"
    agent = SimpleNamespace(holds=lambda r: r != right, audience="staff")
    keeper = SimpleNamespace(holds=lambda _right: True, audience="staff")
    table = "mod_procurement.supplier_contracts"

    withheld = str(lists._ways_seen(agent).compile())
    # only a contract that runs today withholds: one that ran out does not
    for column in ("status", "starts_on", "ends_on"):
        assert f"{table}.{column}" in withheld
    assert table not in str(lists._ways_seen(keeper).compile())
    running = str(openers.running(SUPPLIER_NAMES, uuid4()).compile())
    assert "starts_on <= :dotmac_company_today" in running
    assert "ends_on >= :dotmac_company_today" in running
    assert right in openers.opening_rights()


def test_a_colleagues_phone_opens_for_no_right() -> None:
    assert STAFF_NAMES.read_right == ""


def test_the_kinds_of_address_are_named_in_words(monkeypatch) -> None:
    monkeypatch.setattr(lists.channels, "declared", lambda: {})
    ctx = SimpleNamespace()  # D-1894: nothing of the context says a word
    assert lists._ways(ctx) == [("email", "E-mail"), ("phone", "Phone")]  # type: ignore[arg-type]


def test_phone_and_e_mail_are_kept_in_one_form() -> None:
    assert directory.normalised("whatsapp", " +1 (202) 555-0100 ") == "+12025550100"
    assert directory.normalised("email", " A@Example.Org ") == "a@example.org"
    with pytest.raises(PartyInvariantError):
        directory.normalised("phone", "call 555-0100 at noon")
    with pytest.raises(PartyInvariantError):
        directory.normalised("email", "nobody")


def test_an_old_party_leads_to_the_one_that_stays() -> None:
    first, second, last = uuid4(), uuid4(), uuid4()
    held = {first: second, second: last}

    class Db:
        def scalar(self, statement):
            wanted = next(
                v
                for k, v in statement.compile().params.items()
                if k.startswith("merged_party_id")
            )
            return held.get(wanted)

    assert directory.merged_into(Db(), uuid4(), first) == last
    assert directory.merged_into(Db(), uuid4(), last) == last
