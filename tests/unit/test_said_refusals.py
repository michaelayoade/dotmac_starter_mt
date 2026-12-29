"""An owner's own refusal reaches the person; a fault in the code does not.

The rule (D-1330): an action with a kind says the sentence of its owner's
``ConflictError`` or ``BadRequestError``, on one record and over many, and
nothing is saved. Anything else stays what it was.
"""

from __future__ import annotations

import ast
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from dotmac_kernel import list_bulk as bulk
from dotmac_kernel.audit_record import StatusByAction
from dotmac_kernel.exceptions import BadRequestError, ConflictError, DomainError
from dotmac_kernel.idempotency import IdempotencyConflict
from dotmac_kernel.list_action import ActionFailed, AlreadySent
from dotmac_kernel.lists import ActionKind, ActionRefused, SaidRefusal
from dotmac_kernel.module_choice import ModuleSwitchedOff
from dotmac_pon_access import definitions, fibre_end
from dotmac_pon_access import service as pon
from dotmac_procurement import returns, vendor_work
from dotmac_procurement.contracts import ReturnStatus, SourcingStatus

from tests.unit.test_action_kinds import (
    KEY,
    SECRET,
    Thing,
    _action,
    _ctx,
    _lines,
    _run,
    _seen,
    _spec,
    things,
)

__all__ = ["things"]

SENTENCE = "There is one of these already."


def _half_then(error: Exception, only: str = ""):
    def command(ctx, record_id, values, expected_version):
        ctx.db.get(Thing, uuid.UUID(record_id)).seen = "half"
        ctx.db.flush()
        if not only or record_id == only:
            raise error

    return command


@pytest.mark.parametrize("kind", [ConflictError, BadRequestError])
def test_the_owners_sentence_is_said_and_nothing_stays(
    db, tenant_row, things, kind
) -> None:
    spec = _spec(_action(ActionKind.CHANGE, _half_then(kind(SENTENCE))))
    with pytest.raises(SaidRefusal) as said:
        _run(_ctx(db, tenant_row), spec, things[0])
    assert said.value.word is not None
    assert said.value.word.default == SENTENCE
    assert _seen(db, things[0]) == "" and _lines(db) == []


def test_a_switched_off_part_is_said_without_its_table(db, tenant_row, things) -> None:
    error = ModuleSwitchedOff("mod_thing.kind_probe")
    spec = _spec(_action(ActionKind.CHANGE, _half_then(error)))
    with pytest.raises(SaidRefusal) as said:
        _run(_ctx(db, tenant_row), spec, things[0])
    assert said.value.word is not None
    assert said.value.word.default == "This part is switched off."


@pytest.mark.parametrize(
    "error",
    [
        StatusByAction(f"kind_probe.status {SECRET}"),
        ConflictError(""),
        DomainError(SECRET),
        ValueError(SECRET),
    ],
    ids=["status", "no_sentence", "other_domain", "value"],
)
def test_a_fault_stays_a_reference(db, tenant_row, things, error) -> None:
    spec = _spec(_action(ActionKind.CHANGE, _half_then(error)))
    with pytest.raises(ActionFailed) as failed:
        _run(_ctx(db, tenant_row), spec, things[0])
    assert SECRET not in str(failed.value)
    assert _seen(db, things[0]) == ""


def test_a_form_sent_twice_is_still_already_sent(db, tenant_row, things) -> None:
    error = IdempotencyConflict(SECRET)
    spec = _spec(_action(ActionKind.CHANGE, _half_then(error)))
    with pytest.raises(AlreadySent):
        _run(_ctx(db, tenant_row), spec, things[0])


def test_without_a_kind_nothing_changes(db, tenant_row, things) -> None:
    spec = _spec(_action(None, _half_then(ConflictError(SENTENCE))))
    with pytest.raises(ConflictError, match="one of these already"):
        _run(_ctx(db, tenant_row), spec, things[0])


