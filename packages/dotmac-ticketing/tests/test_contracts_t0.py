"""The contracts T0 delivers: shapes the other builders and the wiring build on."""

from __future__ import annotations

import dataclasses
import importlib
import uuid

import pytest
from dotmac_ticketing import contracts
from dotmac_ticketing.contracts import (
    CreateTicket,
    FieldChange,
    LinkRef,
    MentionTarget,
    TicketActor,
    TicketChange,
    TicketEdit,
    TicketSettings,
)

STUBS = ("bulk duplicates conversation confirmation customer reports imports").split()


def test_ticket_change_is_final() -> None:
    names = {f.name for f in dataclasses.fields(TicketChange)}
    assert {
        "ticket_id", "at", "actor", "version", "command", "status", "reason",
        "priority", "team", "person", "due_at", "category", "channel", "reply",
        "created", "quiet", "merged_into", "confirmation", "close_count", "reopened", "tags", "after",
    } == names  # fmt: skip
    change = TicketChange(uuid.uuid4(), None, TicketActor("system", ref="t"), 1, "x")  # type: ignore[arg-type]
    assert (change.created, change.quiet, change.merged_into) == (False, False, None)
    assert change.confirmation is None and change.category is None


def test_new_command_fields_are_all_optional() -> None:
    CreateTicket(title="t")  # nothing new is required
    new = {
        "category_code", "links", "people", "quiet", "description_internal"
    }  # fmt: skip
    fields = {f.name: f for f in dataclasses.fields(CreateTicket)}
    assert new <= set(fields)
    assert all(
        fields[n].default is not dataclasses.MISSING
        or fields[n].default_factory is not dataclasses.MISSING
        for n in new
    )
    assert "category_code" in {f.name for f in dataclasses.fields(TicketEdit)}


def test_a_link_has_exactly_one_of_id_and_text() -> None:
    LinkRef("customer", ref_id=uuid.uuid4())
    LinkRef("site", ref_text="Hill 4")
    with pytest.raises(ValueError):
        LinkRef("site")
    with pytest.raises(ValueError):
        LinkRef("site", ref_id=uuid.uuid4(), ref_text="x")


def test_a_mention_targets_exactly_one() -> None:
    MentionTarget(person_id=uuid.uuid4())
    with pytest.raises(ValueError):
        MentionTarget()
    with pytest.raises(ValueError):
        MentionTarget(person_id=uuid.uuid4(), team_id=uuid.uuid4())


def test_the_settings_defaults_are_the_specified_ones() -> None:
    s = TicketSettings()
    assert (s.confirmation_enabled, s.confirmation_hours, s.auto_confirm) == (
        False, 24, True,
    )  # fmt: skip
    assert (s.duplicate_warn, s.duplicate_likely) == (55, 80)
    assert (s.duplicate_candidates, s.duplicate_shown, s.bulk_limit) == (20, 5, 100)
    assert (s.waiting_reason_required, s.cancel_reason_required) == (True, True)
    assert s.category_required == "never" and s.description_internal_default is True
    assert s.duplicate_block is False and s.version == 1


def test_every_public_contract_name_is_exported() -> None:
    missing = [n for n in contracts.__all__ if not hasattr(contracts, n)]
    assert not missing


@pytest.mark.parametrize("name", STUBS)
def test_the_files_for_later_slices_exist_and_say_which_slice_builds_them(name):
    module = importlib.import_module(f"dotmac_ticketing.{name}")
    public = [
        getattr(module, n)
        for n in dir(module)
        if not n.startswith("_") and callable(getattr(module, n))
        and getattr(getattr(module, n), "__module__", "") == module.__name__
    ]  # fmt: skip
    assert public, name
    refused = 0
    for fn in public:
        if fn.__name__ in {"after_reply", "after_move"}:
            continue  # these two are called by actions.py and do nothing yet
        try:
            fn(None, scope=None)  # type: ignore[call-arg]
        except NotImplementedError as exc:
            refused += 1
            assert "is built in T" in str(exc)
        except TypeError:
            refused += 1  # needs more arguments: still a signature, not a body
    assert refused


def test_field_change_pairs() -> None:
    assert FieldChange("a", "b").after == "b"