def test_over_many_the_one_refused_says_why_and_the_others_run(
    db, tenant_row, things
) -> None:
    command = _half_then(ConflictError(SENTENCE), only=things[1])
    spec = _spec(_action(ActionKind.CHANGE, command, bulk=True))
    ctx = _ctx(db, tenant_row)
    preview = bulk.preview_bulk(ctx, spec, "go", things, key=KEY)
    result = bulk.run_bulk(ctx, spec, preview.token, key=KEY)
    by_id = {o.id: (o.outcome, o.reason) for o in result.outcomes}
    assert by_id[things[0]] == (bulk.DONE, None)
    assert by_id[things[1]] == (bulk.REFUSED, SENTENCE)
    assert _seen(db, things[1]) == ""


@pytest.mark.parametrize(
    ("ref", "records", "refused"),
    [
        ("no-such-end", True, True),
        ("there", True, False),
        ("", True, False),
        (None, True, False),
        ("no-such-end", False, False),
    ],
)
def test_a_cable_end_that_is_not_there_is_refused_where_fibre_is_kept(
    monkeypatch, ref, records, refused
) -> None:
    ends = SimpleNamespace(named=lambda db, tenant, name: name == "there")
    monkeypatch.setattr(fibre_end, "_ends", lambda: ends if records else None)
    assert fibre_end.no_such_end(None, uuid.uuid4(), ref) is refused


def test_goods_not_approved_are_not_sent_back_and_it_is_said(monkeypatch) -> None:
    draft = SimpleNamespace(status=ReturnStatus.DRAFT)
    monkeypatch.setattr(returns, "_document", lambda ctx, found: (draft, None, None))
    monkeypatch.setattr(returns, "_not_approved", lambda *a: "Approve it first.")
    ctx = SimpleNamespace(db=None, tenant_id=uuid.uuid4())
    with pytest.raises(ConflictError, match="Approve it first"):
        returns.send_return(ctx, uuid.uuid4(), key=None)


def test_a_quote_is_not_chosen_while_the_request_is_open(monkeypatch) -> None:
    open_still = SimpleNamespace(status=SourcingStatus.PUBLISHED)
    db = SimpleNamespace(get=lambda model, found: open_still)
    monkeypatch.setattr(vendor_work, "_session", lambda row: db)
    monkeypatch.setattr(vendor_work, "own_vendor", lambda *a: None)
    monkeypatch.setattr(vendor_work, "unapproved", lambda *a: None)
    monkeypatch.setattr(vendor_work, "_went_out", lambda *a: None)
    row = SimpleNamespace(tenant_id=None, supplier_party_id=None, event_id=None)
    locked = SimpleNamespace(actor_id="alice")
    with pytest.raises(ConflictError, match="Close the request for quotes first"):
        vendor_work._choose(locked, row, None, None)


#: What stays the bare class: a caller's fault, never words for a person.
_FAULTS = (
    "must be timezone-aware",
    "score every submitted bid",
    "has no sourcing line",
)


def test_procurement_raises_the_bare_class_only_for_a_fault_in_the_caller() -> None:
    """D-1342. ``contracts.py`` checks the values a caller built; everywhere else
    a sentence is for the person, and only ``Refused`` reaches them."""
    bare = [
        f"{path.name}:{node.lineno}"
        for path in Path(returns.__file__).parent.glob("*.py")
        if path.name != "contracts.py"
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.Raise)
        and isinstance(node.exc, ast.Call)
        and getattr(node.exc.func, "id", "") == "ContractError"
        and not any(said in ast.unparse(node.exc) for said in _FAULTS)
    ]
    assert bare == []


def test_unscrapping_on_a_retired_port_says_to_bring_the_port_back() -> None:
    def command() -> None:
        raise pon.PortRetired("bring its PON port back first")

    with pytest.raises(ActionRefused) as said:
        definitions._do(command)
    assert said.value.reason == "pon_access.refused.port_retired"
